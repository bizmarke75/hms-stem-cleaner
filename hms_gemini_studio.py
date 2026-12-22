"""Gemini 4 Multimodal Mix Coach & Live Studio Advisor for HMS Unified Studio Suite.

Uses the official ``google-genai`` Python SDK Interactions API
(``client.interactions.create``) with Free-Tier-compatible Gemini 4 models
(``gemini-4-hydrogen`` -> ``gemini-3.5-flash-lite`` -> ``gemini-3.1-flash-lite``)
for:
  1. Multimodal audio + acoustic telemetry mix critique and Suno v6 tag crafting.
  2. Stateful multi-turn mix coaching chained via ``previous_interaction_id``.
  3. Safe, studio-clamped mix lever recommendations ready for 1-click UI apply.
  4. Deterministic local DSP fallback when offline or without a Gemini API key.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

CONFIG_FILE_PATH = Path.home() / ".mvsep_hms_config.json"

# Free-Tier-first model chains:
# - Fast default (~2-6s): gemini-3.5-flash-lite -> gemini-4-hydrogen -> gemini-3.1-flash-lite
# - Deep mode (~25-35s): gemini-4-hydrogen -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite
GEMINI_FREE_TIER_MODELS: Tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
)

GEMINI_FAST_FREE_TIER_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.1-flash-lite",
)


def resolve_model_chain(preferred_model: str = "") -> Tuple[str, ...]:
    """Return an ordered Free-Tier model fallback tuple prioritizing ``preferred_model``."""
    pref = (preferred_model or "").strip().lower()
    if pref in ("fast", "gemini-3.5-flash-lite"):
        return GEMINI_FAST_FREE_TIER_MODELS
    if pref in ("deep", "gemini-4-hydrogen"):
        return GEMINI_FREE_TIER_MODELS
    if pref == "gemini-3.1-flash-lite":
        return ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-4-hydrogen")
    return GEMINI_FAST_FREE_TIER_MODELS

MAX_STORED_SESSIONS = 32
_SESSION_LOCK = threading.Lock()
_COACH_SESSIONS: Dict[str, Dict[str, Any]] = {}

MIX_COACH_SYSTEM_INSTRUCTION = (
    "You are an expert studio mixing and mastering engineer integrated inside "
    "HMS Unified Studio Suite (337 West Productions). The suite uses a three-bus "
    "architecture: Vocals (Green Vocal Box: gate, de-esser, dynamic vocal rider, "
    "MJUCjr compressor), Rhythm (Red Rhythm Box: sub-bass mono/weight, CHOWTape "
    "analog drive), and Music (Blue Music Box: TDR Nova dynamic vocal pocket EQ "
    "at ~2.5 kHz), summed into a 4x true-peak brickwall master limiter. "
    "Give concise, actionable, studio-accurate advice grounded in the provided "
    "acoustic telemetry, current mixer settings, and audio excerpt. Never invent "
    "unmeasured frequencies or recommend out-of-range values."
)

ADVISOR_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "One-sentence headline diagnosis of the current mix.",
        },
        "mix_style": {
            "type": "string",
            "enum": ["heavy", "acoustic"],
            "description": "Recommended HMS mix style mode.",
        },
        "mix_notes": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 3,
            "maxItems": 5,
            "description": "3 to 5 concise engineering critique bullets referencing Vocals, Rhythm, Music, and Master headroom.",
        },
        "suno_tags": {
            "type": "string",
            "description": "Comma-separated Suno v6 Custom Mode style tags under 240 characters.",
        },
        "suggested_mix_settings": {
            "type": "object",
            "properties": {
                "mix_style": {"type": "string", "enum": ["heavy", "acoustic"]},
                "vocal_gate_db": {"type": "number"},
                "master_ceiling_db": {"type": "number"},
                "bus_weights": {
                    "type": "object",
                    "properties": {
                        "Vocals": {"type": "number"},
                        "Rhythm": {"type": "number"},
                        "Music": {"type": "number"},
                    },
                    "required": ["Vocals", "Rhythm", "Music"],
                },
                "vst_overrides": {
                    "type": "object",
                    "properties": {
                        "nova_music_pocket_db": {"type": "number"},
                        "mjuc_compress": {"type": "number"},
                        "mjuc_makeup": {"type": "number"},
                        "rhythm_tape_drive": {"type": "number"},
                        "v15_deesser_max_reduction_db": {"type": "number"},
                        "v15_vocal_rider_range_db": {"type": "number"},
                        "v15_sub_xover_hz": {"type": "number"},
                        "v15_sub_weight_db": {"type": "number"},
                        "v19_master_eq_enable": {"type": "boolean"},
                        "v19_master_eq_preset": {
                            "type": "string",
                            "enum": [
                                "flat",
                                "industrial_metal",
                                "acoustic_rock",
                                "dark_synth_pop",
                                "hiphop_sub",
                                "warm_vintage",
                                "custom",
                            ],
                        },
                        "v19_eq_low_db": {"type": "number"},
                        "v19_eq_mud_db": {"type": "number"},
                        "v19_eq_presence_db": {"type": "number"},
                        "v19_eq_bite_db": {"type": "number"},
                        "v19_eq_air_db": {"type": "number"},
                        "v19_eq_tilt_db": {"type": "number"},
                    },
                    "required": [
                        "nova_music_pocket_db",
                        "mjuc_compress",
                        "mjuc_makeup",
                        "rhythm_tape_drive",
                    ],
                },
            },
            "required": ["mix_style", "vocal_gate_db", "bus_weights", "vst_overrides"],
        },
    },
    "required": ["summary", "mix_style", "mix_notes", "suno_tags", "suggested_mix_settings"],
}

COACH_REPLY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "reply": {
            "type": "string",
            "description": "Concise, practical mix-engineering answer tailored to the user's question and active song.",
        },
        "action_items": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 0,
            "maxItems": 4,
            "description": "Optional short step-by-step mixer actions.",
        },
        "suno_tags": {
            "type": "string",
            "description": "Optional updated Suno v6 style tags under 240 chars, or empty string if unchanged.",
        },
        "has_lever_changes": {
            "type": "boolean",
            "description": "True if suggested_mix_settings contains concrete mixer slider updates.",
        },
        "suggested_mix_settings": {
            "type": "object",
            "properties": {
                "mix_style": {"type": "string", "enum": ["heavy", "acoustic"]},
                "vocal_gate_db": {"type": "number"},
                "master_ceiling_db": {"type": "number"},
                "bus_weights": {
                    "type": "object",
                    "properties": {
                        "Vocals": {"type": "number"},
                        "Rhythm": {"type": "number"},
                        "Music": {"type": "number"},
                    },
                },
                "vst_overrides": {
                    "type": "object",
                    "properties": {
                        "nova_music_pocket_db": {"type": "number"},
                        "mjuc_compress": {"type": "number"},
                        "mjuc_makeup": {"type": "number"},
                        "rhythm_tape_drive": {"type": "number"},
                        "v15_deesser_max_reduction_db": {"type": "number"},
                        "v15_vocal_rider_range_db": {"type": "number"},
                        "v15_sub_xover_hz": {"type": "number"},
                        "v15_sub_weight_db": {"type": "number"},
                        "v19_master_eq_enable": {"type": "boolean"},
                        "v19_master_eq_preset": {"type": "string"},
                        "v19_eq_low_db": {"type": "number"},
                        "v19_eq_mud_db": {"type": "number"},
                        "v19_eq_presence_db": {"type": "number"},
                        "v19_eq_bite_db": {"type": "number"},
                        "v19_eq_air_db": {"type": "number"},
                        "v19_eq_tilt_db": {"type": "number"},
                    },
                },
            },
        },
    },
    "required": ["reply", "action_items", "has_lever_changes"],
}


def _atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> Path:
    """Atomically write a JSON document with flush, fsync, non-zero verification, and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2, default=str).encode("utf-8")
    if not raw:
        raise ValueError(f"Refusing to write 0 bytes to {target_path}")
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


def _clamp(value: Any, low: float, high: float, decimals: int = 2, fallback: Optional[float] = None) -> float:
    """Clamp a numeric value to [low, high] and round safely."""
    try:
        num = float(value)
        if not np.isfinite(num):
            raise ValueError("Non-finite float")
    except (TypeError, ValueError):
        num = float(fallback if fallback is not None else low)
    return round(max(low, min(high, num)), decimals)


def resolve_gemini_api_key(
    explicit_key: str = "",
    config_path: Path | str = CONFIG_FILE_PATH,
) -> str:
    """Resolve Gemini API key from explicit arg, saved config JSON, or GEMINI_API_KEY env."""
    candidates: List[str] = []
    if explicit_key and str(explicit_key).strip():
        candidates.append(str(explicit_key).strip())

    cfg_file = Path(config_path)
    if cfg_file.is_file() and cfg_file.stat().st_size > 0:
        try:
            stored = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                val = str(stored.get("gemini_api_key") or stored.get("gemini_key") or "").strip()
                if val:
                    candidates.append(val)
        except Exception:
            logger.exception("Failed reading Gemini API key from %s", cfg_file)

    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        candidates.append(env_key)

    for key in candidates:
        if "YourActualKey" in key or "PASTE_" in key.upper():
            continue
        return key
    return ""


def build_gemini_client(
    api_key: str,
    timeout_ms: int = 25_000,
    max_attempts: int = 1,
) -> Any:
    """Instantiate the official ``google.genai.Client`` for the Interactions API.

    Configures a bounded per-request timeout and disables silent multi-attempt SDK
    retries by default (``attempts=1``) so rate limits (HTTP 429) or stalled Deep
    model calls fail over immediately to the next Free-Tier model in the chain
    without hanging for minutes or burning daily quota.

    Parameters:
        api_key: Valid Google AI Studio Gemini API key.
        timeout_ms: HTTP request timeout in milliseconds (default 25,000 ms).
        max_attempts: Total SDK attempts per request (default 1 = fail fast).

    Returns:
        Configured ``google.genai.Client`` instance.
    """
    from google import genai

    return genai.Client(
        api_key=api_key,
        http_options={
            "timeout": int(timeout_ms),
            "retry_options": {"attempts": max(1, int(max_attempts))},
        },
    )


def _format_gemini_failover_notice(
    model_name: str,
    exc: Exception,
    elapsed_sec: float,
    next_model: str = "",
) -> str:
    """Format a concise, actionable log message when a Gemini model fails over."""
    err_str = str(exc or "")
    err_upper = err_str.upper()
    if "429" in err_upper or "TOO_MANY_REQUESTS" in err_upper or "RATE LIMIT" in err_upper or "QUOTA" in err_upper:
        reason = "Free-Tier rate/daily quota limit (HTTP 429)"
    elif "TIMEOUT" in err_upper or "TIMED OUT" in err_upper or isinstance(exc, TimeoutError):
        reason = f"timed out after {elapsed_sec:.1f}s"
    elif "503" in err_upper or "UNAVAILABLE" in err_upper or "OVERLOADED" in err_upper:
        reason = "service busy/unavailable (HTTP 503)"
    else:
        short_err = err_str.splitlines()[0][:140] if err_str else type(exc).__name__
        reason = f"failed after {elapsed_sec:.1f}s ({short_err})"

    if next_model:
        return f"[INFO] {model_name} {reason} -> failing over immediately to {next_model}..."
    return f"[INFO] {model_name} {reason}."


def _extract_interaction_text(interaction: Any) -> str:
    """Safely extract text output from a ``google-genai`` Interaction response."""
    output_text = getattr(interaction, "output_text", None)
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    # Fallback inspection over steps / outputs in case SDK shape differs
    for attr in ("steps", "outputs"):
        items = getattr(interaction, attr, None)
        if not items:
            continue
        chunks: List[str] = []
        for item in items:
            if isinstance(item, dict):
                if item.get("type") == "text" and item.get("text"):
                    chunks.append(str(item["text"]))
                for part in item.get("content", []) or []:
                    if isinstance(part, dict) and part.get("type") == "text" and part.get("text"):
                        chunks.append(str(part["text"]))
            else:
                txt = getattr(item, "text", None)
                if txt:
                    chunks.append(str(txt))
                content = getattr(item, "content", None) or []
                for part in content:
                    ptxt = getattr(part, "text", None)
                    if ptxt:
                        chunks.append(str(ptxt))
        if chunks:
            return "\n".join(chunks).strip()
    return ""


def _parse_json_object(raw_text: str) -> Dict[str, Any]:
    """Parse a JSON object from model output, stripping markdown code fences if present."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object from Gemini response")
    return parsed


def sanitize_suggested_mix_settings(
    raw_settings: Optional[Dict[str, Any]],
    base_mix_payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Clamp Gemini-proposed mix levers to safe HMS Unified Studio Suite boundaries."""
    base = base_mix_payload if isinstance(base_mix_payload, dict) else {}
    base_bw = base.get("bus_weights") if isinstance(base.get("bus_weights"), dict) else {}
    base_vst = base.get("vst_overrides") if isinstance(base.get("vst_overrides"), dict) else {}

    src = raw_settings if isinstance(raw_settings, dict) else {}
    bw = src.get("bus_weights") if isinstance(src.get("bus_weights"), dict) else {}
    vst = src.get("vst_overrides") if isinstance(src.get("vst_overrides"), dict) else {}

    style_raw = str(src.get("mix_style") or base.get("mix_style") or "heavy").strip().lower()
    mix_style = style_raw if style_raw in ("heavy", "acoustic") else "heavy"

    tape_val = _clamp(
        vst.get(
            "rhythm_tape_drive",
            vst.get("chow_rhythm_drive", base_vst.get("rhythm_tape_drive", 0.35)),
        ),
        0.15,
        0.55,
        2,
        fallback=0.35,
    )

    return {
        "mix_style": mix_style,
        "vocal_gate_db": _clamp(
            src.get("vocal_gate_db", base.get("vocal_gate_db", -33.0)),
            -42.0,
            -22.0,
            1,
            fallback=-33.0,
        ),
        "master_ceiling_db": _clamp(
            src.get("master_ceiling_db", base.get("master_ceiling_db", -0.3)),
            -1.5,
            -0.1,
            2,
            fallback=-0.3,
        ),
        "bus_weights": {
            "Vocals": _clamp(bw.get("Vocals", base_bw.get("Vocals", 1.08)), 0.75, 1.35, 2, fallback=1.08),
            "Rhythm": _clamp(bw.get("Rhythm", base_bw.get("Rhythm", 1.00)), 0.75, 1.15, 2, fallback=1.00),
            "Music": _clamp(bw.get("Music", base_bw.get("Music", 0.88)), 0.65, 1.10, 2, fallback=0.88),
        },
        "vst_overrides": {
            "nova_music_pocket_db": _clamp(
                vst.get("nova_music_pocket_db", base_vst.get("nova_music_pocket_db", -2.5)),
                -4.5,
                -1.0,
                1,
                fallback=-2.5,
            ),
            "mjuc_compress": _clamp(
                vst.get("mjuc_compress", base_vst.get("mjuc_compress", 18.0)),
                8.0,
                26.0,
                1,
                fallback=18.0,
            ),
            "mjuc_makeup": _clamp(
                vst.get("mjuc_makeup", base_vst.get("mjuc_makeup", 2.0)),
                0.5,
                3.5,
                1,
                fallback=2.0,
            ),
            "rhythm_tape_drive": tape_val,
            "chow_rhythm_drive": tape_val,
            "v15_deesser_max_reduction_db": _clamp(
                vst.get(
                    "v15_deesser_max_reduction_db",
                    base_vst.get("v15_deesser_max_reduction_db", 4.0),
                ),
                0.0,
                10.0,
                1,
                fallback=4.0,
            ),
            "v15_vocal_rider_range_db": _clamp(
                vst.get(
                    "v15_vocal_rider_range_db",
                    base_vst.get("v15_vocal_rider_range_db", 4.0),
                ),
                0.0,
                8.0,
                1,
                fallback=4.0,
            ),
            "v15_sub_xover_hz": _clamp(
                vst.get("v15_sub_xover_hz", base_vst.get("v15_sub_xover_hz", 145.0)),
                80.0,
                200.0,
                1,
                fallback=145.0,
            ),
            "v15_sub_weight_db": _clamp(
                vst.get("v15_sub_weight_db", base_vst.get("v15_sub_weight_db", 1.1)),
                -2.0,
                2.5,
                2,
                fallback=1.1,
            ),
            "v19_master_eq_enable": bool(
                vst.get("v19_master_eq_enable", base_vst.get("v19_master_eq_enable", False))
            ),
            "v19_master_eq_preset": (
                str(vst.get("v19_master_eq_preset") or base_vst.get("v19_master_eq_preset") or "flat").strip().lower()
                if str(vst.get("v19_master_eq_preset") or base_vst.get("v19_master_eq_preset") or "flat").strip().lower()
                in {"flat", "industrial_metal", "acoustic_rock", "dark_synth_pop", "hiphop_sub", "warm_vintage", "custom", "matched_slot_a"}
                else "flat"
            ),
            "v19_eq_low_db": _clamp(vst.get("v19_eq_low_db", base_vst.get("v19_eq_low_db", 0.0)), -4.5, 4.5, 1, fallback=0.0),
            "v19_eq_mud_db": _clamp(vst.get("v19_eq_mud_db", base_vst.get("v19_eq_mud_db", 0.0)), -4.5, 4.5, 1, fallback=0.0),
            "v19_eq_presence_db": _clamp(vst.get("v19_eq_presence_db", base_vst.get("v19_eq_presence_db", 0.0)), -4.5, 4.5, 1, fallback=0.0),
            "v19_eq_bite_db": _clamp(vst.get("v19_eq_bite_db", base_vst.get("v19_eq_bite_db", 0.0)), -4.5, 4.5, 1, fallback=0.0),
            "v19_eq_air_db": _clamp(vst.get("v19_eq_air_db", base_vst.get("v19_eq_air_db", 0.0)), -4.5, 4.5, 1, fallback=0.0),
            "v19_eq_tilt_db": _clamp(vst.get("v19_eq_tilt_db", base_vst.get("v19_eq_tilt_db", 0.0)), -2.5, 2.5, 1, fallback=0.0),
        },
    }


def _collect_song_telemetry_and_audio(
    target_path: str,
    include_audio: bool = True,
    clip_duration_sec: float = 12.0,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Extract acoustic telemetry and optional 16 kHz base64 WAV excerpt for a song dir or WAV."""
    clean_path = (target_path or "").strip()
    if not clean_path or not os.path.exists(clean_path):
        return {
            "target_path": clean_path,
            "mode": "settings_only",
            "song_name": Path(clean_path).stem if clean_path else "Active_HMS_Session",
            "buses": {},
            "inline_audio_b64": "",
        }

    try:
        import hms_gemini_tuner as tuner

        telemetry = tuner.extract_audio_snippet_and_telemetry(
            clean_path,
            clip_duration_sec=clip_duration_sec,
            log_callback=log_callback,
        )
        if not isinstance(telemetry, dict) or telemetry.get("mode") in (None, "error"):
            return {
                "target_path": clean_path,
                "mode": "settings_only",
                "song_name": Path(clean_path).name or "Active_HMS_Session",
                "buses": {},
                "inline_audio_b64": "",
            }
        if not include_audio:
            telemetry["inline_audio_b64"] = ""
        return telemetry
    except Exception as exc:
        logger.warning("Telemetry extraction fallback for %s: %s", clean_path, exc)
        return {
            "target_path": clean_path,
            "mode": "settings_only",
            "song_name": Path(clean_path).stem or "Active_HMS_Session",
            "buses": {},
            "inline_audio_b64": "",
        }


def _build_local_fallback_advisor(
    song_name: str,
    telemetry: Dict[str, Any],
    mix_payload: Dict[str, Any],
    reason: str = "",
) -> Dict[str, Any]:
    """Build a deterministic local acoustic advisor report when Gemini cloud is unavailable."""
    buses = telemetry.get("buses") if isinstance(telemetry.get("buses"), dict) else {}
    raw_style = str(mix_payload.get("mix_style") or "heavy").strip().lower()

    baseline_profile: Dict[str, Any] = {}
    try:
        import hms_gemini_tuner as tuner

        if telemetry.get("mode") in ("stems", "master_wav"):
            baseline_profile = tuner._compute_local_baseline_profile(
                telemetry,
                current_params=mix_payload,
                log_callback=lambda _: None,
            )
    except Exception:
        logger.debug("Local baseline profile helper unavailable; using payload defaults.")

    mix_style = str(baseline_profile.get("mix_style") or (raw_style if raw_style in ("heavy", "acoustic") else "heavy"))
    suggested = sanitize_suggested_mix_settings(
        {
            "mix_style": mix_style,
            "vocal_gate_db": baseline_profile.get("vocal_gate_db", mix_payload.get("vocal_gate_db", -33.0)),
            "master_ceiling_db": mix_payload.get("master_ceiling_db", -0.3),
            "bus_weights": baseline_profile.get("bus_weights", mix_payload.get("bus_weights", {})),
            "vst_overrides": baseline_profile.get("vst_overrides", mix_payload.get("vst_overrides", {})),
        },
        base_mix_payload=mix_payload,
    )

    notes: List[str] = list(baseline_profile.get("ai_notes") or [])
    if not notes:
        bw = suggested["bus_weights"]
        vst = suggested["vst_overrides"]
        notes = [
            (
                f"Vocal Box ({bw['Vocals']}x, Gate {suggested['vocal_gate_db']} dB): "
                f"De-Esser {vst['v15_deesser_max_reduction_db']} dB + Rider ±{vst['v15_vocal_rider_range_db']} dB "
                "keeps lead vocals articulate over dense Suno artifacts."
            ),
            (
                f"Rhythm & Sub Box ({bw['Rhythm']}x, CHOWTape {vst['rhythm_tape_drive']}): "
                f"Sub mono crossover at {vst['v15_sub_xover_hz']} Hz (+{vst['v15_sub_weight_db']} dB) "
                "locks kick/bass punch cleanly in the center."
            ),
            (
                f"Music Box ({bw['Music']}x, TDR Nova {vst['nova_music_pocket_db']} dB @ 2.5 kHz): "
                f"Carves vocal clarity pocket while ceiling stays locked at {suggested['master_ceiling_db']} dBTP."
            ),
        ]
    elif len(notes) < 3:
        notes.append(
            f"Master Headroom: True-Peak ceiling set to {suggested['master_ceiling_db']} dBTP "
            f"for {mix_style.upper()} mix profile."
        )

    if mix_style == "acoustic":
        suno_tags = (
            "dynamic acoustic rock, 12-string dreadnought guitar, dry studio birch drum kit, "
            "intimate raspy lead vocals, warm analog tape glue, wide natural headroom"
        )
    else:
        suno_tags = (
            "heavy industrial alt-metal, drop-tuned guitars, tight punchy birch drums, "
            "analog tape saturation, commanding baritone to raspy vocals, modern 24-bit studio master"
        )

    summary = (
        f"Local DSP acoustic profile ready for '{song_name}' ({mix_style.upper()} style, "
        f"{len(buses)} bus telemetry stream(s))."
    )
    if reason:
        summary = f"{summary} ({reason})"

    return {
        "summary": summary,
        "mix_style": mix_style,
        "mix_notes": notes[:5],
        "suno_tags": suno_tags[:240],
        "suggested_mix_settings": suggested,
    }


def _store_session(session_id: str, session_data: Dict[str, Any]) -> None:
    """Persist coach session state in bounded thread-safe in-memory storage."""
    with _SESSION_LOCK:
        _COACH_SESSIONS[session_id] = session_data
        if len(_COACH_SESSIONS) > MAX_STORED_SESSIONS:
            oldest_id = min(_COACH_SESSIONS.items(), key=lambda kv: kv[1].get("updated_at", 0.0))[0]
            if oldest_id != session_id:
                _COACH_SESSIONS.pop(oldest_id, None)


def _get_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a stored coach session by ID."""
    with _SESSION_LOCK:
        session = _COACH_SESSIONS.get(session_id)
        return dict(session) if session is not None else None


def reset_coach_session(session_id: str = "") -> Dict[str, Any]:
    """Clear a specific coach session or all stored sessions."""
    with _SESSION_LOCK:
        if session_id:
            removed = _COACH_SESSIONS.pop(session_id, None) is not None
        else:
            removed = bool(_COACH_SESSIONS)
            _COACH_SESSIONS.clear()
    return {"status": "ok", "cleared": removed, "session_id": session_id}


def query_gemini_json_interactions(
    prompt_text: str,
    api_key: str,
    schema: Optional[Dict[str, Any]] = None,
    audio_b64: str = "",
    audio_mime_type: str = "audio/wav",
    system_instruction: str = "",
    previous_interaction_id: Optional[str] = None,
    thinking_level: str = "low",
    request_timeout_sec: float = 25.0,
    models: Sequence[str] = GEMINI_FREE_TIER_MODELS,
    client_factory: Callable[[str], Any] = build_gemini_client,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Execute a structured JSON call on the ``google-genai`` Interactions API with model fallback.

    Parameters:
        prompt_text: Text prompt for the current turn.
        api_key: Gemini API key.
        schema: Optional JSON schema dict enforced via ``response_format``.
        audio_b64: Optional base64-encoded inline audio clip (<20 MB).
        audio_mime_type: Audio MIME type (default ``audio/wav``).
        system_instruction: Interaction-scoped system instruction (re-sent every turn).
        previous_interaction_id: Optional prior interaction ID for stateful multi-turn context.
        thinking_level: Reasoning level (``low`` for Gemini 4, ``minimal`` for 3.x Flash-Lite).
        request_timeout_sec: Wall-clock timeout budget in seconds per model attempt (default 25s).
        models: Ordered candidate models (defaults to Free-Tier Gemini 4 chain).
        client_factory: Factory returning a ``genai.Client`` (injectable for testing).
        log_callback: Status logger callback.

    Returns:
        Dict containing ``data`` (parsed JSON dict), ``raw_text``, ``model``, and ``interaction_id``.

    Raises:
        RuntimeError: When all candidate models fail.
    """
    client = client_factory(api_key)
    input_payload: Any
    if audio_b64:
        input_payload = [
            {"type": "text", "text": prompt_text},
            {"type": "audio", "data": audio_b64, "mime_type": audio_mime_type},
        ]
    else:
        input_payload = prompt_text

    response_format: Dict[str, Any] = {
        "type": "text",
        "mime_type": "application/json",
    }
    # Intentionally omit deeply nested minItems/maxItems JSON grammars from response_format
    # because server-side grammar compilation adds 30-45s latency; Python validates & clamps below.

    model_list = list(models)
    last_err = "No Gemini candidate models attempted."
    for idx, model_name in enumerate(model_list):
        t0 = time.perf_counter()
        try:
            kwargs: Dict[str, Any] = {
                "model": model_name,
                "input": input_payload,
                "response_format": response_format,
                "timeout": float(request_timeout_sec),
            }
            if system_instruction:
                kwargs["system_instruction"] = system_instruction
            if previous_interaction_id:
                kwargs["previous_interaction_id"] = previous_interaction_id
            if thinking_level:
                # Gemini 4 Hydrogen defaults to "high" (slow); "low" cuts latency dramatically.
                # Flash-Lite 3.x models support "minimal" (not supported on Gemini 4).
                eff_level = (
                    thinking_level
                    if model_name.startswith("gemini-4-")
                    else ("minimal" if thinking_level == "low" else thinking_level)
                )
                kwargs["generation_config"] = {"thinking_level": eff_level}

            log_callback(
                f"[RUN] Gemini Interactions API ({model_name}"
                f"{', +audio' if audio_b64 else ''}"
                f"{', stateful turn' if previous_interaction_id else ''}, "
                f"timeout={int(request_timeout_sec)}s)..."
            )
            interaction = client.interactions.create(**kwargs)
            elapsed_sec = time.perf_counter() - t0
            raw_text = _extract_interaction_text(interaction)
            if not raw_text:
                raise RuntimeError(f"{model_name} returned empty output_text")

            parsed = _parse_json_object(raw_text)
            log_callback(f"[INFO] Gemini response received from {model_name} in {elapsed_sec:.2f}s.")
            return {
                "data": parsed,
                "raw_text": raw_text,
                "model": model_name,
                "interaction_id": str(getattr(interaction, "id", "") or ""),
            }
        except Exception as exc:
            elapsed_sec = time.perf_counter() - t0
            last_err = f"{model_name}: {exc}"
            logger.warning("Gemini interaction attempt failed for %s after %.2fs: %s", model_name, elapsed_sec, exc)
            err_upper = str(exc).upper()
            is_auth_err = "401" in err_upper or "API_KEY_INVALID" in err_upper or "UNAUTHENTICATED" in err_upper
            is_stale_id = bool(
                previous_interaction_id and ("PREVIOUS_INTERACTION" in err_upper or "NOT_FOUND" in err_upper)
            )
            next_model = "" if (is_auth_err or is_stale_id or idx + 1 >= len(model_list)) else model_list[idx + 1]
            log_callback(_format_gemini_failover_notice(model_name, exc, elapsed_sec, next_model=next_model))
            if is_auth_err or is_stale_id:
                break
            continue

    raise RuntimeError(last_err)


def verify_gemini_interactions_connection(
    api_key: str,
    models: Sequence[str] = GEMINI_FAST_FREE_TIER_MODELS,
    client_factory: Callable[[str], Any] = build_gemini_client,
) -> Dict[str, Any]:
    """Perform a lightweight live handshake against the Gemini Interactions API.

    Defaults to ``GEMINI_FAST_FREE_TIER_MODELS`` (``gemini-3.5-flash-lite`` first)
    so startup API checks complete in <1s without consuming the 20 RPD Free-Tier
    quota on ``gemini-4-hydrogen``.
    """
    clean_key = (api_key or "").strip()
    if not clean_key or "YourActualKey" in clean_key or "PASTE_" in clean_key.upper():
        return {
            "ok": False,
            "model": "",
            "detail": "Missing or placeholder Gemini key in ~/.mvsep_hms_config.json",
        }

    try:
        client = client_factory(clean_key)
    except Exception as exc:
        return {"ok": False, "model": "", "detail": f"SDK init error: {exc}"}

    last_err = "No model responded"
    for model_name in models:
        try:
            interaction = client.interactions.create(
                model=model_name,
                input="Reply with only the word OK.",
                generation_config={
                    "thinking_level": "low" if model_name.startswith("gemini-4-") else "minimal"
                },
                timeout=12.0,
                store=False,
            )
            reply = (_extract_interaction_text(interaction) or "OK")[:30]
            return {
                "ok": True,
                "model": model_name,
                "detail": f"Connected ({model_name}: {reply})",
            }
        except Exception as exc:
            last_err = f"{model_name}: {exc}"
            err_upper = str(exc).upper()
            if "401" in err_upper or "API_KEY_INVALID" in err_upper or "UNAUTHENTICATED" in err_upper:
                break

    return {"ok": False, "model": "", "detail": last_err}


def create_mix_advisor_report(
    song_dir: str = "",
    mix_payload: Optional[Dict[str, Any]] = None,
    api_key: str = "",
    include_audio: bool = True,
    save_report: bool = True,
    offline_only: bool = False,
    preferred_model: str = "fast",
    config_path: Path | str = CONFIG_FILE_PATH,
    client_factory: Callable[[str], Any] = build_gemini_client,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Generate a live Gemini 4 multimodal Mix Critique, Suno v6 tags, and stateful Coach session.

    Parameters:
        song_dir: Active song stem folder or Master Mix WAV path (optional).
        mix_payload: Current Web-DAW 11-control mixer state dictionary.
        api_key: Optional explicit Gemini API key override.
        include_audio: Whether to attach a 12s 16 kHz mono WAV excerpt when available.
        save_report: Atomically save ``<Song_Name>_GEMINI_ADVISOR_REPORT.json`` into ``song_dir``.
        config_path: Credential JSON file path.
        client_factory: Injectable ``genai.Client`` builder for testing.
        log_callback: Structured UI/console log callback.

    Returns:
        Dictionary containing status, source/model, session_id, interaction_id, summary,
        mix_style, mix_notes, suno_tags, suggested_mix_settings, telemetry_summary, and report_path.
    """
    payload = mix_payload if isinstance(mix_payload, dict) else {}
    target = (song_dir or payload.get("song_dir") or "").strip()
    telemetry = _collect_song_telemetry_and_audio(
        target,
        include_audio=include_audio,
        log_callback=log_callback,
    )
    song_name = telemetry.get("song_name") or (Path(target).name if target else "Active_HMS_Session")
    audio_b64 = str(telemetry.get("inline_audio_b64") or "") if include_audio else ""
    audio_attached = bool(audio_b64)

    resolved_key = "" if offline_only else resolve_gemini_api_key(api_key, config_path=config_path)
    session_id = f"hms-coach-{uuid.uuid4().hex[:10]}"
    interaction_id = ""
    source = "local-dsp-fallback"
    cloud_error = ""

    if resolved_key:
        prompt_context = {
            "song_name": song_name,
            "analysis_mode": telemetry.get("mode", "settings_only"),
            "audio_excerpt_attached": audio_attached,
            "acoustic_telemetry_buses": telemetry.get("buses", {}),
            "current_mixer_payload": {
                "mix_style": payload.get("mix_style", "auto"),
                "vocal_gate_db": payload.get("vocal_gate_db", -33.0),
                "master_ceiling_db": payload.get("master_ceiling_db", -0.3),
                "bus_weights": payload.get("bus_weights", {}),
                "vst_overrides": payload.get("vst_overrides", {}),
            },
        }
        prompt_text = (
            "Analyze this HMS Unified Studio Suite session"
            + (" and listen closely to the attached 16 kHz WAV audio excerpt" if audio_attached else "")
            + ".\n"
            f"Session Context JSON:\n{json.dumps(prompt_context, indent=2, default=str)}\n\n"
            "Produce strictly valid JSON with keys:\n"
            '  "summary" (1-sentence diagnosis),\n'
            '  "mix_style" ("heavy" or "acoustic"),\n'
            '  "mix_notes" (array of 3-5 concise bullets tied to HMS controls: Vocal Gate, De-Esser, Vocal Rider, MJUCjr, CHOWTape, Sub-Bass Mono/Weight, TDR Nova pocket, Master Ceiling),\n'
            '  "suno_tags" (comma-separated Suno v6 Custom Mode style tags <240 chars),\n'
            '  "suggested_mix_settings" (object with mix_style, vocal_gate_db, master_ceiling_db, bus_weights:{Vocals,Rhythm,Music}, vst_overrides:{nova_music_pocket_db,mjuc_compress,mjuc_makeup,rhythm_tape_drive,v15_deesser_max_reduction_db,v15_vocal_rider_range_db,v15_sub_xover_hz,v15_sub_weight_db,v19_master_eq_enable,v19_master_eq_preset,v19_eq_low_db,v19_eq_mud_db,v19_eq_presence_db,v19_eq_bite_db,v19_eq_air_db,v19_eq_tilt_db}).'
        )
        try:
            ai_res = query_gemini_json_interactions(
                prompt_text=prompt_text,
                api_key=resolved_key,
                schema=ADVISOR_RESPONSE_SCHEMA,
                audio_b64=audio_b64,
                system_instruction=MIX_COACH_SYSTEM_INSTRUCTION,
                models=resolve_model_chain(preferred_model),
                client_factory=client_factory,
                log_callback=log_callback,
            )
            ai_data = ai_res["data"]
            source = ai_res["model"]
            interaction_id = ai_res["interaction_id"]

            suggested = sanitize_suggested_mix_settings(
                ai_data.get("suggested_mix_settings"),
                base_mix_payload=payload,
            )
            mix_notes = [str(n).strip() for n in (ai_data.get("mix_notes") or []) if str(n).strip()]
            if not mix_notes:
                mix_notes = ["Gemini analysis completed; review suggested mix levers before rendering."]

            report_core = {
                "summary": str(ai_data.get("summary") or f"Gemini 4 analysis complete for '{song_name}'.").strip(),
                "mix_style": suggested["mix_style"],
                "mix_notes": mix_notes[:5],
                "suno_tags": str(ai_data.get("suno_tags") or "").strip()[:240],
                "suggested_mix_settings": suggested,
            }
            log_callback(
                f"[SUCCESS] Gemini 4 Advisor ({source}) ready for '{song_name}' "
                f"(audio={'yes' if audio_attached else 'telemetry-only'}, session={session_id})."
            )
        except Exception as exc:
            cloud_error = str(exc)
            log_callback(f"[INFO] Gemini cloud unavailable ({cloud_error}); using Local DSP Advisor fallback.")
            report_core = _build_local_fallback_advisor(song_name, telemetry, payload, reason="cloud fallback")
    else:
        log_callback("[INFO] No Gemini API key saved; using verified Local HMS Acoustic Advisor.")
        report_core = _build_local_fallback_advisor(song_name, telemetry, payload, reason="no API key configured")

    report_path = ""
    if save_report and target:
        report_dir = Path(target) if os.path.isdir(target) else Path(target).parent
        if report_dir.is_dir():
            safe_song = re.sub(r'[<>:"/\\|?*]+', "_", song_name).strip() or "HMS_Song"
            out_file = report_dir / f"{safe_song}_GEMINI_ADVISOR_REPORT.json"
            try:
                _atomic_write_json(
                    out_file,
                    {
                        "song_name": song_name,
                        "source": source,
                        "interaction_id": interaction_id,
                        "audio_analyzed": audio_attached,
                        "telemetry_buses": telemetry.get("buses", {}),
                        **report_core,
                    },
                )
                report_path = str(out_file)
                log_callback(f"[SUCCESS] Saved Gemini Advisor report -> {report_path}")
            except Exception as exc:
                log_callback(f"[ERROR] Could not save advisor report JSON: {exc}")

    _store_session(
        session_id,
        {
            "session_id": session_id,
            "interaction_id": interaction_id,
            "model": source,
            "song_name": song_name,
            "song_dir": target,
            "telemetry_buses": telemetry.get("buses", {}),
            "last_suggested_settings": report_core["suggested_mix_settings"],
            "updated_at": time.time(),
        },
    )

    return {
        "status": "ok",
        "source": source,
        "used_cloud": source != "local-dsp-fallback",
        "cloud_error": cloud_error,
        "session_id": session_id,
        "interaction_id": interaction_id,
        "song_name": song_name,
        "audio_analyzed": audio_attached,
        "telemetry_buses": telemetry.get("buses", {}),
        "report_path": report_path,
        **report_core,
    }


def _build_local_coach_reply(
    user_message: str,
    current_settings: Dict[str, Any],
) -> Dict[str, Any]:
    """Provide helpful deterministic offline coaching when no Gemini key or network is available."""
    low = (user_message or "").lower()
    updated = sanitize_suggested_mix_settings(current_settings, base_mix_payload=current_settings)
    changed = False
    actions: List[str] = []

    if any(k in low for k in ("harsh", "sibilan", "bright", "pierc", "ess")):
        updated["vst_overrides"]["v15_deesser_max_reduction_db"] = _clamp(
            updated["vst_overrides"]["v15_deesser_max_reduction_db"] + 2.0, 0.0, 10.0, 1
        )
        updated["vst_overrides"]["nova_music_pocket_db"] = _clamp(
            updated["vst_overrides"]["nova_music_pocket_db"] - 0.6, -4.5, -1.0, 1
        )
        changed = True
        actions.append(
            f"Raised Vocal De-Esser to {updated['vst_overrides']['v15_deesser_max_reduction_db']} dB "
            f"and deepened TDR Nova pocket to {updated['vst_overrides']['nova_music_pocket_db']} dB."
        )
        reply = (
            "Offline DSP Coach: Tame upper-mid vocal harshness by increasing the Track 2 De-Esser "
            "and deepening the TDR Nova 2.5 kHz Music pocket so guitars don't fight vocal presence."
        )
    elif any(k in low for k in ("mud", "boomy", "low end", "sub", "bass", "tight")):
        updated["vst_overrides"]["v15_sub_xover_hz"] = _clamp(
            updated["vst_overrides"]["v15_sub_xover_hz"] - 15.0, 80.0, 200.0, 1
        )
        updated["vst_overrides"]["v15_sub_weight_db"] = _clamp(
            updated["vst_overrides"]["v15_sub_weight_db"] - 0.5, -2.0, 2.5, 2
        )
        updated["vst_overrides"]["rhythm_tape_drive"] = _clamp(
            updated["vst_overrides"]["rhythm_tape_drive"] + 0.05, 0.15, 0.55, 2
        )
        updated["vst_overrides"]["chow_rhythm_drive"] = updated["vst_overrides"]["rhythm_tape_drive"]
        changed = True
        actions.append(
            f"Tightened Sub-Bass crossover to {updated['vst_overrides']['v15_sub_xover_hz']} Hz "
            f"and trimmed sub weight to {updated['vst_overrides']['v15_sub_weight_db']} dB."
        )
        reply = (
            "Offline DSP Coach: Lower the Sub-Bass Mono crossover slightly and trim sub weight so "
            "low-mid mud clears up while CHOWTape keeps kick/bass punch glued."
        )
    elif any(k in low for k in ("vocal", "buried", "forward", "louder", "chorus", "cut through")):
        updated["bus_weights"]["Vocals"] = _clamp(updated["bus_weights"]["Vocals"] + 0.08, 0.75, 1.35, 2)
        updated["bus_weights"]["Music"] = _clamp(updated["bus_weights"]["Music"] - 0.04, 0.65, 1.10, 2)
        updated["vst_overrides"]["v15_vocal_rider_range_db"] = _clamp(
            updated["vst_overrides"]["v15_vocal_rider_range_db"] + 1.0, 0.0, 8.0, 1
        )
        changed = True
        actions.append(
            f"Boosted Vocals to {updated['bus_weights']['Vocals']}x, tucked Music to {updated['bus_weights']['Music']}x, "
            f"and opened Vocal Rider range to ±{updated['vst_overrides']['v15_vocal_rider_range_db']} dB."
        )
        reply = (
            "Offline DSP Coach: Lift the Vocal bus gently, tuck the Music bus, and give the Dynamic "
            "Vocal Rider a little more range so quiet verses and big choruses stay balanced."
        )
    else:
        reply = (
            "Offline DSP Coach: Add a Free-Tier Gemini API key in the top API Vault to unlock live "
            "Gemini 4 multi-turn coaching. You can also ask offline about vocal harshness, low-end "
            "mud, or buried vocals for immediate slider tweaks."
        )

    return {
        "reply": reply,
        "action_items": actions,
        "suno_tags": "",
        "has_lever_changes": changed,
        "suggested_mix_settings": updated if changed else None,
    }


def send_mix_coach_followup(
    message: str,
    session_id: str = "",
    mix_payload: Optional[Dict[str, Any]] = None,
    api_key: str = "",
    offline_only: bool = False,
    preferred_model: str = "fast",
    config_path: Path | str = CONFIG_FILE_PATH,
    client_factory: Callable[[str], Any] = build_gemini_client,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Send a stateful multi-turn follow-up question to the Gemini 4 Mix Coach.

    Chains onto the prior turn's ``previous_interaction_id`` when available and
    re-specifies ``system_instruction`` per Interactions API requirements.
    """
    user_msg = (message or "").strip()
    if not user_msg:
        return {"status": "error", "message": "Please enter a mix question for Gemini Coach."}

    payload = mix_payload if isinstance(mix_payload, dict) else {}
    session = _get_session(session_id) if session_id else None
    active_session_id = session_id or f"hms-coach-{uuid.uuid4().hex[:10]}"
    prev_interaction_id = str((session or {}).get("interaction_id") or "").strip() or None
    prev_model = str((session or {}).get("model") or "").strip()
    base_settings = sanitize_suggested_mix_settings(
        (session or {}).get("last_suggested_settings") or payload,
        base_mix_payload=payload,
    )

    resolved_key = "" if offline_only else resolve_gemini_api_key(api_key, config_path=config_path)
    source = "local-dsp-fallback"
    new_interaction_id = prev_interaction_id or ""
    cloud_error = ""

    if resolved_key:
        model_order: List[str] = list(resolve_model_chain(preferred_model))
        if prev_model in model_order:
            model_order.remove(prev_model)
            model_order.insert(0, prev_model)

        turn_prompt = (
            f"User follow-up mix question: {user_msg}\n\n"
            f"Current HMS Mixer State JSON: {json.dumps(base_settings, default=str)}\n"
            "Return strictly valid JSON with keys: "
            '"reply" (concise mastering engineer answer), "action_items" (array of 0-4 short steps), '
            '"suno_tags" (updated tags <240 chars or empty string), "has_lever_changes" (bool), and '
            '"suggested_mix_settings" (object with bus_weights/vst_overrides/vocal_gate_db when has_lever_changes=true).'
        )
        try:
            ai_res = query_gemini_json_interactions(
                prompt_text=turn_prompt,
                api_key=resolved_key,
                schema=COACH_REPLY_SCHEMA,
                system_instruction=MIX_COACH_SYSTEM_INSTRUCTION,
                previous_interaction_id=prev_interaction_id,
                models=model_order,
                client_factory=client_factory,
                log_callback=log_callback,
            )
            ai_data = ai_res["data"]
            source = ai_res["model"]
            new_interaction_id = ai_res["interaction_id"] or new_interaction_id

            has_changes = bool(ai_data.get("has_lever_changes"))
            raw_sug = ai_data.get("suggested_mix_settings")
            clamped_sug = (
                sanitize_suggested_mix_settings(raw_sug, base_mix_payload=base_settings)
                if (has_changes and isinstance(raw_sug, dict))
                else None
            )
            reply_core = {
                "reply": str(ai_data.get("reply") or "").strip() or "Updated mix guidance ready.",
                "action_items": [str(x).strip() for x in (ai_data.get("action_items") or []) if str(x).strip()][:4],
                "suno_tags": str(ai_data.get("suno_tags") or "").strip()[:240],
                "has_lever_changes": bool(clamped_sug is not None),
                "suggested_mix_settings": clamped_sug,
            }
            log_callback(
                f"[SUCCESS] Gemini Coach reply ({source}, stateful={bool(prev_interaction_id)}) ready."
            )
        except Exception as exc:
            cloud_error = str(exc)
            log_callback(f"[INFO] Gemini Coach cloud turn unavailable ({cloud_error}); using offline fallback.")
            reply_core = _build_local_coach_reply(user_msg, base_settings)
    else:
        reply_core = _build_local_coach_reply(user_msg, base_settings)

    _store_session(
        active_session_id,
        {
            "session_id": active_session_id,
            "interaction_id": new_interaction_id,
            "model": source,
            "song_name": (session or {}).get("song_name", "Active_HMS_Session"),
            "song_dir": (session or {}).get("song_dir", payload.get("song_dir", "")),
            "telemetry_buses": (session or {}).get("telemetry_buses", {}),
            "last_suggested_settings": reply_core["suggested_mix_settings"] or base_settings,
            "updated_at": time.time(),
        },
    )

    return {
        "status": "ok",
        "source": source,
        "used_cloud": source != "local-dsp-fallback",
        "stateful": bool(prev_interaction_id and source != "local-dsp-fallback"),
        "cloud_error": cloud_error,
        "session_id": active_session_id,
        "interaction_id": new_interaction_id,
        **reply_core,
    }


def _write_test_wav(path: Path, duration_sec: float = 1.5, sr: int = 16000) -> None:
    """Create a synthetic stereo WAV fixture for isolated self-testing."""
    n_frames = int(duration_sec * sr)
    t = np.linspace(0.0, duration_sec, n_frames, endpoint=False)
    left = (0.25 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
    right = (0.20 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    interleaved = np.column_stack([left, right]).ravel()
    pcm16 = (np.clip(interleaved, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def run_selftest() -> bool:
    """Run isolated self-tests for Gemini 4 Interactions client, clamping, multi-turn chaining, and atomic I/O."""
    print("[RUN] hms_gemini_studio self-test")
    try:
        recorded_calls: List[Dict[str, Any]] = []

        class _FakeInteraction:
            def __init__(self, interaction_id: str, output_text: str) -> None:
                self.id = interaction_id
                self.output_text = output_text

        class _FakeInteractionsAPI:
            def create(self, **kwargs: Any) -> _FakeInteraction:
                recorded_calls.append(dict(kwargs))
                if kwargs.get("previous_interaction_id"):
                    return _FakeInteraction(
                        "int_turn_2",
                        json.dumps(
                            {
                                "reply": "Tamed 2.5 kHz pocket and increased De-Esser to smooth sibilance.",
                                "action_items": ["Raise De-Esser to 6.5 dB", "Carve Nova pocket to -3.2 dB"],
                                "suno_tags": "industrial rock, smooth vocal presence, tight analog punch",
                                "has_lever_changes": True,
                                "suggested_mix_settings": {
                                    "mix_style": "heavy",
                                    "vocal_gate_db": -99.0,  # intentionally out of bounds to test clamp
                                    "bus_weights": {"Vocals": 9.9, "Rhythm": 0.95, "Music": 0.80},
                                    "vst_overrides": {
                                        "nova_music_pocket_db": -3.2,
                                        "mjuc_compress": 16.0,
                                        "mjuc_makeup": 2.0,
                                        "rhythm_tape_drive": 0.38,
                                        "v15_deesser_max_reduction_db": 6.5,
                                        "v19_master_eq_enable": True,
                                        "v19_master_eq_preset": "industrial_metal",
                                        "v19_eq_low_db": 12.0,  # clamped to +4.5
                                        "v19_eq_mud_db": -2.0,
                                        "v19_eq_tilt_db": -9.0,  # clamped to -2.5
                                    },
                                },
                            }
                        ),
                    )
                if kwargs.get("store") is False:
                    return _FakeInteraction("int_ping", "OK")
                return _FakeInteraction(
                    "int_turn_1",
                    json.dumps(
                        {
                            "summary": "Balanced modern rock mix with slightly hot vocal tails.",
                            "mix_style": "heavy",
                            "mix_notes": [
                                "Vocals sit cleanly forward; keep gate around -32 dB.",
                                "Rhythm CHOWTape drive at 0.36 preserves snare snap.",
                                "Music pocket at -2.8 dB opens chorus intelligibility.",
                            ],
                            "suno_tags": "alt-metal, punchy birch drums, analog tape warmth, raspy baritone vocals",
                            "suggested_mix_settings": {
                                "mix_style": "heavy",
                                "vocal_gate_db": -32.0,
                                "master_ceiling_db": -0.3,
                                "bus_weights": {"Vocals": 1.12, "Rhythm": 0.96, "Music": 0.84},
                                "vst_overrides": {
                                    "nova_music_pocket_db": -2.8,
                                    "mjuc_compress": 18.0,
                                    "mjuc_makeup": 2.1,
                                    "rhythm_tape_drive": 0.36,
                                    "v15_deesser_max_reduction_db": 4.5,
                                    "v15_vocal_rider_range_db": 4.0,
                                    "v15_sub_xover_hz": 140.0,
                                    "v15_sub_weight_db": 1.0,
                                },
                            },
                        }
                    ),
                )

        class _FakeClient:
            def __init__(self, _key: str) -> None:
                self.interactions = _FakeInteractionsAPI()

        with tempfile.TemporaryDirectory(prefix="hms_gemini_studio_test_") as tmp:
            tmp_dir = Path(tmp)
            song_dir = tmp_dir / "Signal_Test_Stems"
            song_dir.mkdir()
            _write_test_wav(song_dir / "song_vocals.wav")
            _write_test_wav(song_dir / "song_drums.wav")
            cfg_path = tmp_dir / "empty_cfg.json"

            # 1. Verify handshake helper defaults to Fast chain + fail-fast client config
            ping = verify_gemini_interactions_connection("AIzaTestMockKey123456", client_factory=_FakeClient)
            assert ping["ok"] is True and ping["model"] == "gemini-3.5-flash-lite", ping

            real_client = build_gemini_client("AIzaTestMockKey123456")
            sdk_cfg = real_client.interactions.sdk_configuration
            assert sdk_cfg.timeout_ms == 25_000, sdk_cfg.timeout_ms
            assert getattr(sdk_cfg.retry_config, "max_retries", None) == 0, sdk_cfg.retry_config

            # 1b. Verify immediate 429 failover from gemini-4-hydrogen -> gemini-3.5-flash-lite
            failover_logs: List[str] = []

            class _RateLimitedInteractionsAPI:
                def create(self, **kwargs: Any) -> _FakeInteraction:
                    if kwargs.get("model") == "gemini-4-hydrogen":
                        raise RuntimeError("HTTP 429 too_many_requests: limit 20 requests per day")
                    return _FakeInteraction("int_failover", json.dumps({"ok": True}))

            class _RateLimitedClient:
                def __init__(self, _key: str) -> None:
                    self.interactions = _RateLimitedInteractionsAPI()

            fo_res = query_gemini_json_interactions(
                prompt_text="Check mix",
                api_key="AIzaTestMockKey123456",
                models=GEMINI_FREE_TIER_MODELS,
                client_factory=_RateLimitedClient,
                log_callback=failover_logs.append,
            )
            assert fo_res["model"] == "gemini-3.5-flash-lite", fo_res
            assert any("HTTP 429" in line and "gemini-3.5-flash-lite" in line for line in failover_logs), failover_logs

            # 2. Verify multimodal Turn 1 advisor + atomic report write
            advisor = create_mix_advisor_report(
                song_dir=str(song_dir),
                mix_payload={"mix_style": "heavy", "vocal_gate_db": -33.0},
                api_key="AIzaTestMockKey123456",
                include_audio=True,
                save_report=True,
                preferred_model="deep",
                config_path=cfg_path,
                client_factory=_FakeClient,
                log_callback=lambda _: None,
            )
            assert advisor["status"] == "ok" and advisor["used_cloud"] is True
            assert advisor["source"] == "gemini-4-hydrogen"
            assert advisor["audio_analyzed"] is True
            assert advisor["interaction_id"] == "int_turn_1"
            assert advisor["report_path"] and Path(advisor["report_path"]).stat().st_size > 0
            assert not list(song_dir.glob("*.tmp")), "Leftover .tmp file detected after atomic write"

            # Confirm audio block + response_format + system_instruction were sent on turn 1
            turn1_call = recorded_calls[-1]
            assert isinstance(turn1_call["input"], list) and turn1_call["input"][1]["type"] == "audio"
            assert turn1_call["response_format"]["mime_type"] == "application/json"
            assert turn1_call["system_instruction"] == MIX_COACH_SYSTEM_INSTRUCTION

            # 3. Verify stateful Turn 2 follow-up chaining & safe studio clamping
            followup = send_mix_coach_followup(
                message="The chorus vocals feel harsh — tame sibilance.",
                session_id=advisor["session_id"],
                api_key="AIzaTestMockKey123456",
                config_path=cfg_path,
                client_factory=_FakeClient,
                log_callback=lambda _: None,
            )
            assert followup["status"] == "ok" and followup["stateful"] is True
            assert followup["interaction_id"] == "int_turn_2"
            assert followup["has_lever_changes"] is True
            # Out-of-bounds values (-99 dB gate, 9.9 vocals) MUST be clamped safely
            sug = followup["suggested_mix_settings"]
            assert sug["vocal_gate_db"] == -42.0, sug
            assert sug["bus_weights"]["Vocals"] == 1.35, sug
            assert sug["vst_overrides"]["v19_master_eq_enable"] is True, sug
            assert sug["vst_overrides"]["v19_master_eq_preset"] == "industrial_metal", sug
            assert sug["vst_overrides"]["v19_eq_low_db"] == 4.5, sug
            assert sug["vst_overrides"]["v19_eq_tilt_db"] == -2.5, sug
            turn2_call = recorded_calls[-1]
            assert turn2_call["previous_interaction_id"] == "int_turn_1"
            assert turn2_call["system_instruction"] == MIX_COACH_SYSTEM_INSTRUCTION

            # 4. Verify offline / missing-key + missing-path edge cases
            old_env = os.environ.pop("GEMINI_API_KEY", None)
            try:
                offline = create_mix_advisor_report(
                    song_dir=str(tmp_dir / "nonexistent_song_dir"),
                    mix_payload={"mix_style": "acoustic"},
                    api_key="",
                    include_audio=True,
                    save_report=True,
                    config_path=cfg_path,
                    log_callback=lambda _: None,
                )
                assert offline["status"] == "ok" and offline["used_cloud"] is False
                assert offline["source"] == "local-dsp-fallback"
                assert offline["mix_style"] == "acoustic"
                assert len(offline["mix_notes"]) >= 3

                offline_chat = send_mix_coach_followup(
                    message="Can you fix the boomy low end mud?",
                    session_id=offline["session_id"],
                    api_key="",
                    config_path=cfg_path,
                    log_callback=lambda _: None,
                )
                assert offline_chat["status"] == "ok" and offline_chat["has_lever_changes"] is True

                empty_err = send_mix_coach_followup(message="   ", session_id=offline["session_id"])
                assert empty_err["status"] == "error"

                reset_res = reset_coach_session(offline["session_id"])
                assert reset_res["status"] == "ok" and reset_res["cleared"] is True
            finally:
                if old_env is not None:
                    os.environ["GEMINI_API_KEY"] = old_env

        print("[PASS] hms_gemini_studio self-test passed.")
        return True
    except Exception as exc:
        logger.exception("hms_gemini_studio self-test failed")
        print(f"[FAIL] hms_gemini_studio self-test failed: {exc}")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Gemini 4 Studio Mix Coach & Advisor")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    args = parser.parse_args()
    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    parser.print_help()
