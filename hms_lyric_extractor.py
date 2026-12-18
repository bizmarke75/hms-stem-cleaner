"""Free-Tier Vocal Stem Lyric & Timing Extractor powered by Gemini Transcribe 1.

Uses ``gemini-transcribe-1`` (with ``gemini-3.5-transcribe`` fallback) over the
official ``google-genai`` Interactions API (``api_version="v1beta"``) to extract
word-level timestamps and optional speaker diarization (lead vs. backing vocals)
from an isolated HMS Vocal stem, then atomically exports:
  - Synced ``.lrc`` lyrics
  - Subtitle ``.srt`` cues
  - REAPER Regions CSV (``#,Name,Start,End,Length,Color``)
  - Structured ``_LYRICS_TIMING.json`` metadata
"""

from __future__ import annotations

import argparse
import csv
import io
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

TRANSCRIBE_MODELS: Tuple[str, ...] = (
    "gemini-transcribe-1",
    "gemini-3.5-transcribe",
)

SUPPORTED_AUDIO_EXTS: Tuple[str, ...] = (".wav", ".flac", ".mp3", ".m4a", ".ogg")


def _atomic_write_bytes(target_path: Path, raw_bytes: bytes) -> Path:
    """Atomically write non-empty bytes to ``target_path`` with fsync and os.replace."""
    if not raw_bytes:
        raise ValueError(f"Refusing to write 0 bytes to {target_path}")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f"{target_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(raw_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise IOError(f"Atomic write produced 0 bytes: {tmp_path}")
        os.replace(tmp_path, target_path)
        return target_path
    except Exception:
        logger.exception("Failed atomic write to %s", target_path)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _atomic_write_text(target_path: Path, text: str) -> Path:
    """Atomically write UTF-8 text to ``target_path``."""
    return _atomic_write_bytes(target_path, text.encode("utf-8"))


def _atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> Path:
    """Atomically write formatted JSON to ``target_path``."""
    return _atomic_write_text(target_path, json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def find_vocal_stem(target_path: str) -> Optional[Path]:
    """Locate the highest-priority non-empty vocal stem from a file path or song directory.

    Priority when scanning a directory:
      1. Cleaned/glued vocal stem inside ``Vocals/`` (or filename containing vocal/vox/lead/acapella).
      2. Raw vocal stem.
      3. Any remaining non-empty audio file if no vocal-named file exists.
    """
    raw = (target_path or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.exists():
        return None

    if p.is_file():
        if p.suffix.lower() in SUPPORTED_AUDIO_EXTS and p.stat().st_size > 0:
            return p
        return None

    candidates: List[Tuple[int, Path]] = []
    for root, _, files in os.walk(p):
        if "_HMS_Rollback_Vault" in root:
            continue
        parent_low = Path(root).name.lower()
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext not in SUPPORTED_AUDIO_EXTS:
                continue
            full_p = Path(root) / fname
            try:
                if not full_p.is_file() or full_p.stat().st_size <= 0:
                    continue
            except OSError:
                continue

            low = fname.lower()
            is_vocal = (
                parent_low == "vocals"
                or any(k in low for k in ("vocal", "vox", "acapella", "lead_vox", "lead"))
            )
            is_master = any(k in low for k in ("master_mix", "ep_master", "gemini_tuned"))
            if is_vocal and "glued" in low:
                rank = 0
            elif is_vocal and "clean" in low:
                rank = 1
            elif is_vocal:
                rank = 2
            elif is_master:
                rank = 4
            else:
                rank = 3
            candidates.append((rank, full_p))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1].name.casefold()))
    return candidates[0][1]


def parse_offset_seconds(raw_offset: Any) -> float:
    """Parse protobuf duration strings (e.g. '12.350s') or numeric seconds into float seconds."""
    if raw_offset is None:
        return 0.0
    if isinstance(raw_offset, (int, float)):
        return max(0.0, float(raw_offset))
    text = str(raw_offset).strip().lower()
    if text.endswith("ms"):
        try:
            return max(0.0, float(text[:-2]) / 1000.0)
        except ValueError:
            return 0.0
    if text.endswith("s"):
        text = text[:-1]
    try:
        return max(0.0, float(text))
    except ValueError:
        return 0.0


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    """Read an attribute or dictionary key safely."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def extract_word_timings(interaction: Any) -> Tuple[str, List[Dict[str, Any]]]:
    """Extract full transcript text and WordInfo timing records from a Transcribe Interaction.

    Supports both direct ``word_info.text`` fields and UTF-8 byte-offset slicing
    (``start_index`` / ``end_index``) into ``content.text`` per Gemini Transcribe 1 specs.
    """
    text_segments: List[str] = []
    words: List[Dict[str, Any]] = []

    steps = _get_field(interaction, "steps") or _get_field(interaction, "outputs") or []
    for step in steps:
        contents = _get_field(step, "content")
        if contents is None:
            contents = [step]
        for part in contents:
            part_text = _get_field(part, "text")
            if isinstance(part_text, str) and part_text:
                text_segments.append(part_text)
            part_bytes = part_text.encode("utf-8") if isinstance(part_text, str) else b""

            annotations = _get_field(part, "annotations") or []
            for ann in annotations:
                ann_type = str(_get_field(ann, "type") or "").lower()
                if ann_type and ann_type != "word_info":
                    continue
                word_txt = _get_field(ann, "text")
                start_idx = _get_field(ann, "start_index")
                end_idx = _get_field(ann, "end_index")
                if not word_txt and part_bytes and start_idx is not None and end_idx is not None:
                    try:
                        word_txt = part_bytes[int(start_idx) : int(end_idx)].decode("utf-8", errors="replace")
                    except Exception:
                        word_txt = ""
                word_clean = str(word_txt or "").strip()
                if not word_clean:
                    continue
                start_s = parse_offset_seconds(_get_field(ann, "start_offset"))
                end_s = parse_offset_seconds(_get_field(ann, "end_offset"))
                if end_s < start_s:
                    end_s = start_s
                speaker = str(_get_field(ann, "speaker") or "").strip()
                words.append(
                    {
                        "word": word_clean,
                        "start_sec": round(start_s, 3),
                        "end_sec": round(end_s, 3),
                        "speaker": speaker,
                    }
                )

    output_text = _get_field(interaction, "output_text")
    full_text = str(output_text).strip() if isinstance(output_text, str) and output_text.strip() else " ".join(text_segments).strip()
    if not full_text and words:
        full_text = " ".join(w["word"] for w in words)

    words.sort(key=lambda w: (w["start_sec"], w["end_sec"]))
    return full_text, words


def group_words_into_lines(
    words: Sequence[Dict[str, Any]],
    fallback_text: str = "",
    max_gap_sec: float = 1.35,
    max_words_per_line: int = 10,
) -> List[Dict[str, Any]]:
    """Group word-level timings into lyric lines split on pauses, speaker changes, or punctuation."""
    if not words:
        clean = (fallback_text or "").strip()
        if not clean:
            return []
        raw_lines = [ln.strip() for ln in re.split(r"[\r\n]+|(?<=[.!?])\s+", clean) if ln.strip()]
        return [
            {
                "index": idx + 1,
                "start_sec": round(idx * 4.0, 3),
                "end_sec": round((idx + 1) * 4.0, 3),
                "speaker": "",
                "text": ln,
            }
            for idx, ln in enumerate(raw_lines)
        ]

    lines: List[Dict[str, Any]] = []
    bucket: List[Dict[str, Any]] = []

    def _flush() -> None:
        if not bucket:
            return
        lines.append(
            {
                "index": len(lines) + 1,
                "start_sec": round(float(bucket[0]["start_sec"]), 3),
                "end_sec": round(max(float(bucket[-1]["end_sec"]), float(bucket[0]["start_sec"]) + 0.2), 3),
                "speaker": str(bucket[0].get("speaker") or ""),
                "text": " ".join(str(w["word"]) for w in bucket).strip(),
            }
        )
        bucket.clear()

    for word in words:
        if bucket:
            prev = bucket[-1]
            gap = float(word["start_sec"]) - float(prev["end_sec"])
            speaker_changed = bool(word.get("speaker")) and bool(prev.get("speaker")) and word["speaker"] != prev["speaker"]
            prev_ended_sentence = bool(re.search(r"[.!?]$", str(prev["word"])))
            if gap >= max_gap_sec or speaker_changed or prev_ended_sentence or len(bucket) >= max_words_per_line:
                _flush()
        bucket.append(word)
    _flush()
    return lines


def _fmt_lrc_ts(seconds: float) -> str:
    """Format seconds as [mm:ss.xx] for synced LRC files."""
    sec = max(0.0, float(seconds))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"[{mins:02d}:{rem:05.2f}]"


def _fmt_srt_ts(seconds: float) -> str:
    """Format seconds as HH:MM:SS,mmm for SRT subtitle files."""
    ms_total = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def format_lrc(lines: Sequence[Dict[str, Any]], song_name: str = "") -> str:
    """Render timed lyric lines as a standard synced LRC file."""
    speakers = {ln.get("speaker") for ln in lines if ln.get("speaker")}
    show_speaker = len(speakers) > 1
    out: List[str] = []
    if song_name:
        out.append(f"[ti:{song_name}]")
    out.append("[by:HMS Unified Studio Suite - Gemini Transcribe 1]")
    for ln in lines:
        prefix = f"({ln['speaker']}) " if (show_speaker and ln.get("speaker")) else ""
        out.append(f"{_fmt_lrc_ts(ln['start_sec'])}{prefix}{ln['text']}")
    return "\n".join(out).strip() + "\n"


def format_srt(lines: Sequence[Dict[str, Any]]) -> str:
    """Render timed lyric lines as an SRT caption file."""
    speakers = {ln.get("speaker") for ln in lines if ln.get("speaker")}
    show_speaker = len(speakers) > 1
    blocks: List[str] = []
    for idx, ln in enumerate(lines, start=1):
        prefix = f"[{ln['speaker']}] " if (show_speaker and ln.get("speaker")) else ""
        blocks.append(
            f"{idx}\n{_fmt_srt_ts(ln['start_sec'])} --> {_fmt_srt_ts(ln['end_sec'])}\n{prefix}{ln['text']}"
        )
    return "\n\n".join(blocks).strip() + "\n"


def format_reaper_regions_csv(lines: Sequence[Dict[str, Any]]) -> str:
    """Render timed lyric phrases in REAPER Regions CSV import format."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["#", "Name", "Start", "End", "Length", "Color"])
    for idx, ln in enumerate(lines, start=1):
        start_s = max(0.0, float(ln["start_sec"]))
        end_s = max(start_s + 0.1, float(ln["end_sec"]))
        length_s = round(end_s - start_s, 3)
        spk = f"[{ln['speaker']}] " if ln.get("speaker") else ""
        label = f"{spk}{ln['text']}"[:64]
        writer.writerow([f"R{idx}", label, f"{start_s:.3f}", f"{end_s:.3f}", f"{length_s:.3f}", ""])
    return buf.getvalue()


def compute_vocal_phrase_stats(
    lines: Sequence[Dict[str, Any]],
    words: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Compute vocal cadence metrics to guide HMS Track 2 Vocal Gate & Dynamic Vocal Rider."""
    speakers = sorted({str(w.get("speaker")) for w in words if w.get("speaker")})
    if not speakers:
        speakers = sorted({str(ln.get("speaker")) for ln in lines if ln.get("speaker")})

    active_sec = sum(max(0.0, float(ln["end_sec"]) - float(ln["start_sec"])) for ln in lines)
    word_count = len(words) if words else sum(len(str(ln.get("text", "")).split()) for ln in lines)
    wpm = round((word_count / active_sec) * 60.0, 1) if active_sec > 0.5 else 0.0

    return {
        "word_count": word_count,
        "line_count": len(lines),
        "speaker_count": len(speakers),
        "speakers": speakers,
        "vocal_active_sec": round(active_sec, 2),
        "vocal_density_wpm": wpm,
    }


def build_transcribe_client(api_key: str, timeout_ms: int = 180_000) -> Any:
    """Instantiate a ``v1beta`` ``google.genai.Client`` required for Gemini Transcribe 1."""
    from google import genai

    return genai.Client(
        api_key=api_key,
        http_options={"api_version": "v1beta", "timeout": timeout_ms},
    )


def extract_vocal_lyrics(
    target_path: str,
    api_key: str = "",
    diarize: bool = True,
    language_codes: Optional[List[str]] = None,
    save_exports: bool = True,
    offline_only: bool = False,
    config_path: Optional[Path | str] = None,
    client_factory: Callable[[str], Any] = build_transcribe_client,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Transcribe a vocal stem with ``gemini-transcribe-1`` and export LRC, SRT, and REAPER CSV.

    Parameters:
        target_path: Vocal audio file or song folder containing stems.
        api_key: Optional explicit Gemini API key.
        diarize: Enable speaker diarization (distinguishes lead vs. backing vocals).
        language_codes: Optional list of BCP-47 language codes; omit/empty for auto-detect.
        save_exports: Atomically save ``.lrc``, ``.srt``, REAPER ``.csv``, and ``.json``.
        offline_only: Skip cloud API calls (used by isolated self-tests).
        config_path: Optional credential config path override.
        client_factory: Injectable ``genai.Client`` builder for testing.
        log_callback: Status logging callback.

    Returns:
        Structured dictionary with transcript, lines, words, stats, model_used, and export paths.
    """
    vocal_file = find_vocal_stem(target_path)
    if vocal_file is None:
        msg = f"No non-empty vocal audio file found at: {target_path or '(none selected)'}"
        log_callback(f"[ERROR] {msg}")
        return {"status": "error", "message": msg}

    base_target = Path(target_path)
    output_dir = base_target if base_target.is_dir() else vocal_file.parent
    raw_song = output_dir.name if base_target.is_dir() else vocal_file.stem
    song_name = re.sub(r"(_Stems|_Vocals|_CLEAN|_GLUED)$", "", raw_song, flags=re.IGNORECASE) or "HMS_Song"
    safe_song = re.sub(r'[<>:"/\\|?*]+', "_", song_name).strip() or "HMS_Song"

    import hms_gemini_studio as studio

    resolved_key = "" if offline_only else studio.resolve_gemini_api_key(
        api_key,
        config_path=config_path or studio.CONFIG_FILE_PATH,
    )
    if not resolved_key:
        msg = (
            "No Gemini API key configured. Save a Free-Tier Google AI Studio key in the top API Vault "
            "to run Gemini Transcribe 1 lyric extraction."
        )
        log_callback(f"[INFO] {msg}")
        return {
            "status": "needs_key",
            "message": msg,
            "song_name": song_name,
            "vocal_file": str(vocal_file),
            "transcript": "",
            "lines": [],
            "words": [],
            "stats": compute_vocal_phrase_stats([], []),
            "exports": {},
        }

    mode_cfg: Dict[str, Any] = {
        "type": "verbatim",
        "timestamp_granularities": ["word"],
    }
    if diarize:
        mode_cfg["diarization_mode"] = "speaker"

    transcribe_cfg: Dict[str, Any] = {"mode": mode_cfg}
    clean_langs = [str(code).strip() for code in (language_codes or []) if str(code).strip()]
    if clean_langs:
        transcribe_cfg["language_codes"] = clean_langs

    client = client_factory(resolved_key)
    uploaded_file = None
    last_err = "No transcription model succeeded."
    used_model = ""
    interaction = None

    try:
        log_callback(f"[RUN] Uploading vocal stem to Gemini Files API: {vocal_file.name} ...")
        uploaded_file = client.files.upload(file=str(vocal_file))
        file_uri = getattr(uploaded_file, "uri", None) or (uploaded_file.get("uri") if isinstance(uploaded_file, dict) else "")
        mime_type = getattr(uploaded_file, "mime_type", None) or (
            uploaded_file.get("mime_type") if isinstance(uploaded_file, dict) else "audio/wav"
        )
        if not file_uri:
            raise RuntimeError("Files API upload succeeded without returning a file URI.")

        for model_name in TRANSCRIBE_MODELS:
            try:
                log_callback(
                    f"[RUN] Transcribing '{vocal_file.name}' via {model_name} (v1beta, word timestamps"
                    f"{', diarization' if diarize else ''})..."
                )
                interaction = client.interactions.create(
                    model=model_name,
                    input=[{"type": "audio", "uri": file_uri, "mime_type": mime_type}],
                    generation_config={"transcription_config": transcribe_cfg},
                )
                used_model = model_name
                break
            except Exception as exc:
                last_err = f"{model_name}: {exc}"
                logger.warning("Gemini transcribe failed on %s: %s", model_name, exc)
                err_up = str(exc).upper()
                if "401" in err_up or "API_KEY_INVALID" in err_up or "UNAUTHENTICATED" in err_up:
                    break
                continue
    except Exception as exc:
        last_err = str(exc)
        logger.exception("Vocal lyric extraction upload/transcription failed for %s", vocal_file)
    finally:
        if uploaded_file is not None:
            up_name = getattr(uploaded_file, "name", None) or (
                uploaded_file.get("name") if isinstance(uploaded_file, dict) else None
            )
            if up_name and hasattr(client, "files") and hasattr(client.files, "delete"):
                try:
                    client.files.delete(name=up_name)
                except Exception:
                    logger.debug("Non-fatal cleanup error deleting uploaded Gemini file %s", up_name)

    if interaction is None:
        log_callback(f"[ERROR] Gemini Transcribe 1 failed: {last_err}")
        return {
            "status": "error",
            "message": f"Gemini Transcribe 1 failed: {last_err}",
            "song_name": song_name,
            "vocal_file": str(vocal_file),
        }

    transcript, words = extract_word_timings(interaction)
    lines = group_words_into_lines(words, fallback_text=transcript)
    stats = compute_vocal_phrase_stats(lines, words)
    lrc_text = format_lrc(lines, song_name=song_name)
    srt_text = format_srt(lines)
    reaper_csv_text = format_reaper_regions_csv(lines)

    exports: Dict[str, str] = {}
    if save_exports and output_dir.is_dir():
        lrc_path = _atomic_write_text(output_dir / f"{safe_song}_LYRICS.lrc", lrc_text)
        srt_path = _atomic_write_text(output_dir / f"{safe_song}_LYRICS.srt", srt_text)
        csv_path = _atomic_write_text(output_dir / f"{safe_song}_REAPER_VOCAL_REGIONS.csv", reaper_csv_text)
        json_path = _atomic_write_json(
            output_dir / f"{safe_song}_LYRICS_TIMING.json",
            {
                "song_name": song_name,
                "vocal_file": str(vocal_file),
                "model_used": used_model,
                "diarize": diarize,
                "stats": stats,
                "transcript": transcript,
                "lines": lines,
                "words": words,
            },
        )
        exports = {
            "lrc": str(lrc_path),
            "srt": str(srt_path),
            "reaper_csv": str(csv_path),
            "json": str(json_path),
        }
        log_callback(
            f"[SUCCESS] Exported synced LRC, SRT, REAPER CSV & JSON ({stats['word_count']} words, "
            f"{stats['line_count']} lines) -> {output_dir}"
        )

    return {
        "status": "ok",
        "model_used": used_model,
        "song_name": song_name,
        "vocal_file": str(vocal_file),
        "transcript": transcript,
        "lines": lines,
        "words": words,
        "stats": stats,
        "lrc_preview": lrc_text,
        "srt_preview": srt_text,
        "reaper_csv_preview": reaper_csv_text,
        "exports": exports,
    }


def _write_fixture_wav(path: Path, sr: int = 16000) -> None:
    """Create a tiny valid WAV fixture for isolated self-testing."""
    t = np.linspace(0.0, 0.5, int(sr * 0.5), endpoint=False)
    samples = (0.2 * np.sin(2.0 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())


def run_selftest() -> bool:
    """Run isolated self-tests for vocal stem discovery, UTF-8 byte-offset word timing, exports, and atomic I/O."""
    print("[RUN] hms_lyric_extractor self-test")
    try:
        recorded: Dict[str, Any] = {"deleted": []}

        class _FakeUploadedFile:
            name = "files/mock-vocal-123"
            uri = "https://generativelanguage.googleapis.com/v1beta/files/mock-vocal-123"
            mime_type = "audio/wav"

        class _FakeFilesAPI:
            def upload(self, file: str) -> _FakeUploadedFile:
                recorded["uploaded_file"] = file
                return _FakeUploadedFile()

            def delete(self, name: str) -> None:
                recorded["deleted"].append(name)

        class _FakeInteractionsAPI:
            def create(self, **kwargs: Any) -> Dict[str, Any]:
                recorded["create_kwargs"] = kwargs
                # Include a multibyte UTF-8 em-dash to verify UTF-8 byte-offset slicing!
                text = "Café lights burn—echoes rise"
                b_text = text.encode("utf-8")

                def _span(token: str) -> Tuple[int, int]:
                    b_tok = token.encode("utf-8")
                    s = b_text.index(b_tok)
                    return s, s + len(b_tok)

                s1, e1 = _span("Café")
                s2, e2 = _span("lights")
                s3, e3 = _span("burn")
                s4, e4 = _span("echoes")
                s5, e5 = _span("rise")
                return {
                    "id": "int_transcribe_1",
                    "output_text": text,
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [
                                {
                                    "type": "text",
                                    "text": text,
                                    "annotations": [
                                        {"type": "word_info", "start_index": s1, "end_index": e1, "start_offset": "0.500s", "end_offset": "0.950s", "speaker": "spk:0"},
                                        {"type": "word_info", "start_index": s2, "end_index": e2, "start_offset": "1.000s", "end_offset": "1.400s", "speaker": "spk:0"},
                                        {"type": "word_info", "start_index": s3, "end_index": e3, "start_offset": "1.450s", "end_offset": "1.900s", "speaker": "spk:0"},
                                        {"type": "word_info", "start_index": s4, "end_index": e4, "start_offset": "3.800s", "end_offset": "4.300s", "speaker": "spk:1"},
                                        {"type": "word_info", "start_index": s5, "end_index": e5, "start_offset": "4.350s", "end_offset": "4.900s", "speaker": "spk:1"},
                                    ],
                                }
                            ],
                        }
                    ],
                }

        class _FakeClient:
            def __init__(self, _key: str) -> None:
                self.files = _FakeFilesAPI()
                self.interactions = _FakeInteractionsAPI()

        with tempfile.TemporaryDirectory(prefix="hms_lyric_test_") as tmp:
            tmp_dir = Path(tmp)
            song_dir = tmp_dir / "Signal_Test_Stems"
            (song_dir / "Vocals").mkdir(parents=True)
            (song_dir / "Music").mkdir(parents=True)
            _write_fixture_wav(song_dir / "Music" / "guitar.wav")
            vox_clean = song_dir / "Vocals" / "Signal_Vocals_CLEAN.wav"
            _write_fixture_wav(vox_clean)
            # Zero-byte decoy should be ignored
            (song_dir / "Vocals" / "Signal_Vocals_GLUED.wav").write_bytes(b"")

            # 1. Vocal discovery selects non-empty CLEAN vocal over 0-byte GLUED and Music
            picked = find_vocal_stem(str(song_dir))
            assert picked == vox_clean, f"Expected {vox_clean}, got {picked}"
            assert find_vocal_stem(str(tmp_dir / "missing")) is None

            # 2. Full mocked Gemini Transcribe 1 extraction + UTF-8 byte offsets + speaker split
            res = extract_vocal_lyrics(
                target_path=str(song_dir),
                api_key="AIzaMockTranscribeKey123",
                diarize=True,
                save_exports=True,
                config_path=tmp_dir / "no_cfg.json",
                client_factory=_FakeClient,
                log_callback=lambda _: None,
            )
            assert res["status"] == "ok", res
            assert res["model_used"] == "gemini-transcribe-1"
            assert recorded["create_kwargs"]["model"] == "gemini-transcribe-1"
            assert recorded["deleted"] == ["files/mock-vocal-123"], "Uploaded file must be cleaned up"
            assert res["stats"]["word_count"] == 5
            assert res["stats"]["line_count"] == 2  # split on speaker + 1.9s pause
            assert res["stats"]["speaker_count"] == 2
            assert res["words"][0]["word"] == "Café"
            assert "[00:00.50](spk:0) Café lights burn" in res["lrc_preview"]
            assert "00:00:03,800 --> 00:00:04,900" in res["srt_preview"]
            assert "#,Name,Start,End,Length,Color" in res["reaper_csv_preview"]

            # 3. Verify all 4 atomic export files exist, non-zero, and no .tmp files remain
            for key in ("lrc", "srt", "reaper_csv", "json"):
                p = Path(res["exports"][key])
                assert p.is_file() and p.stat().st_size > 0, f"Missing/empty export: {key}"
            assert not list(song_dir.glob("*.tmp"))

            # 4. Verify offline / missing-key graceful status
            needs_key = extract_vocal_lyrics(
                target_path=str(song_dir),
                offline_only=True,
                log_callback=lambda _: None,
            )
            assert needs_key["status"] == "needs_key"

        print("[PASS] hms_lyric_extractor self-test passed.")
        return True
    except Exception as exc:
        logger.exception("hms_lyric_extractor self-test failed")
        print(f"[FAIL] hms_lyric_extractor self-test failed: {exc}")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Vocal Stem Lyric & Timing Extractor (Gemini Transcribe 1)")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--target", type=str, default="", help="Vocal WAV file or song stems folder")
    parser.add_argument("--no-diarize", action="store_true", help="Disable speaker diarization")
    args = parser.parse_args()

    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    if not args.target:
        parser.error("--target is required unless --selftest is specified")

    out = extract_vocal_lyrics(target_path=args.target, diarize=(not args.no_diarize))
    print(json.dumps({k: v for k, v in out.items() if k != "words"}, indent=2, ensure_ascii=False))
