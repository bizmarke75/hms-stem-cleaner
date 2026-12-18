"""Free-Tier Automated Master & EP Batch QC Gate powered by Gemini Decisions API.

Uses ``gemini-decision-2`` (with ``gemini-decision-1`` fallback) via
``client.decisions.create`` (``api_version="v1beta"``, 0 output tokens) to score
rendered single masters or entire EP Batch folders in one parallel forward pass
across calibrated yes/no (``noul``), categorical (``choice``), and 1-5 rubric
(``score``) checks, with deterministic local acoustic DSP fallback and atomic
JSON report + ``EP_BATCH_MANIFEST.json`` enrichment.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import tempfile
import uuid
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

DECISION_MODELS: Tuple[str, ...] = (
    "gemini-decision-2",
    "gemini-decision-1",
)

SUPPORTED_MASTER_EXTS: Tuple[str, ...] = (".wav", ".flac", ".mp3")

QC_QUESTIONS: Dict[str, Dict[str, Any]] = {
    "vocal_clarity": {
        "type": "noul",
        "instructions": (
            "Are the lead vocals clearly intelligible and sitting cleanly in front of "
            "the instruments without being buried?"
        ),
    },
    "harsh_sibilance": {
        "type": "noul",
        "instructions": (
            "Is there distracting vocal harshness, piercing sibilance, or brittle upper-mid glare?"
        ),
    },
    "diffusion_bleed": {
        "type": "noul",
        "instructions": (
            "Are noticeable AI stem-separation artifacts, metallic phase swirl, or reverb/diffusion hiss audible?"
        ),
    },
    "low_end_mud": {
        "type": "noul",
        "instructions": (
            "Does the low end sound muddy, boomy, or cluttered between kick and bass?"
        ),
    },
    "primary_fix_bus": {
        "type": "choice",
        "instructions": (
            "Given the audio excerpt and HMS acoustic telemetry, which studio bus needs attention first?"
        ),
        "criteria": {
            "none_release_ready": "Balanced across Vocals, Rhythm, and Music; ready for release.",
            "vocals_box": "Green Vocal Box needs Gate, De-Esser, Vocal Rider, or MJUCjr adjustment.",
            "rhythm_box": "Red Rhythm Box needs Sub-Bass Mono/Weight or CHOWTape drive adjustment.",
            "music_box": "Blue Music Box needs TDR Nova 2.5 kHz vocal-pocket carving or level tuck.",
        },
    },
    "release_readiness": {
        "type": "score",
        "instructions": "Rate the overall commercial release readiness of this rendered master.",
        "criteria": [
            "Severe artifacts, clipping, or buried vocals — requires re-clean/re-mix.",
            "Noticeable balance or harshness issues — needs targeted bus tweaks.",
            "Acceptable demo quality with minor polish items remaining.",
            "Strong commercial balance with only subtle tone or headroom tweaks optional.",
            "Release-ready studio master — clear vocals, tight punch, clean headroom.",
        ],
    },
}


def _atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> Path:
    """Atomically write formatted JSON with flush, fsync, non-zero verification, and os.replace."""
    raw = json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode("utf-8")
    if not raw:
        raise ValueError(f"Refusing to write 0 bytes to {target_path}")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f"{target_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise IOError(f"Atomic JSON write produced 0 bytes: {tmp_path}")
        os.replace(tmp_path, target_path)
        return target_path
    except Exception:
        logger.exception("Failed atomic JSON write to %s", target_path)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    """Safely read an attribute or dictionary key."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def build_decisions_client(api_key: str, timeout_ms: int = 90_000) -> Any:
    """Instantiate a ``v1beta`` ``google.genai.Client`` required for the Decisions API."""
    from google import genai

    return genai.Client(
        api_key=api_key,
        http_options={"api_version": "v1beta", "timeout": timeout_ms},
    )


def discover_master_targets(target_path: str, batch_mode: bool = False) -> List[Path]:
    """Locate one or more non-empty rendered master audio files from a file or folder.

    When ``batch_mode=True``, returns all rendered masters (preferring ``MASTER_MIX`` /
    ``EP_MASTER`` / ``GEMINI_TUNED_MASTER`` files, or all top-level audio files if none
    carry master suffixes). When ``batch_mode=False``, returns the single highest-priority
    master file (or falls back to the folder itself if only raw stems exist).
    """
    raw = (target_path or "").strip()
    if not raw:
        return []
    p = Path(raw)
    if not p.exists():
        return []

    if p.is_file():
        if p.suffix.lower() in SUPPORTED_MASTER_EXTS and p.stat().st_size > 0:
            return [p]
        return []

    # Check EP_BATCH_MANIFEST.json first when in batch mode
    manifest_file = p / "EP_BATCH_MANIFEST.json"
    if batch_mode and manifest_file.is_file() and manifest_file.stat().st_size > 0:
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            from_manifest: List[Path] = []
            for track in manifest.get("tracks", []) or []:
                outputs = track.get("outputs") if isinstance(track.get("outputs"), dict) else {}
                cand = outputs.get("wav") or outputs.get("flac") or outputs.get("mp3") or track.get("output_wav")
                if cand:
                    cp = Path(str(cand))
                    if cp.is_file() and cp.stat().st_size > 0 and cp not in from_manifest:
                        from_manifest.append(cp)
            if from_manifest:
                return from_manifest
        except Exception:
            logger.warning("Could not read track list from %s", manifest_file)

    masters: List[Path] = []
    other_audio: List[Path] = []
    for root, _, files in os.walk(p):
        if "_HMS_Rollback_Vault" in root:
            continue
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext not in SUPPORTED_MASTER_EXTS:
                continue
            fp = Path(root) / fname
            try:
                if not fp.is_file() or fp.stat().st_size <= 0:
                    continue
            except OSError:
                continue
            up = fname.upper()
            if any(tag in up for tag in ("MASTER_MIX", "EP_MASTER", "GEMINI_TUNED_MASTER", "VOCAL_TUCKED_MASTER")):
                masters.append(fp)
            else:
                other_audio.append(fp)

    if batch_mode:
        return masters if masters else other_audio[:25]
    if masters:
        return [masters[0]]
    # If directory has stems but no master yet, return the directory so telemetry can combine stems
    return [p] if other_audio else []


def _extract_track_audio_and_metrics(target: Path, clip_duration_sec: float = 12.0) -> Dict[str, Any]:
    """Extract acoustic metrics and a 16 kHz mono base64 WAV slice for Decisions API evaluation."""
    import hms_gemini_tuner as tuner

    tel = tuner.extract_audio_snippet_and_telemetry(
        str(target),
        clip_duration_sec=clip_duration_sec,
        log_callback=lambda _: None,
    )
    if not isinstance(tel, dict) or tel.get("mode") in (None, "error"):
        return {
            "song_name": target.stem if target.is_file() else target.name,
            "mode": "unknown",
            "buses": {},
            "inline_audio_b64": "",
        }
    return tel


def _compute_verdict(
    release_score_5: float,
    vocal_clarity_prob: float,
    harsh_prob: float,
    bleed_prob: float,
    mud_prob: float,
    peak_db: Optional[float],
) -> Tuple[str, List[str]]:
    """Compute a deterministic PASS / REVIEW / FAIL studio gate verdict and concise reasons."""
    reasons: List[str] = []
    if peak_db is not None and peak_db > -0.15:
        reasons.append(f"True-Peak headroom hot ({peak_db:.2f} dBFS > -0.15 dBFS)")
    if vocal_clarity_prob < 0.55:
        reasons.append(f"Low vocal clarity confidence ({vocal_clarity_prob * 100:.0f}%)")
    if harsh_prob >= 0.65:
        reasons.append(f"Elevated vocal harshness/sibilance risk ({harsh_prob * 100:.0f}%)")
    if bleed_prob >= 0.65:
        reasons.append(f"Audible stem-separation / diffusion bleed risk ({bleed_prob * 100:.0f}%)")
    if mud_prob >= 0.65:
        reasons.append(f"Low-end mud risk ({mud_prob * 100:.0f}%)")

    if release_score_5 < 2.6 or vocal_clarity_prob < 0.35 or max(harsh_prob, bleed_prob, mud_prob) >= 0.85:
        verdict = "FAIL"
    elif release_score_5 >= 3.8 and not reasons:
        verdict = "PASS"
    else:
        verdict = "REVIEW"

    if not reasons:
        reasons.append("Balanced vocal clarity, clean headroom, and low artifact risk.")
    return verdict, reasons


def _evaluate_track_local_dsp(song_name: str, target_path: str, tel: Dict[str, Any], reason: str = "") -> Dict[str, Any]:
    """Deterministic local acoustic QC gate when offline or without a Gemini API key."""
    buses = tel.get("buses") if isinstance(tel.get("buses"), dict) else {}
    master = buses.get("Master") or next(iter(buses.values()), {}) if buses else {}

    rms_db = float(master.get("rms_db", -14.0)) if master else -14.0
    peak_db = float(master.get("peak_db", -0.4)) if master else -0.4
    crest_db = float(master.get("crest_db", 10.0)) if master else 10.0
    mid_side_db = float(master.get("mid_side_db", 3.5)) if master else 3.5

    vocal_clarity = 0.84 if 1.0 <= mid_side_db <= 7.5 else (0.52 if mid_side_db < 1.0 else 0.72)
    harsh_prob = 0.25 if crest_db >= 7.0 else 0.68
    bleed_prob = 0.22
    mud_prob = 0.28 if crest_db >= 6.5 else 0.66

    if peak_db > -0.15:
        primary_fix = "rhythm_box"
        score_5 = 2.8
    elif vocal_clarity < 0.60:
        primary_fix = "vocals_box"
        score_5 = 3.1
    elif harsh_prob >= 0.65:
        primary_fix = "music_box"
        score_5 = 3.2
    else:
        primary_fix = "none_release_ready"
        score_5 = 4.2

    verdict, reasons = _compute_verdict(score_5, vocal_clarity, harsh_prob, bleed_prob, mud_prob, peak_db)
    if reason:
        reasons.append(f"Evaluated via local DSP fallback ({reason}).")

    return {
        "track_name": song_name,
        "target_path": target_path,
        "source": "local-dsp-qc",
        "used_cloud": False,
        "verdict": verdict,
        "release_score_5": round(score_5, 2),
        "release_confidence": 0.78,
        "primary_fix_bus": primary_fix,
        "primary_fix_confidence": 0.75,
        "checks": {
            "vocal_clarity": {"probability": round(vocal_clarity, 3), "confidence": 0.78},
            "harsh_sibilance": {"probability": round(harsh_prob, 3), "confidence": 0.75},
            "diffusion_bleed": {"probability": round(bleed_prob, 3), "confidence": 0.70},
            "low_end_mud": {"probability": round(mud_prob, 3), "confidence": 0.75},
        },
        "metrics": {
            "rms_db": round(rms_db, 2),
            "peak_db": round(peak_db, 2),
            "crest_db": round(crest_db, 2),
            "mid_side_db": round(mid_side_db, 2),
        },
        "reasons": reasons,
    }


def _evaluate_single_track(
    target: Path,
    api_key: str,
    client_factory: Callable[[str], Any],
    log_callback: Callable[[str], None],
) -> Dict[str, Any]:
    """Evaluate one master audio file or song stem folder via Gemini Decisions API (with local fallback)."""
    tel = _extract_track_audio_and_metrics(target)
    song_name = str(tel.get("song_name") or (target.stem if target.is_file() else target.name))
    buses = tel.get("buses") if isinstance(tel.get("buses"), dict) else {}
    master_metrics = buses.get("Master") or next(iter(buses.values()), {}) if buses else {}
    peak_db = float(master_metrics["peak_db"]) if "peak_db" in master_metrics else None
    audio_b64 = str(tel.get("inline_audio_b64") or "")

    if not api_key:
        return _evaluate_track_local_dsp(song_name, str(target), tel, reason="no Gemini API key configured")

    telemetry_text = json.dumps(
        {
            "track_name": song_name,
            "mode": tel.get("mode", "master_wav"),
            "acoustic_metrics": buses,
        },
        default=str,
    )
    input_blocks: List[Dict[str, Any]] = [
        {"type": "text", "text": f"HMS Master QC Telemetry JSON:\n{telemetry_text}"}
    ]
    if audio_b64:
        input_blocks.append({"type": "audio", "data": audio_b64, "mime_type": "audio/wav"})

    client = client_factory(api_key)
    last_err = "No decision model succeeded."
    for model_name in DECISION_MODELS:
        try:
            log_callback(f"[RUN] Master QC Gate ({model_name}, 0 output tokens) -> '{song_name}'...")
            result = client.decisions.create(
                model=model_name,
                input=input_blocks,
                questions=QC_QUESTIONS,
            )
            answers = _get_field(result, "answers") or {}
            if not answers:
                raise RuntimeError(f"{model_name} returned empty answers map")

            def _noul(key: str, default: float = 0.5) -> Tuple[float, float]:
                ans = answers.get(key)
                val = _get_field(ans, "noul", default)
                conf = _get_field(ans, "confidence", 0.5)
                return round(float(val), 3), round(float(conf), 3)

            vc_p, vc_c = _noul("vocal_clarity", 0.75)
            hs_p, hs_c = _noul("harsh_sibilance", 0.25)
            db_p, db_c = _noul("diffusion_bleed", 0.25)
            lm_p, lm_c = _noul("low_end_mud", 0.25)

            fix_ans = answers.get("primary_fix_bus")
            primary_fix = str(_get_field(fix_ans, "choice", "none_release_ready") or "none_release_ready")
            primary_fix_conf = round(float(_get_field(fix_ans, "confidence", 0.5)), 3)

            score_ans = answers.get("release_readiness")
            # Decisions API `score` over 5 rubric items is 0..4; shift to intuitive 1..5 studio stars
            raw_score = float(_get_field(score_ans, "score", 2.5))
            score_5 = round(max(1.0, min(5.0, raw_score + 1.0)), 2)
            score_conf = round(float(_get_field(score_ans, "confidence", 0.5)), 3)

            verdict, reasons = _compute_verdict(score_5, vc_p, hs_p, db_p, lm_p, peak_db)
            log_callback(
                f"[SUCCESS] QC Gate ({model_name}) '{song_name}' -> {verdict} "
                f"(Score {score_5}/5.0, Fix Bus: {primary_fix})"
            )
            return {
                "track_name": song_name,
                "target_path": str(target),
                "source": model_name,
                "used_cloud": True,
                "audio_analyzed": bool(audio_b64),
                "verdict": verdict,
                "release_score_5": score_5,
                "release_confidence": score_conf,
                "primary_fix_bus": primary_fix,
                "primary_fix_confidence": primary_fix_conf,
                "checks": {
                    "vocal_clarity": {"probability": vc_p, "confidence": vc_c},
                    "harsh_sibilance": {"probability": hs_p, "confidence": hs_c},
                    "diffusion_bleed": {"probability": db_p, "confidence": db_c},
                    "low_end_mud": {"probability": lm_p, "confidence": lm_c},
                },
                "metrics": {
                    "rms_db": master_metrics.get("rms_db"),
                    "peak_db": master_metrics.get("peak_db"),
                    "crest_db": master_metrics.get("crest_db"),
                    "mid_side_db": master_metrics.get("mid_side_db"),
                },
                "reasons": reasons,
            }
        except Exception as exc:
            last_err = f"{model_name}: {exc}"
            logger.warning("Gemini Decisions QC failed on %s for %s: %s", model_name, song_name, exc)
            err_up = str(exc).upper()
            if "401" in err_up or "API_KEY_INVALID" in err_up or "UNAUTHENTICATED" in err_up:
                break
            continue

    log_callback(f"[INFO] Cloud Decisions QC unavailable ({last_err}); using local DSP QC fallback.")
    return _evaluate_track_local_dsp(song_name, str(target), tel, reason=last_err)


def run_master_qc_gate(
    target_path: str,
    batch_mode: bool = False,
    api_key: str = "",
    save_report: bool = True,
    update_batch_manifest: bool = True,
    offline_only: bool = False,
    config_path: Optional[Path | str] = None,
    client_factory: Callable[[str], Any] = build_decisions_client,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Run the Automated Master & EP Batch QC Gate via Gemini Decisions API (`gemini-decision-2`).

    Parameters:
        target_path: Single master audio file, song folder, or EP Batch output directory.
        batch_mode: When True, evaluates all discovered masters in the directory/manifest.
        api_key: Optional explicit Gemini API key override.
        save_report: Atomically save ``*_MASTER_QC_REPORT.json`` in the target folder.
        update_batch_manifest: If ``EP_BATCH_MANIFEST.json`` exists in ``target_path``, merge QC summary atomically.
        offline_only: Force deterministic local DSP fallback (for isolated self-tests).
        config_path: Optional credential config JSON path override.
        client_factory: Injectable ``genai.Client`` builder for testing.
        log_callback: Status logger callback.

    Returns:
        Structured dictionary with overall verdict, pass/review/fail counts, per-track QC items,
        and atomic report/manifest paths.
    """
    targets = discover_master_targets(target_path, batch_mode=batch_mode)
    if not targets:
        msg = f"No non-empty master or stem audio found at: {target_path or '(none selected)'}"
        log_callback(f"[ERROR] {msg}")
        return {"status": "error", "message": msg, "tracks": []}

    import hms_gemini_studio as studio

    resolved_key = "" if offline_only else studio.resolve_gemini_api_key(
        api_key,
        config_path=config_path or studio.CONFIG_FILE_PATH,
    )

    track_results: List[Dict[str, Any]] = []
    for item in targets:
        track_results.append(
            _evaluate_single_track(
                target=item,
                api_key=resolved_key,
                client_factory=client_factory,
                log_callback=log_callback,
            )
        )

    counts = {
        "PASS": sum(1 for r in track_results if r["verdict"] == "PASS"),
        "REVIEW": sum(1 for r in track_results if r["verdict"] == "REVIEW"),
        "FAIL": sum(1 for r in track_results if r["verdict"] == "FAIL"),
    }
    avg_score = round(sum(float(r["release_score_5"]) for r in track_results) / len(track_results), 2)
    if counts["FAIL"] > 0:
        overall_verdict = "FAIL"
    elif counts["REVIEW"] > 0:
        overall_verdict = "REVIEW"
    else:
        overall_verdict = "PASS"

    sources = sorted({r["source"] for r in track_results})
    base_p = Path(target_path)
    out_dir = base_p if base_p.is_dir() else base_p.parent

    summary_payload: Dict[str, Any] = {
        "status": "ok",
        "batch_mode": bool(batch_mode),
        "target_path": str(base_p),
        "overall_verdict": overall_verdict,
        "average_score_5": avg_score,
        "counts": counts,
        "sources": sources,
        "used_cloud": any(r["used_cloud"] for r in track_results),
        "tracks": track_results,
        "report_path": "",
        "manifest_updated": False,
    }

    if save_report and out_dir.is_dir():
        prefix = re.sub(r'[<>:"/\\|?*]+', "_", base_p.stem if base_p.is_file() else out_dir.name).strip() or "HMS"
        report_file = out_dir / f"{prefix}_MASTER_QC_REPORT.json"
        _atomic_write_json(report_file, summary_payload)
        summary_payload["report_path"] = str(report_file)
        log_callback(f"[SUCCESS] Saved Master QC Gate report -> {report_file}")

    manifest_file = out_dir / "EP_BATCH_MANIFEST.json"
    if update_batch_manifest and manifest_file.is_file() and manifest_file.stat().st_size > 0:
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            if isinstance(manifest, dict):
                manifest["qc_gate"] = {
                    "overall_verdict": overall_verdict,
                    "average_score_5": avg_score,
                    "counts": counts,
                    "sources": sources,
                    "tracks": [
                        {
                            "track_name": r["track_name"],
                            "verdict": r["verdict"],
                            "release_score_5": r["release_score_5"],
                            "primary_fix_bus": r["primary_fix_bus"],
                            "reasons": r["reasons"],
                        }
                        for r in track_results
                    ],
                }
                _atomic_write_json(manifest_file, manifest)
                summary_payload["manifest_updated"] = True
                log_callback(f"[SUCCESS] Updated EP_BATCH_MANIFEST.json with Gemini QC Gate badges.")
        except Exception as exc:
            logger.warning("Non-fatal error updating EP_BATCH_MANIFEST.json: %s", exc)

    return summary_payload


def _write_test_wav(path: Path, sr: int = 16000) -> None:
    """Write a short synthetic stereo WAV file for isolated self-testing."""
    t = np.linspace(0.0, 1.0, sr, endpoint=False)
    left = (0.28 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
    right = (0.24 * np.sin(2.0 * np.pi * 330.0 * t)).astype(np.float32)
    pcm16 = (np.column_stack([left, right]).ravel() * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def run_selftest() -> bool:
    """Run isolated self-tests for Gemini Decision 2 QC Gate, batch manifest update, and local fallback."""
    print("[RUN] hms_master_qc self-test")
    try:
        recorded_models: List[str] = []

        class _FakeAnswer:
            def __init__(self, **kwargs: Any) -> None:
                for k, v in kwargs.items():
                    setattr(self, k, v)

        class _FakeResult:
            def __init__(self, answers: Dict[str, Any]) -> None:
                self.answers = answers

        class _FakeDecisionsAPI:
            def create(self, **kwargs: Any) -> _FakeResult:
                recorded_models.append(kwargs["model"])
                assert isinstance(kwargs["input"], list)
                assert any(b.get("type") == "audio" for b in kwargs["input"]), "Audio block missing"
                return _FakeResult(
                    {
                        "vocal_clarity": _FakeAnswer(type="noul", noul=0.92, confidence=0.94),
                        "harsh_sibilance": _FakeAnswer(type="noul", noul=0.14, confidence=0.91),
                        "diffusion_bleed": _FakeAnswer(type="noul", noul=0.11, confidence=0.90),
                        "low_end_mud": _FakeAnswer(type="noul", noul=0.18, confidence=0.88),
                        "primary_fix_bus": _FakeAnswer(type="choice", choice="none_release_ready", confidence=0.90),
                        "release_readiness": _FakeAnswer(type="score", score=3.45, confidence=0.92),
                    }
                )

        class _FakeClient:
            def __init__(self, _key: str) -> None:
                self.decisions = _FakeDecisionsAPI()

        with tempfile.TemporaryDirectory(prefix="hms_master_qc_test_") as tmp:
            tmp_dir = Path(tmp)
            ep_dir = tmp_dir / "EP_Batch_Output"
            ep_dir.mkdir()
            m1 = ep_dir / "Track01_MASTER_MIX.wav"
            m2 = ep_dir / "Track02_EP_MASTER.wav"
            _write_test_wav(m1)
            _write_test_wav(m2)
            # Zero-byte decoy should be ignored
            (ep_dir / "Track03_MASTER_MIX.wav").write_bytes(b"")

            manifest_path = ep_dir / "EP_BATCH_MANIFEST.json"
            _atomic_write_json(
                manifest_path,
                {
                    "ep_name": "Test EP",
                    "tracks": [
                        {"title": "Track01", "outputs": {"wav": str(m1)}},
                        {"title": "Track02", "outputs": {"wav": str(m2)}},
                    ],
                },
            )

            # 1. Batch Decisions API run with mocked gemini-decision-2 + manifest enrichment
            res = run_master_qc_gate(
                target_path=str(ep_dir),
                batch_mode=True,
                api_key="AIzaMockDecisionKey123",
                save_report=True,
                update_batch_manifest=True,
                config_path=tmp_dir / "no_cfg.json",
                client_factory=_FakeClient,
                log_callback=lambda _: None,
            )
            assert res["status"] == "ok", res
            assert res["overall_verdict"] == "PASS"
            assert res["counts"]["PASS"] == 2
            assert res["average_score_5"] == 4.45
            assert recorded_models == ["gemini-decision-2", "gemini-decision-2"]
            assert res["manifest_updated"] is True
            assert Path(res["report_path"]).is_file() and Path(res["report_path"]).stat().st_size > 0
            assert not list(ep_dir.glob("*.tmp"))

            updated_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert updated_manifest["qc_gate"]["overall_verdict"] == "PASS"
            assert len(updated_manifest["qc_gate"]["tracks"]) == 2

            # 2. Single-track offline local DSP fallback
            offline = run_master_qc_gate(
                target_path=str(m1),
                batch_mode=False,
                offline_only=True,
                save_report=False,
                log_callback=lambda _: None,
            )
            assert offline["status"] == "ok" and offline["used_cloud"] is False
            assert len(offline["tracks"]) == 1 and offline["tracks"][0]["source"] == "local-dsp-qc"

            # 3. Missing path returns clean error
            missing = run_master_qc_gate(target_path=str(tmp_dir / "nope"), offline_only=True, log_callback=lambda _: None)
            assert missing["status"] == "error"

        print("[PASS] hms_master_qc self-test passed.")
        return True
    except Exception as exc:
        logger.exception("hms_master_qc self-test failed")
        print(f"[FAIL] hms_master_qc self-test failed: {exc}")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Automated Master & EP Batch QC Gate (Gemini Decisions API)")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--target", type=str, default="", help="Master WAV/FLAC/MP3 file or song/EP batch folder")
    parser.add_argument("--batch", action="store_true", help="Scan folder/EP_BATCH_MANIFEST.json for all masters")
    args = parser.parse_args()

    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    if not args.target:
        parser.error("--target is required unless --selftest is specified")

    out = run_master_qc_gate(target_path=args.target, batch_mode=args.batch)
    print(json.dumps(out, indent=2, ensure_ascii=False))
