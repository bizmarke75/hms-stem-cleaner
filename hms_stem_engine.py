# Save as: C:\github\projects\hms-stem-cleaner\hms_mvsep_multipass.py
# Isolated Verification: python.exe C:\github\projects\hms-stem-cleaner\hms_mvsep_multipass.py --self-test

import os
import json
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from pathlib import Path
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

API_CREATE_URL = "https://mvsep.com/api/separation/create"
API_GET_URL = "https://mvsep.com/api/separation/get"
REQUEST_TIMEOUT = (15, 120)
UPLOAD_SOCKET_TIMEOUT = 600.0
POLL_INTERVAL_SECONDS = 10
MAX_POLL_SECONDS = 6 * 60 * 60
INTER_PASS_COOLDOWN_SECONDS = 3

# MVSep Registered Free Tier guardrails
PREMIUM_BLOCKED_SEP_TYPES = {26, 28, 30}   # Ensemble Vocals/Instrum, Ensemble 5-Stem, Ensemble All-In
PREMIUM_BLOCKED_FORMATS = {4, 5}           # 4 = WAV 32-bit float, 5 = FLAC 24-bit
FREE_ALLOWED_FORMATS = {0, 1, 2}           # 0 = MP3 320, 1 = WAV 16-bit, 2 = FLAC 16-bit
FREE_TIER_MAX_FILE_MB = 100.0

# Known model IDs and options exercised by the current HMS Free-Tier recipes.
HMS_MVSEP_MODEL_REGISTRY = {
    "bs_roformer_124_band": {
        "label": "BS Roformer 124-Band (Vocals / Instrumental)",
        "sep_type": 40,
        "add_opt1": "171",
        "add_opt2": None,
        "free_tier_safe": True,
    },
    "bs_roformer_sw_6_stem": {
        "label": "BS Roformer SW (6-Stems)",
        "sep_type": 63,
        "add_opt1": None,
        "add_opt2": None,
        "free_tier_safe": True,
    },
    "demucs4_ht_ft": {
        "label": "Demucs4 HT ft",
        "sep_type": 20,
        "add_opt1": "0",
        "add_opt2": None,
        "free_tier_safe": True,
    },
    "drumsep": {
        "label": "DrumSep Standalone",
        "sep_type": 37,
        "add_opt1": None,
        "add_opt2": None,
        "free_tier_safe": True,
    },
}

# Default HMS Multi-Pass Recipe (100% Registered Free Tier compatible)
HMS_FREE_MULTIPASS_RECIPE = {
    "pass1_vocals": {
        **HMS_MVSEP_MODEL_REGISTRY["bs_roformer_124_band"],
        "label": "Pass 1: Vocals (BS Roformer 124-Band Standalone)",
        "model_key": "bs_roformer_124_band",
        "input_source": "full_song",
        "keep_keywords": ["vocal"],
        "exclude_keywords": ["instrum", "no_vocal", "karaoke"],
    },
    "pass2_music": {
        **HMS_MVSEP_MODEL_REGISTRY["bs_roformer_sw_6_stem"],
        "label": "Pass 2: Music (BS Roformer SW 6-Stems)",
        "model_key": "bs_roformer_sw_6_stem",
        "input_source": "full_song",
        "keep_keywords": ["guitar", "piano", "other", "synth", "keys"],
        "exclude_keywords": ["vocal", "drum", "bass"],
    },
    "pass3_rhythm": {
        **HMS_MVSEP_MODEL_REGISTRY["demucs4_ht_ft"],
        "label": "Pass 3: Rhythm (Demucs4 HT ft)",
        "model_key": "demucs4_ht_ft",
        "input_source": "full_song",
        "keep_keywords": ["drum", "bass"],
        "exclude_keywords": ["vocal", "other", "instrum"],
    },
    "pass4_drumsep": {
        **HMS_MVSEP_MODEL_REGISTRY["drumsep"],
        "label": "Pass 4 (Optional): Kit Split (DrumSep Standalone)",
        "model_key": "drumsep",
        "input_source": "isolated_drums",  # Automatically uses Pass 3/Pass 2 Drums WAV
        "keep_keywords": ["kick", "snare", "tom", "hh", "hihat", "hat", "ride", "crash", "cymbal"],
        "exclude_keywords": [],
    },
}


# ==============================================================================
# FUNCTION 1: FREE-TIER REQUEST VALIDATOR
# ==============================================================================
def validate_mvsep_free_tier_request(sep_type, output_format, file_path=None, free_tier_safe=True):
    """
    Validates an MVSep separation request against Registered Free Tier limits.

    Args:
        sep_type (int | str): MVSep separation algorithm ID.
        output_format (int | str): MVSep output encoding ID (0, 1, 2, 4, 5).
        file_path (str | None): Optional local audio file path to check against 100 MB cap.
        free_tier_safe (bool): When True, blocks Premium Ensemble models & 24/32-bit formats.

    Returns:
        dict: {"ok": bool, "reason": str, "warnings": list[str], "sep_type": int, "output_format": int}
    """
    warnings = []
    try:
        sep_id = int(sep_type)
        fmt_id = int(output_format)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "reason": f"Invalid sep_type ({sep_type!r}) or output_format ({output_format!r}).",
            "warnings": warnings,
        }

    if free_tier_safe:
        verified_types = {
            spec["sep_type"]
            for spec in HMS_MVSEP_MODEL_REGISTRY.values()
            if spec.get("free_tier_safe") is True
        }
        if sep_id not in verified_types:
            msg = f"Blocked by Free-Tier Safe Mode: sep_type={sep_id} is not a verified HMS model."
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}
        # 1. Block Premium Ensemble models
        if sep_id in PREMIUM_BLOCKED_SEP_TYPES:
            msg = (
                f"Blocked by Free-Tier Safe Mode: sep_type={sep_id} is a Premium Ensemble model. "
                "Use BS Roformer (40), BS Roformer SW (63), Demucs4 HT (20), or DrumSep (37)."
            )
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}

        # 2. Block 24-bit FLAC (5) and 32-bit WAV (4)
        if fmt_id in PREMIUM_BLOCKED_FORMATS or fmt_id not in FREE_ALLOWED_FORMATS:
            msg = (
                f"Blocked by Free-Tier Safe Mode: output_format={fmt_id} requires Premium credits. "
                "Switch to WAV 16-bit (1), FLAC 16-bit (2), or MP3 320 kbps (0)."
            )
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}

        # 3. Check local file size against MVSep's 100 MB Free-Tier upload cap
        if file_path and os.path.isfile(file_path):
            size_mb = os.path.getsize(file_path) / (1024 * 1024)
            ext = os.path.splitext(file_path)[1].lower()
            if size_mb > FREE_TIER_MAX_FILE_MB:
                if ext == ".wav":
                    warnings.append(
                        f"Source WAV is {size_mb:.1f} MB (over 100 MB cap); lossless FLAC pre-compression will shrink it before upload."
                    )
                else:
                    msg = f"Blocked by Free-Tier Safe Mode: '{os.path.basename(file_path)}' is {size_mb:.1f} MB (max 100 MB on Free Tier)."
                    print(f"[ERROR] {msg}")
                    return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}

    return {
        "ok": True,
        "reason": "Request verified Free-Tier Safe." if free_tier_safe else "Free-Tier Safe Mode disabled (Pro/Credits mode).",
        "warnings": warnings,
        "sep_type": sep_id,
        "output_format": fmt_id,
    }


# ==============================================================================
# FUNCTION 2: STAGE PASS STEMS & ISOLATE DUPLICATES OUTSIDE WORKSPACE
# ==============================================================================
def stage_pass_stems(
    song_workspace_dir,
    unused_root_dir,
    pass_id,
    downloaded_files,
    keep_keywords,
    exclude_keywords=None,
    log_callback=print,
):
    """
    Moves only the target stems for a given pass into song_workspace_dir and moves
    redundant stems into a sibling unused_root_dir so os.walk() inside HMS Stem
    Cleaner never double-sums overlapping vocals or drums across passes.
    """
    exclude_keywords = exclude_keywords or []
    kept = []
    archived = []
    isolated_drums = None

    try:
        os.makedirs(song_workspace_dir, exist_ok=True)
        pass_unused_dir = os.path.join(unused_root_dir, pass_id)
        os.makedirs(pass_unused_dir, exist_ok=True)

        # Expand any downloaded ZIP archives into a temporary list of individual audio files
        expanded_files = []
        for item in downloaded_files:
            if not item or not os.path.isfile(item):
                continue
            if item.lower().endswith(".zip"):
                extract_tmp = os.path.join(pass_unused_dir, "_zip_extract")
                os.makedirs(extract_tmp, exist_ok=True)
                with zipfile.ZipFile(item, "r") as zf:
                    for member in zf.infolist():
                        if member.is_dir():
                            continue
                        safe_name = os.path.basename(member.filename)
                        if not safe_name:
                            continue
                        dst = os.path.join(extract_tmp, safe_name)
                        with zf.open(member) as src_f, open(dst, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
                        expanded_files.append(dst)
                # Keep original zip out of the active workspace
                shutil.move(item, os.path.join(pass_unused_dir, os.path.basename(item)))
            else:
                expanded_files.append(item)

        for src_path in expanded_files:
            fname = os.path.basename(src_path)
            lower_name = fname.lower()

            # Check whether this stem matches the keeper rules for this pass
            matches_keep = (not keep_keywords) or any(k in lower_name for k in keep_keywords)
            matches_exclude = any(ex in lower_name for ex in exclude_keywords)

            if matches_keep and not matches_exclude:
                dest_path = os.path.join(song_workspace_dir, f"{pass_id}_{fname}")
                shutil.move(src_path, dest_path)
                kept.append(dest_path)
                log_callback(f"[SUCCESS] [{pass_id}] Kept stem -> {os.path.basename(dest_path)}")
                if "drum" in lower_name and pass_id != "pass4_drumsep":
                    isolated_drums = dest_path
            else:
                arch_path = os.path.join(pass_unused_dir, fname)
                shutil.move(src_path, arch_path)
                archived.append(arch_path)
                log_callback(f"[INFO] [{pass_id}] Archived duplicate stem -> {pass_id}/{fname}")

        return {"kept": kept, "archived": archived, "isolated_drums": isolated_drums}

    except Exception:
        log_callback(f"[ERROR] Failed staging stems for {pass_id}:")
        log_callback(traceback.format_exc())
        return {"kept": kept, "archived": archived, "isolated_drums": isolated_drums}


# ==============================================================================
# HELPER: LOSSLESS WAV -> FLAC PRE-COMPRESSION (KEEPS UPLOADS UNDER 100 MB CAP)
# ==============================================================================
def _prepare_upload_audio(file_path, log_callback=print):
    size_mb = os.path.getsize(file_path) / (1024 * 1024)
    ext = os.path.splitext(file_path)[1].lower()
    if ext != ".wav" or size_mb <= 15.0:
        mime = "audio/flac" if ext == ".flac" else "audio/wav"
        return file_path, False, mime
    try:
        import soundfile as sf
        log_callback(f"[RUN] Pre-compressing {os.path.basename(file_path)} ({size_mb:.1f} MB WAV -> lossless FLAC)...")
        data, sr = sf.read(file_path, dtype="float32", always_2d=True)
        fd, tmp_flac = tempfile.mkstemp(suffix=".flac", prefix="hms_mp_upload_")
        os.close(fd)
        sf.write(tmp_flac, data, sr, format="FLAC", subtype="PCM_16")
        new_mb = os.path.getsize(tmp_flac) / (1024 * 1024)
        log_callback(f"[SUCCESS] Lossless upload ready: {size_mb:.1f} MB -> {new_mb:.1f} MB")
        return tmp_flac, True, "audio/flac"
    except Exception as ex:
        log_callback(f"[INFO] FLAC pre-compression skipped ({ex}); uploading original WAV.")
        return file_path, False, "audio/wav"


# ==============================================================================
# CLASS: SEQUENTIAL 1-AT-A-TIME MVSEP MULTI-PASS QUEUE RUNNER
# ==============================================================================
class SequentialMVSepQueueRunner:
    """
    Executes multi-pass MVSep cloud jobs strictly sequentially (max 1 concurrent job)
    so Registered Free Tier accounts never trigger concurrent-job rejections.
    """

    def __init__(self):
        self._job_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._state_lock = threading.Lock()
        self._state = {
            "running": False,
            "free_tier_safe": True,
            "current_pass_index": 0,
            "total_passes": 0,
            "current_pass_label": "",
            "song_workspace_dir": "",
            "error": "",
            "logs": [],
        }

    def _log(self, msg):
        print(msg)
        with self._state_lock:
            self._state["logs"].append(msg)
            # Cap in-memory UI log buffer at last 250 lines
            if len(self._state["logs"]) > 250:
                self._state["logs"] = self._state["logs"][-250:]

    def get_status(self):
        with self._state_lock:
            return dict(self._state, logs=list(self._state["logs"]))

    def cancel(self):
        self._cancel_event.set()
        self._log("[INFO] Cancellation requested. Stopping after active HTTP call returns.")
        return {"status": "ok", "message": "Cancellation signal sent."}

    def start_multipass(
        self,
        api_token,
        song_file_path,
        pass_ids=None,
        output_format=1,
        free_tier_safe=True,
        auto_clean=True,
        mix_style="auto",
        mix_settings=None,
    ):
        """
        Validates all requested passes upfront, acquires the single-job concurrency
        lock, and starts the sequential background worker thread.
        """
        selected_passes = pass_ids or ["pass1_vocals", "pass2_music", "pass3_rhythm"]
        if not api_token or not str(api_token).strip():
            return {"status": "error", "message": "Missing MVSep API token."}
        if not song_file_path or not os.path.isfile(song_file_path):
            return {"status": "error", "message": f"Audio file not found: {song_file_path}"}

        # Validate every requested pass BEFORE acquiring lock or uploading anything
        resolved_plan = []
        for pid in selected_passes:
            spec = HMS_FREE_MULTIPASS_RECIPE.get(pid)
            if not spec:
                return {"status": "error", "message": f"Unknown recipe pass ID: {pid}"}
            if free_tier_safe and spec.get("free_tier_safe") is not True:
                return {
                    "status": "error",
                    "message": f"Model '{spec.get('label', pid)}' is not verified for Free-Tier Safe Mode.",
                }
            check = validate_mvsep_free_tier_request(
                sep_type=spec["sep_type"],
                output_format=output_format,
                file_path=song_file_path,
                free_tier_safe=free_tier_safe,
            )
            if not check["ok"]:
                return {"status": "error", "message": check["reason"]}
            resolved_plan.append((pid, spec, check["warnings"]))

        # Enforce strictly 1 concurrent MVSep cloud job at a time
        if not self._job_lock.acquire(blocking=False):
            msg = "MVSep Free-Tier Concurrency Lock: Another job is already running (max 1 concurrent job)."
            self._log(f"[ERROR] {msg}")
            return {"status": "error", "message": msg}

        self._cancel_event.clear()
        with self._state_lock:
            self._state.update({
                "running": True,
                "free_tier_safe": bool(free_tier_safe),
                "current_pass_index": 0,
                "total_passes": len(resolved_plan),
                "current_pass_label": "Initializing sequential queue...",
                "song_workspace_dir": "",
                "error": "",
                "logs": [f"[RUN] Queued {len(resolved_plan)} sequential MVSep pass(es) (Free-Tier Safe={free_tier_safe})."],
            })

        worker = threading.Thread(
            target=self._run_queue_worker,
            args=(
                api_token.strip(),
                song_file_path,
                resolved_plan,
                int(output_format),
                auto_clean,
                mix_style,
                dict(mix_settings or {}),
            ),
            daemon=True,
        )
        worker.start()
        return {"status": "ok", "total_passes": len(resolved_plan), "message": "Sequential multi-pass queue started."}

    def _execute_single_cloud_pass(
        self,
        api_token,
        audio_path,
        sep_type,
        output_format,
        add_opt1,
        add_opt2,
        download_dir,
    ):
        """Uploads, polls every 10s, and downloads all files for a single sequential pass."""
        upload_path, is_temp, mime = _prepare_upload_audio(audio_path, self._log)
        try:
            payload = {
                "api_token": api_token,
                "sep_type": str(sep_type),
                "output_format": str(output_format),
            }
            if add_opt1 is not None and str(add_opt1).strip() != "":
                payload["add_opt1"] = str(add_opt1)
            if add_opt2 is not None and str(add_opt2).strip() != "":
                payload["add_opt2"] = str(add_opt2)

            base = os.path.splitext(os.path.basename(audio_path))[0]
            ext = os.path.splitext(upload_path)[1].lower()
            with open(upload_path, "rb") as f:
                resp = requests.post(
                    API_CREATE_URL,
                    data=payload,
                    files={"audiofile": (f"{base}{ext}", f, mime)},
                    timeout=UPLOAD_SOCKET_TIMEOUT,
                )
            if resp.status_code != 200:
                raise RuntimeError(f"MVSep create HTTP {resp.status_code}: {resp.text[:300]}")
            res_json = resp.json()
            if not res_json.get("success"):
                raise RuntimeError(res_json.get("data", {}).get("message", "MVSep rejected separation creation."))

            job_hash = res_json["data"]["hash"]
            self._log(f"[SUCCESS] Job accepted (hash={job_hash}). Polling GPU queue every {POLL_INTERVAL_SECONDS}s...")

            poll_started = time.monotonic()
            while not self._cancel_event.is_set():
                if time.monotonic() - poll_started > MAX_POLL_SECONDS:
                    raise TimeoutError(f"MVSep job {job_hash} exceeded the {MAX_POLL_SECONDS}-second polling limit.")
                if self._cancel_event.wait(POLL_INTERVAL_SECONDS):
                    return []
                poll = requests.get(API_GET_URL, params={"hash": job_hash}, timeout=REQUEST_TIMEOUT)
                if poll.status_code != 200:
                    self._log(f"[INFO] Poll warning HTTP {poll.status_code}; retrying...")
                    continue
                pj = poll.json()
                status = pj.get("status", "unknown")
                data_block = pj.get("data", {})
                if status == "waiting":
                    self._log(f"[INFO] Queue WAITING (order={data_block.get('current_order', '?')}, ahead={data_block.get('queue_count', '?')})")
                elif status in ("processing", "distributing", "merging"):
                    self._log(f"[INFO] GPU Status: {status.upper()}...")
                elif status == "done":
                    os.makedirs(download_dir, exist_ok=True)
                    saved = []
                    files_list = data_block.get("files") or []
                    if files_list:
                        for entry in files_list:
                            url = entry.get("url") or entry.get("link")
                            if not url:
                                continue
                            raw_name = entry.get("name") or unquote(urlparse(url).path.rsplit("/", 1)[-1])
                            safe_name = os.path.basename(str(raw_name).replace("\\", "/"))
                            out_path = os.path.join(download_dir, safe_name)
                            with requests.get(url, stream=True, timeout=REQUEST_TIMEOUT) as dr:
                                dr.raise_for_status()
                                with open(out_path, "wb") as out_f:
                                    for chunk in dr.iter_content(chunk_size=16384):
                                        if chunk:
                                            out_f.write(chunk)
                            saved.append(out_path)
                    elif data_block.get("link"):
                        z_url = data_block["link"]
                        z_out = os.path.join(download_dir, "stems.zip")
                        with requests.get(z_url, stream=True, timeout=REQUEST_TIMEOUT) as dr:
                            dr.raise_for_status()
                            with open(z_out, "wb") as out_f:
                                for chunk in dr.iter_content(chunk_size=16384):
                                    if chunk:
                                        out_f.write(chunk)
                        saved.append(z_out)
                    return saved
                elif status in ("failed", "not_found"):
                    raise RuntimeError(data_block.get("message", f"MVSep job ended with status={status}"))
            return []
        finally:
            if is_temp and os.path.isfile(upload_path):
                try:
                    os.remove(upload_path)
                except OSError:
                    pass

    def _run_queue_worker(
        self,
        api_token,
        song_file_path,
        resolved_plan,
        output_format,
        auto_clean,
        mix_style,
        mix_settings=None,
    ):
        try:
            parent_dir = os.path.dirname(os.path.abspath(song_file_path))
            raw_base = os.path.splitext(os.path.basename(song_file_path))[0]
            clean_song = "".join("_" if c in '<>:"/\\|?* ' else c for c in raw_base).strip("_") or "MVSep_Song"

            workspace_dir = os.path.join(parent_dir, f"{clean_song}_Stems")
            unused_sibling_dir = os.path.join(parent_dir, f"{clean_song}_Stems_Unused_Passes")
            os.makedirs(workspace_dir, exist_ok=True)
            isolated_drums_path = None

            with self._state_lock:
                self._state["song_workspace_dir"] = workspace_dir

            for idx, (pid, spec, warns) in enumerate(resolved_plan, start=1):
                if self._cancel_event.is_set():
                    self._log("[INFO] Sequential queue stopped by user cancellation.")
                    return

                with self._state_lock:
                    self._state["current_pass_index"] = idx
                    self._state["current_pass_label"] = spec["label"]

                self._log("=" * 65)
                self._log(f"[RUN] Starting {idx}/{len(resolved_plan)}: {spec['label']}")
                for w in warns:
                    self._log(f"[INFO] {w}")

                # Pass 4 (DrumSep) feeds the isolated Drums stem rather than the full mix
                pass_input = song_file_path
                if spec.get("input_source") == "isolated_drums":
                    if isolated_drums_path and os.path.isfile(isolated_drums_path):
                        pass_input = isolated_drums_path
                        self._log(f"[INFO] Feeding isolated Drums stem into DrumSep: {os.path.basename(pass_input)}")
                    else:
                        self._log("[ERROR] Skipping Pass 4 DrumSep: no isolated Drums WAV from earlier passes.")
                        continue

                tmp_dl_dir = os.path.join(unused_sibling_dir, f"_dl_{pid}")
                downloaded = self._execute_single_cloud_pass(
                    api_token=api_token,
                    audio_path=pass_input,
                    sep_type=spec["sep_type"],
                    output_format=output_format,
                    add_opt1=spec.get("add_opt1"),
                    add_opt2=spec.get("add_opt2"),
                    download_dir=tmp_dl_dir,
                )
                if self._cancel_event.is_set():
                    return

                staged = stage_pass_stems(
                    song_workspace_dir=workspace_dir,
                    unused_root_dir=unused_sibling_dir,
                    pass_id=pid,
                    downloaded_files=downloaded,
                    keep_keywords=spec["keep_keywords"],
                    exclude_keywords=spec["exclude_keywords"],
                    log_callback=self._log,
                )
                if staged.get("isolated_drums"):
                    isolated_drums_path = staged["isolated_drums"]

                # If DrumSep succeeded, archive the unsplit Drums stem so HMS doesn't double-sum drums
                if pid == "pass4_drumsep" and staged.get("kept") and isolated_drums_path and os.path.isfile(isolated_drums_path):
                    shutil.move(isolated_drums_path, os.path.join(unused_sibling_dir, os.path.basename(isolated_drums_path)))
                    self._log("[INFO] Archived unsplit Drums WAV (replaced by DrumSep kit stems).")

                if idx < len(resolved_plan) and not self._cancel_event.is_set():
                    self._log(f"[INFO] Free-Tier 1-job cooldown ({INTER_PASS_COOLDOWN_SECONDS}s) before Pass {idx + 1}...")
                    self._cancel_event.wait(INTER_PASS_COOLDOWN_SECONDS)

            self._log(f"[SUCCESS] All sequential MVSep passes finished! Stems ready in: {workspace_dir}")

            # Optional automatic HMS VST3 Clean + 24-Bit Master Mixdown
            if auto_clean and not self._cancel_event.is_set():
                self._log("[RUN] Triggering HMS Stem Cleaner VST3 Auto-Clean + 24-Bit Master...")
                try:
                    import hms_stem_cleaner_app as hms
                    hms.execute_stem_cleanup(
                        source_dir=workspace_dir,
                        dest_root=None,
                        dry_run=False,
                        move_source_files=False,
                        render_master=True,
                        vocal_gate_db=float((mix_settings or {}).get("vocal_gate_db", -33.0)),
                        bus_weights=(mix_settings or {}).get("bus_weights"),
                        vst_overrides=(mix_settings or {}).get("vst_overrides"),
                        stem_overrides=(mix_settings or {}).get("stem_overrides"),
                    )
                    self._log("[SUCCESS] HMS Auto-Clean & 24-Bit Master Mixdown complete!")
                except Exception:
                    self._log("[ERROR] Post-pass HMS Auto-Clean failed:")
                    self._log(traceback.format_exc())

        except Exception as ex:
            with self._state_lock:
                self._state["error"] = str(ex)
            self._log(f"[ERROR] Sequential multi-pass queue halted: {ex}")
            self._log(traceback.format_exc())
        finally:
            with self._state_lock:
                self._state["running"] = False
            self._job_lock.release()


# Shared singleton instance used by both PyWebView and REST API (:8765)
SHARED_MULTIPASS_RUNNER = SequentialMVSepQueueRunner()


MVSEP_API_CREATE_URL = API_CREATE_URL
MVSEP_API_GET_URL = API_GET_URL
FREE_ALLOWED_OUTPUT_FORMATS = {
    0: "MP3 320 kbps",
    1: "WAV 16-bit (Uncompressed)",
    2: "FLAC 16-bit (Lossless)",
}
SUPPORTED_INDIVIDUAL_STEMS = (
    "vocals", "instrumental", "drums", "bass", "guitar", "piano", "other", "drum_kit",
    "lead", "backing",
)
AUDIO_EXTENSIONS = {".wav", ".flac", ".mp3", ".m4a", ".ogg"}


def read_mvsep_api_token(config_path=None):
    """Read the MVSep credential from the user-level config without persisting it in the repo."""
    token = os.environ.get("MVSEP_API_TOKEN", "").strip()
    path = Path(config_path) if config_path else Path.home() / ".mvsep_hms_config.json"
    if path.is_file():
        with path.open("r", encoding="utf-8") as config_file:
            config = json.load(config_file)
        token = str(config.get("mvsep_api_token") or config.get("mvsep_token") or token).strip()
    return token


# ==============================================================================
# FUNCTION 2: INDIVIDUAL STEM -> MINIMUM FREE-TIER MVSEP PLAN BUILDER
# ==============================================================================
def build_free_tier_stem_plan(
    selected_stems,
    quality_mode="fast",
    output_format=1,
):
    """
    Maps a user-selected list of individual stems into the minimum ordered sequence
    of 100% Registered Free-Tier compatible MVSep separation passes.
    """
    print("=" * 75)
    print(
        f"[RUN] Function 2: Building Free-Tier stem plan "
        f"(stems={selected_stems}, mode={quality_mode!r}, format={output_format})"
    )
    print("=" * 75)

    try:
        try:
            fmt_id = int(output_format)
        except (TypeError, ValueError):
            msg = f"Invalid output_format={output_format!r}. Must be 0, 1, or 2."
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "passes": []}

        if fmt_id not in FREE_ALLOWED_OUTPUT_FORMATS:
            msg = (
                f"Blocked by Free-Tier Guardrail: output_format={fmt_id} is Premium-only "
                "(24-bit FLAC=5 and 32-bit WAV=4 require credits). Use 1 (WAV 16-bit) or 2 (FLAC 16-bit)."
            )
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "passes": []}

        mode = str(quality_mode or "fast").strip().lower()
        if mode not in ("fast", "pro"):
            msg = f"Invalid quality_mode={quality_mode!r}. Expected 'fast' or 'pro'."
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "passes": []}

        if not selected_stems:
            msg = "No individual stems selected. Check at least one stem (e.g., vocals, guitar)."
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "passes": []}

        raw_normalized = [str(s).strip().lower() for s in selected_stems if str(s).strip()]
        unknown = [s for s in raw_normalized if s not in SUPPORTED_INDIVIDUAL_STEMS]
        if unknown:
            msg = f"Unsupported stem name(s): {unknown}. Valid stems: {list(SUPPORTED_INDIVIDUAL_STEMS)}"
            print(f"[ERROR] {msg}")
            return {"ok": False, "reason": msg, "passes": []}

        wanted = [s for s in SUPPORTED_INDIVIDUAL_STEMS if s in raw_normalized]
        wanted_set = set(wanted)
        passes = []

        want_drum_kit = "drum_kit" in wanted_set
        want_unsplit_drums = "drums" in wanted_set

        if mode == "fast":
            if "instrumental" in wanted_set:
                only_vox_inst = wanted_set.issubset({"vocals", "instrumental"})
                keep_list = ["instrumental"]
                if only_vox_inst and "vocals" in wanted_set:
                    keep_list.insert(0, "vocals")
                passes.append({
                    "pass_id": "pass_vox_inst",
                    "label": "BS Roformer 124-Band (Vocals / Instrumental)",
                    "sep_type": 40,
                    "add_opt1": "171",
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": keep_list,
                    "temp_feed_drums_only": False,
                })

            already_covered = {s for p in passes for s in p["keep_stems"]}
            six_stem_candidates = ["vocals", "drums", "bass", "guitar", "piano", "other"]
            six_stem_keep = [s for s in six_stem_candidates if s in wanted_set and s not in already_covered]
            need_temp_drums = want_drum_kit and ("drums" not in six_stem_keep)
            if six_stem_keep or need_temp_drums:
                passes.append({
                    "pass_id": "pass_6stem_sw",
                    "label": "BS Roformer SW (6-Stems Free Tier)",
                    "sep_type": 63,
                    "add_opt1": None,
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": list(six_stem_keep),
                    "temp_feed_drums_only": need_temp_drums,
                })
        else:
            vox_keep = [s for s in ("vocals", "instrumental") if s in wanted_set]
            if vox_keep:
                passes.append({
                    "pass_id": "pass1_vocals",
                    "label": "Pass: Vocals/Instrum (BS Roformer 124-Band Standalone)",
                    "sep_type": 40,
                    "add_opt1": "171",
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": vox_keep,
                    "temp_feed_drums_only": False,
                })

            music_keep = [s for s in ("guitar", "piano", "other") if s in wanted_set]
            if music_keep:
                passes.append({
                    "pass_id": "pass2_music",
                    "label": "Pass: Music (BS Roformer SW 6-Stems)",
                    "sep_type": 63,
                    "add_opt1": None,
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": music_keep,
                    "temp_feed_drums_only": False,
                })

            rhythm_keep = [s for s in ("drums", "bass") if s in wanted_set]
            need_temp_drums = want_drum_kit and ("drums" not in rhythm_keep)
            if rhythm_keep or need_temp_drums:
                passes.append({
                    "pass_id": "pass3_rhythm",
                    "label": "Pass: Rhythm (Demucs4 HT ft)",
                    "sep_type": 20,
                    "add_opt1": "0",
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": rhythm_keep,
                    "temp_feed_drums_only": need_temp_drums,
                })

        if want_drum_kit:
            passes.append({
                "pass_id": "pass4_drumsep",
                "label": "Pass: Drum Kit Split (DrumSep Standalone on Isolated Drums)",
                "sep_type": 37,
                "add_opt1": None,
                "add_opt2": None,
                "free_tier_safe": True,
                "input_source": "isolated_drums",
                "keep_stems": ["drum_kit"],
                "archive_unsplit_drums_after": not want_unsplit_drums,
                "temp_feed_drums_only": False,
            })

        for p in passes:
            if p["sep_type"] in PREMIUM_BLOCKED_SEP_TYPES:
                msg = f"Internal safety block: sep_type={p['sep_type']} is Premium-only."
                print(f"[ERROR] {msg}")
                return {"ok": False, "reason": msg, "passes": []}

        print(
            f"[SUCCESS] Planned {len(passes)} Free-Tier pass(es) "
            f"[{FREE_ALLOWED_OUTPUT_FORMATS[fmt_id]}] for stems={wanted}."
        )
        return {
            "ok": True,
            "reason": f"Planned {len(passes)} Free-Tier sequential pass(es).",
            "quality_mode": mode,
            "output_format": fmt_id,
            "selected_stems": wanted,
            "passes": passes,
        }

    except Exception:
        print("[ERROR] Unexpected failure inside build_free_tier_stem_plan:")
        print(traceback.format_exc())
        return {"ok": False, "reason": traceback.format_exc(), "passes": []}


# ==============================================================================
# HELPER: WINDOWS FILENAME SANITIZER & EXACT STEM-ROLE CLASSIFIER
# ==============================================================================
def sanitize_windows_filename(raw_name, fallback_name="mvsep_stem.wav"):
    """
    Cleans illegal Windows path characters (<>:"/\\|?*), query strings, and control
    characters from remote MVSep filenames while preserving the file extension.
    """
    text = str(raw_name or "").split("?", 1)[0].replace("\\", "/")
    base = os.path.basename(text).strip()
    if not base:
        return fallback_name
    # Replace Windows-forbidden characters with underscores
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback_name


def classify_mvsep_stem_role(filename):
    """
    Classifies a downloaded MVSep stem filename into one of the canonical
    SUPPORTED_INDIVIDUAL_STEMS roles without substring collisions.

    Important ordering:
      1. 'no_vocals' / 'instrum' / 'karaoke' MUST be checked BEFORE 'vocal'
         so an instrumental stem is never misclassified as 'vocals'.
      2. Drum-kit sub-elements ('kick', 'snare', 'hihat', etc.) MUST be checked
         BEFORE generic 'drum' so DrumSep outputs map to 'drum_kit'.
    """
    stem_only = os.path.splitext(os.path.basename(str(filename or "")))[0].lower()
    # Normalize separators so word-boundary matching catches "(vocals)", "_no_vocals", etc.
    norm = re.sub(r"[^a-z0-9]+", " ", stem_only).strip()

    # 1. Explicit lead/backing sub-stems must be distinct from karaoke mixes.
    if "backing" in norm:
        return "backing"
    if "lead" in norm and not any(token in norm for token in ("guitar", "synth", "instrument")):
        return "lead"

    # 2. Instrumental check must precede generic vocal matching.
    if any(tok in norm for tok in ("no vocal", "no vocals", "instrum", "instrumental", "karaoke", "accompaniment")):
        return "instrumental"

    # 2. DrumSep individual kit parts check (must precede generic drums!)
    kit_tokens = ("kick", "snare", "toms", "tom", "hihat", "hi hat", "hh", "ride", "crash", "cymbal", "overhead")
    if any(re.search(rf"\b{re.escape(tok)}\b", norm) for tok in kit_tokens):
        return "drum_kit"

    # 3. Lead/backing vocals
    if any(tok in norm for tok in ("vocal", "acapella", "voice")):
        return "vocals"

    # 4. Individual instrument stems
    if "drum" in norm:
        return "drums"
    if "bass" in norm:
        return "bass"
    if "guitar" in norm or re.search(r"\bgtr\b", norm):
        return "guitar"
    if "piano" in norm or re.search(r"\bkeys\b", norm) or "keyboard" in norm:
        return "piano"

    # 5. Everything else (strings, cello, synth, crowd ambience, "other")
    return "other"


def _is_duplicate_stem_role(role, seen_roles):
    duplicate = role in seen_roles
    seen_roles.add(role)
    return duplicate


def _atomic_download_file_with_retries(url, dest_path, max_retries=3, timeout=(15, 180), log_callback=print):
    """
    Streams a remote URL to '<dest_path>.part' with exponential retry backoff,
    verifies Content-Length & non-zero bytes, and atomically swaps into dest_path.
    """
    part_path = f"{dest_path}.part"
    last_err = None

    for attempt in range(1, max(1, int(max_retries)) + 1):
        try:
            # Remove any stale partial file before retrying
            if os.path.isfile(part_path):
                try:
                    os.remove(part_path)
                except OSError:
                    pass

            log_callback(f"[RUN] Downloading '{os.path.basename(dest_path)}' (attempt {attempt}/{max_retries})...")
            with requests.get(url, stream=True, timeout=timeout, allow_redirects=True) as resp:
                resp.raise_for_status()
                expected_len = resp.headers.get("Content-Length")
                expected_bytes = int(expected_len) if (expected_len and expected_len.isdigit()) else None

                bytes_written = 0
                with open(part_path, "wb") as out_f:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if chunk:
                            out_f.write(chunk)
                            bytes_written += len(chunk)

            if bytes_written <= 0:
                raise IOError("Downloaded 0 bytes from server.")
            if expected_bytes is not None and bytes_written < expected_bytes:
                raise IOError(f"Truncated download: got {bytes_written} of {expected_bytes} expected bytes.")

            # Atomic rename guarantees half-written WAVs never appear in the stem workspace
            os.replace(part_path, dest_path)
            log_callback(
                f"[SUCCESS] Saved '{os.path.basename(dest_path)}' ({bytes_written / (1024 * 1024):.2f} MB)"
            )
            return dest_path

        except Exception as ex:
            last_err = ex
            log_callback(f"[ERROR] Download attempt {attempt}/{max_retries} failed for '{os.path.basename(dest_path)}': {ex}")
            if os.path.isfile(part_path):
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            if attempt < max_retries:
                backoff = min(2 ** attempt, 8)
                log_callback(f"[INFO] Retrying in {backoff}s...")
                time.sleep(backoff)

    raise RuntimeError(f"Failed downloading '{url}' after {max_retries} attempt(s): {last_err}")


# ==============================================================================
# FUNCTION 3: BULLETPROOF MVSEP DOWNLOADER + INDIVIDUAL STEM FILTER
# ==============================================================================
def download_mvsep_job_stems(
    job_hash,
    song_workspace_dir,
    unused_root_dir,
    pass_id="manual_recover",
    keep_stems=None,
    temp_feed_drums_only=False,
    api_get_url=MVSEP_API_GET_URL,
    max_retries=3,
    request_timeout=(15, 180),
    log_callback=print,
):
    """
    Fetches finished file links for an MVSep job hash, downloads them safely via
    atomic .part writes with 3x retry backoff, extracts any .zip archives, and
    stages ONLY the individual stems matching keep_stems into song_workspace_dir.

    Args:
        job_hash (str): MVSep job hash returned by /api/separation/create.
        song_workspace_dir (str): Active <Song_Name>_Stems folder for HMS Cleaner.
        unused_root_dir (str): Sibling <Song_Name>_Stems_Unused_Passes folder.
        pass_id (str): Prefix / subfolder label for this pass (e.g. 'pass_6stem_sw').
        keep_stems (list[str] | None): Canonical stems to keep (e.g. ['vocals', 'guitar']).
            If None, keeps ALL downloaded audio stems.
        temp_feed_drums_only (bool): When True, still records isolated_drums path
            even if 'drums' is archived into unused_root_dir (for follow-up DrumSep).
        api_get_url (str): Overrideable MVSep /api/separation/get endpoint (for testing).
        max_retries (int): Max HTTP retry attempts per metadata/file call.
        request_timeout (tuple[int, int]): (connect_timeout, read_timeout) seconds.
        log_callback (callable): Logger callback.

    Returns:
        dict: {
            "ok": bool,
            "status": str,            # "done", "waiting", "processing", "failed", "error"
            "kept": list[str],        # Final staged paths inside song_workspace_dir
            "archived": list[str],    # Unselected stem paths inside unused_root_dir
            "isolated_drums": str | None,
            "error": str,
        }
    """
    log_callback("=" * 75)
    log_callback(
        f"[RUN] Function 3: Fetching MVSep job '{job_hash}' "
        f"(pass={pass_id}, keep_stems={keep_stems})"
    )
    log_callback("=" * 75)

    result = {
        "ok": False,
        "status": "error",
        "kept": [],
        "archived": [],
        "isolated_drums": None,
        "error": "",
    }

    try:
        clean_hash = str(job_hash or "").strip()
        if not clean_hash:
            result["error"] = "Missing MVSep job_hash."
            log_callback(f"[ERROR] {result['error']}")
            return result

        # --- Phase 1: Fetch job metadata from MVSep with retry ---
        meta_json = None
        last_meta_err = None
        for attempt in range(1, max(1, int(max_retries)) + 1):
            try:
                resp = requests.get(api_get_url, params={"hash": clean_hash}, timeout=request_timeout)
                resp.raise_for_status()
                meta_json = resp.json()
                break
            except Exception as ex:
                last_meta_err = ex
                log_callback(f"[ERROR] Metadata fetch attempt {attempt}/{max_retries} failed: {ex}")
                if attempt < max_retries:
                    time.sleep(min(2 ** attempt, 6))

        if meta_json is None:
            result["error"] = f"Could not query MVSep job '{clean_hash}': {last_meta_err}"
            log_callback(f"[ERROR] {result['error']}")
            return result

        job_status = str(meta_json.get("status") or "unknown").lower()
        data_block = meta_json.get("data") if isinstance(meta_json.get("data"), dict) else {}
        result["status"] = job_status

        if job_status != "done":
            msg = data_block.get("message") or f"MVSep job '{clean_hash}' is not done yet (status={job_status})."
            result["error"] = str(msg)
            level = "[INFO]" if job_status in ("waiting", "processing", "distributing", "merging") else "[ERROR]"
            log_callback(f"{level} {msg}")
            return result

        # --- Phase 2: Collect download URLs (handles data.files, top-level files, or data.link ZIP) ---
        download_specs = []
        raw_files = data_block.get("files") or meta_json.get("files") or []
        if isinstance(raw_files, list) and raw_files:
            for idx, entry in enumerate(raw_files, start=1):
                if not isinstance(entry, dict):
                    continue
                url = entry.get("url") or entry.get("link") or entry.get("download_url")
                if not url:
                    continue
                # Prefer explicit filename from MVSep JSON, falling back to URL path basename
                raw_name = (
                    entry.get("download")
                    or entry.get("name")
                    or unquote(urlparse(str(url)).path.rsplit("/", 1)[-1])
                    or f"stem_{idx}.wav"
                )
                download_specs.append((str(url), sanitize_windows_filename(raw_name, f"stem_{idx}.wav")))
        elif data_block.get("link"):
            z_url = str(data_block["link"])
            z_name = sanitize_windows_filename(
                unquote(urlparse(z_url).path.rsplit("/", 1)[-1]) or "stems.zip",
                "stems.zip",
            )
            download_specs.append((z_url, z_name))

        if not download_specs:
            result["error"] = f"MVSep reported status='done' for '{clean_hash}', but returned 0 downloadable file links."
            log_callback(f"[ERROR] {result['error']}")
            return result

        # --- Phase 3: Download atomically into a temp staging dir outside song_workspace_dir ---
        os.makedirs(song_workspace_dir, exist_ok=True)
        pass_unused_dir = os.path.join(unused_root_dir, pass_id)
        tmp_dl_dir = os.path.join(pass_unused_dir, "_dl_staging")
        os.makedirs(tmp_dl_dir, exist_ok=True)

        downloaded_paths = []
        for url, safe_name in download_specs:
            target_file = os.path.join(tmp_dl_dir, safe_name)
            saved = _atomic_download_file_with_retries(
                url=url,
                dest_path=target_file,
                max_retries=max_retries,
                timeout=request_timeout,
                log_callback=log_callback,
            )
            downloaded_paths.append(saved)

        # --- Phase 4: Expand any downloaded ZIP archives safely ---
        expanded_audio_files = []
        for fpath in downloaded_paths:
            if fpath.lower().endswith(".zip"):
                extract_dir = os.path.join(pass_unused_dir, "_zip_extracted")
                os.makedirs(extract_dir, exist_ok=True)
                log_callback(f"[RUN] Extracting ZIP archive: {os.path.basename(fpath)}")
                with zipfile.ZipFile(fpath, "r") as zf:
                    for member in zf.infolist():
                        if member.is_dir():
                            continue
                        safe_member = sanitize_windows_filename(member.filename)
                        ext = os.path.splitext(safe_member)[1].lower()
                        if ext not in AUDIO_EXTENSIONS:
                            continue
                        out_member = os.path.join(extract_dir, safe_member)
                        with zf.open(member) as src_f, open(out_member, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
                        expanded_audio_files.append(out_member)
                # Keep original ZIP archived outside workspace
                shutil.move(fpath, os.path.join(pass_unused_dir, os.path.basename(fpath)))
            else:
                expanded_audio_files.append(fpath)

        # --- Phase 5: Filter strictly by user's selected individual stems ---
        keep_set = {str(s).strip().lower() for s in keep_stems} if keep_stems is not None else None

        kept_roles = set()
        for src_audio in expanded_audio_files:
            fname = os.path.basename(src_audio)
            role = classify_mvsep_stem_role(fname)
            should_keep = (keep_set is None) or (role in keep_set)
            duplicate_role = should_keep and _is_duplicate_stem_role(role, kept_roles)

            if should_keep and not duplicate_role:
                dest_name = f"{pass_id}_{fname}" if not fname.startswith(f"{pass_id}_") else fname
                dest_path = os.path.join(song_workspace_dir, dest_name)
                shutil.move(src_audio, dest_path)
                result["kept"].append(dest_path)
                kept_roles.add(role)
                log_callback(f"[SUCCESS] [{role.upper():<12}] KEPT     -> {dest_name}")
                if role == "drums" and pass_id != "pass4_drumsep":
                    result["isolated_drums"] = dest_path
            else:
                arch_path = os.path.join(pass_unused_dir, fname)
                shutil.move(src_audio, arch_path)
                result["archived"].append(arch_path)
                quarantine_note = " DUPLICATE" if duplicate_role else ""
                log_callback(f"[INFO]    [{role.upper():<12}] ARCHIVED{quarantine_note} -> {pass_id}/{fname}")
                # Preserve isolated drums path even when archived if needed as DrumSep input
                if role == "drums" and (temp_feed_drums_only or result["isolated_drums"] is None):
                    result["isolated_drums"] = arch_path

        # Clean empty temp staging directory
        shutil.rmtree(tmp_dl_dir, ignore_errors=True)

        result["ok"] = True
        log_callback(
            f"[SUCCESS] Function 3 complete: kept={len(result['kept'])} stem(s), "
            f"archived={len(result['archived'])} stem(s) -> {song_workspace_dir}"
        )
        return result

    except Exception as ex:
        result["error"] = str(ex)
        log_callback(f"[ERROR] Function 3 failed for job '{job_hash}': {ex}")
        log_callback(traceback.format_exc())
        return result




def _attach_individual_stem_picker_to_runner():
    import os as _os
    import shutil as _shutil
    import threading as _threading
    import traceback as _tb
    import requests as _requests
    import hms_stem_engine as _spe

    def _start_selected_stems(
        self,
        api_token,
        song_file_path,
        selected_stems,
        quality_mode="fast",
        output_format=1,
        auto_clean=True,
        mix_style="auto",
        target_dir=None,
        free_tier_safe=True,
    ):
        if not api_token or not str(api_token).strip():
            return {"status": "error", "message": "Missing MVSep API token. Save your token in the API Vault first."}
        if not song_file_path or not _os.path.isfile(song_file_path):
            return {"status": "error", "message": f"Audio file not found: {song_file_path}"}

        # Build & validate 100% Free-Tier minimum pass plan for exact user-checked stems
        plan = _spe.plan_selected_stems(
            selected_stems=selected_stems,
            quality_mode=quality_mode,
            output_format=output_format,
            free_tier_safe=free_tier_safe,
        )
        if not plan.get("ok"):
            return {"status": "error", "message": plan.get("reason", "Invalid Free-Tier stem selection.")}

        # Check 100 MB Free-Tier upload cap upfront
        size_mb = _os.path.getsize(song_file_path) / (1024 * 1024)
        ext = _os.path.splitext(song_file_path)[1].lower()
        if size_mb > FREE_TIER_MAX_FILE_MB and ext != ".wav":
            return {
                "status": "error",
                "message": f"File is {size_mb:.1f} MB (MVSep Free Tier max is 100 MB; WAVs auto-compress to FLAC).",
            }

        if not self._job_lock.acquire(blocking=False):
            msg = "MVSep Free-Tier Lock: Another job is already running (max 1 concurrent job)."
            self._log(f"[ERROR] {msg}")
            return {"status": "error", "message": msg}

        self._cancel_event.clear()
        passes = plan["passes"]
        with self._state_lock:
            self._state.update({
                "running": True,
                "free_tier_safe": bool(free_tier_safe),
                "current_pass_index": 0,
                "total_passes": len(passes),
                "current_pass_label": "Initializing Free-Tier individual stem queue...",
                "song_workspace_dir": "",
                "last_job_hash": "",
                "pass_hashes": [],
                "selected_stems": list(plan["selected_stems"]),
                "error": "",
                "logs": [
                    f"[RUN] Free-Tier Individual Stem Queue: stems={plan['selected_stems']} | "
                    f"mode={quality_mode} | {len(passes)} pass(es)."
                ],
            })

        worker = _threading.Thread(
            target=self._run_selected_stems_worker,
            args=(
                api_token.strip(),
                song_file_path,
                plan,
                bool(auto_clean),
                str(mix_style or "auto"),
                target_dir,
            ),
            daemon=True,
        )
        worker.start()
        return {
            "status": "ok",
            "total_passes": len(passes),
            "plan": plan,
            "message": f"Queued {len(passes)} Free-Tier pass(es) for {', '.join(plan['selected_stems'])}.",
        }

    def _run_selected_stems_worker(self, api_token, song_file_path, plan, auto_clean, mix_style, target_dir=None):
        try:
            parent_dir = _os.path.dirname(_os.path.abspath(song_file_path))
            raw_base = _os.path.splitext(_os.path.basename(song_file_path))[0]
            clean_song = "".join("_" if c in '<>:"/\\|?* ' else c for c in raw_base).strip("_") or "MVSep_Song"

            workspace_dir = _os.path.abspath(target_dir) if target_dir else _os.path.join(parent_dir, f"{clean_song}_Stems")
            unused_sibling_dir = _os.path.join(parent_dir, f"{clean_song}_Stems_Unused_Passes")
            _os.makedirs(workspace_dir, exist_ok=True)
            isolated_drums_path = None
            output_format = int(plan["output_format"])
            passes = plan["passes"]

            with self._state_lock:
                self._state["song_workspace_dir"] = workspace_dir

            for idx, pspec in enumerate(passes, start=1):
                if self._cancel_event.is_set():
                    self._log("[INFO] Queue cancelled by user.")
                    return

                pid = pspec["pass_id"]
                with self._state_lock:
                    self._state["current_pass_index"] = idx
                    self._state["current_pass_label"] = pspec["label"]

                self._log("=" * 65)
                self._log(f"[RUN] Pass {idx}/{len(passes)}: {pspec['label']} (keep={pspec['keep_stems']})")

                pass_input = song_file_path
                if pspec.get("input_source") == "isolated_drums":
                    if isolated_drums_path and _os.path.isfile(isolated_drums_path):
                        pass_input = isolated_drums_path
                        self._log(f"[INFO] Feeding isolated Drums WAV into DrumSep: {_os.path.basename(pass_input)}")
                    else:
                        self._log("[ERROR] Skipping DrumSep: isolated Drums stem was not found from prior pass.")
                        continue

                # 1. Pre-compress WAV > 15 MB to lossless FLAC and upload to MVSep
                upload_path, is_temp, mime = _prepare_upload_audio(pass_input, self._log)
                job_hash = ""
                try:
                    form_data = {
                        "api_token": api_token,
                        "sep_type": str(pspec["sep_type"]),
                        "output_format": str(output_format),
                    }
                    if pspec.get("add_opt1") not in (None, ""):
                        form_data["add_opt1"] = str(pspec["add_opt1"])
                    if pspec.get("add_opt2") not in (None, ""):
                        form_data["add_opt2"] = str(pspec["add_opt2"])

                    base = _os.path.splitext(_os.path.basename(pass_input))[0]
                    ext = _os.path.splitext(upload_path)[1].lower()
                    with open(upload_path, "rb") as fh:
                        resp = _requests.post(
                            API_CREATE_URL,
                            data=form_data,
                            files={"audiofile": (f"{base}{ext}", fh, mime)},
                            timeout=UPLOAD_SOCKET_TIMEOUT,
                        )
                    if resp.status_code != 200:
                        raise RuntimeError(f"MVSep create HTTP {resp.status_code}: {resp.text[:300]}")
                    rj = resp.json()
                    if not rj.get("success"):
                        raise RuntimeError(rj.get("data", {}).get("message", "MVSep rejected separation job."))
                    job_hash = str(rj["data"]["hash"])
                finally:
                    if is_temp and _os.path.isfile(upload_path):
                        try:
                            _os.remove(upload_path)
                        except OSError:
                            pass

                with self._state_lock:
                    self._state["last_job_hash"] = job_hash
                    self._state.setdefault("pass_hashes", []).append({"pass_id": pid, "hash": job_hash})
                self._log(f"[SUCCESS] Job accepted! Hash={job_hash} (saveable for instant recovery). Polling every {POLL_INTERVAL_SECONDS}s...")

                # 2. Poll until status == 'done' (no artificial 20-min Free-Tier cutoff)
                poll_started = time.monotonic()
                while not self._cancel_event.is_set():
                    if time.monotonic() - poll_started > MAX_POLL_SECONDS:
                        raise TimeoutError(f"MVSep job {job_hash} exceeded the {MAX_POLL_SECONDS}-second polling limit.")
                    if self._cancel_event.wait(POLL_INTERVAL_SECONDS):
                        return
                    try:
                        poll = _requests.get(API_GET_URL, params={"hash": job_hash}, timeout=REQUEST_TIMEOUT)
                        if poll.status_code != 200:
                            self._log(f"[INFO] Poll HTTP {poll.status_code}; retrying...")
                            continue
                        pj = poll.json()
                    except Exception as pex:
                        self._log(f"[INFO] Transient poll error ({pex}); retrying...")
                        continue

                    status = str(pj.get("status") or "unknown").lower()
                    dblock = pj.get("data") if isinstance(pj.get("data"), dict) else {}
                    if status == "waiting":
                        self._log(
                            f"[INFO] Queue WAITING (order={dblock.get('current_order', '?')}, "
                            f"ahead={dblock.get('queue_count', '?')} | hash={job_hash})"
                        )
                    elif status in ("processing", "distributing", "merging"):
                        self._log(f"[INFO] GPU Status: {status.upper()} (hash={job_hash})...")
                    elif status == "done":
                        break
                    elif status in ("failed", "not_found"):
                        raise RuntimeError(dblock.get("message", f"MVSep job failed (status={status})"))

                if self._cancel_event.is_set():
                    return

                # 3. Bulletproof atomic .part download + 3x retries + exact individual-stem filter
                dl_res = _spe.download_mvsep_job_stems(
                    job_hash=job_hash,
                    song_workspace_dir=workspace_dir,
                    unused_root_dir=unused_sibling_dir,
                    pass_id=pid,
                    keep_stems=pspec["keep_stems"],
                    temp_feed_drums_only=bool(pspec.get("temp_feed_drums_only", False)),
                    api_get_url=API_GET_URL,
                    max_retries=3,
                    log_callback=self._log,
                )
                if not dl_res.get("ok"):
                    raise RuntimeError(dl_res.get("error", f"Download failed for hash={job_hash}"))

                if dl_res.get("isolated_drums"):
                    isolated_drums_path = dl_res["isolated_drums"]

                if (
                    pid == "pass4_drumsep"
                    and pspec.get("archive_unsplit_drums_after")
                    and dl_res.get("kept")
                    and isolated_drums_path
                    and _os.path.isfile(isolated_drums_path)
                    and _os.path.dirname(_os.path.abspath(isolated_drums_path)) == _os.path.abspath(workspace_dir)
                ):
                    _shutil.move(isolated_drums_path, _os.path.join(unused_sibling_dir, _os.path.basename(isolated_drums_path)))
                    self._log("[INFO] Archived unsplit Drums WAV (replaced by DrumSep kit stems).")

                if idx < len(passes) and not self._cancel_event.is_set():
                    self._log(f"[INFO] Free-Tier 1-job cooldown ({INTER_PASS_COOLDOWN_SECONDS}s) before next pass...")
                    self._cancel_event.wait(INTER_PASS_COOLDOWN_SECONDS)

            if not self._cancel_event.is_set():
                write_stem_metadata(song_file_path, workspace_dir, self._log)
            self._log(f"[SUCCESS] Selected stems ready in: {workspace_dir}")

            if auto_clean and not self._cancel_event.is_set():
                self._log("[RUN] Triggering HMS Stem Cleaner VST3 Auto-Clean + 24-Bit Master...")
                try:
                    import hms_stem_cleaner_app as _hms
                    _hms.execute_stem_cleanup(
                        source_dir=workspace_dir,
                        dest_root=None,
                        dry_run=False,
                        move_source_files=False,
                        render_master=True,
                    )
                    self._log("[SUCCESS] HMS Auto-Clean & 24-Bit Master Mixdown complete!")
                except Exception:
                    self._log("[ERROR] Post-pass HMS Auto-Clean failed:")
                    self._log(_tb.format_exc())

        except Exception as ex:
            with self._state_lock:
                self._state["error"] = str(ex)
            self._log(f"[ERROR] Free-Tier stem queue halted: {ex}")
            self._log(_tb.format_exc())
        finally:
            with self._state_lock:
                self._state["running"] = False
            self._job_lock.release()

    def _recover_job_hash(self, job_hash, target_dir="", selected_stems=None):
        clean_hash = str(job_hash or "").strip()
        if not clean_hash:
            return {"status": "error", "message": "Enter a valid MVSep Job Hash to recover."}
        out_dir = str(target_dir or "").strip()
        if not out_dir:
            out_dir = self._state.get("song_workspace_dir") or _os.path.join(_os.path.expanduser("~"), "Downloads", f"MVSep_{clean_hash}_Stems")
        out_dir = _os.path.normpath(out_dir)
        unused_dir = f"{out_dir}_Unused_Passes"
        keep = [str(s).strip().lower() for s in selected_stems if str(s).strip()] if selected_stems else None
        res = _spe.download_mvsep_job_stems(
            job_hash=clean_hash,
            song_workspace_dir=out_dir,
            unused_root_dir=unused_dir,
            pass_id="recovered",
            keep_stems=keep,
            api_get_url=API_GET_URL,
            max_retries=3,
            log_callback=self._log,
        )
        if res.get("ok"):
            write_stem_metadata(None, out_dir, self._log)
            with self._state_lock:
                self._state["song_workspace_dir"] = out_dir
                self._state["last_job_hash"] = clean_hash
            return {
                "status": "ok",
                "song_workspace_dir": out_dir,
                "kept": res["kept"],
                "archived": res["archived"],
                "message": f"Recovered {len(res['kept'])} stem(s) into {out_dir}",
            }
        return {"status": "error", "message": res.get("error", "Recovery failed."), "job_status": res.get("status", "error")}

    SequentialMVSepQueueRunner.start_selected_stems = _start_selected_stems
    SequentialMVSepQueueRunner._run_selected_stems_worker = _run_selected_stems_worker
    SequentialMVSepQueueRunner.recover_job_hash = _recover_job_hash


_attach_individual_stem_picker_to_runner()

STEM_LABELS = {
    "Vocals": "vocals",
    "Lead/Backing Split": "lead_backing",
    "Lead/Backing": "lead_backing",
    "Drums": "drums",
    "DrumSep Kit": "drum_kit",
    "DrumSep": "drum_kit",
    "Bass": "bass",
    "Guitar": "guitar",
    "Piano": "piano",
    "Other_Synths": "other",
}


def normalize_selected_stems(selected_stems):
    """Normalize console labels to the planner's canonical stem identifiers."""
    normalized = []
    for stem in selected_stems or []:
        value = str(stem).strip()
        canonical = STEM_LABELS.get(value, value.lower())
        normalized.extend(("lead", "backing") if canonical == "lead_backing" else (canonical,))
    return list(dict.fromkeys(normalized))


def plan_selected_stems(selected_stems, output_format=1, quality_mode="fast", free_tier_safe=True):
    """Build and validate a minimum-pass plan for user-selected stems."""
    normalized = normalize_selected_stems(selected_stems)
    has_lead_backing = "lead" in normalized or "backing" in normalized
    base_stems = [stem for stem in normalized if stem not in {"lead", "backing"}]
    if has_lead_backing and free_tier_safe:
        return {
            "ok": False,
            "reason": "Lead/Backing Split uses unverified MVSep model 49 and is blocked by Free-Tier Safe Mode.",
            "passes": [],
        }
    if base_stems:
        plan = build_free_tier_stem_plan(base_stems, quality_mode=quality_mode, output_format=output_format)
        if not plan.get("ok"):
            return plan
    else:
        try:
            format_id = int(output_format)
        except (TypeError, ValueError):
            return {"ok": False, "reason": f"Invalid output_format={output_format!r}.", "passes": []}
        if format_id not in FREE_ALLOWED_OUTPUT_FORMATS:
            return {"ok": False, "reason": f"Unsupported output_format={format_id}.", "passes": []}
        plan = {
            "ok": True, "reason": "Planned 1 MVSep pass.", "quality_mode": quality_mode,
            "output_format": format_id, "selected_stems": [],
            "passes": [],
        }
    if has_lead_backing:
        plan["passes"].append({
            "pass_id": "pass_lead_backing",
            "label": "Mel-Band Roformer Karaoke (Lead / Backing Split)",
            "sep_type": 49,
            "add_opt1": None,
            "add_opt2": None,
            "free_tier_safe": False,
            "input_source": "full_song",
            "keep_stems": ["lead", "backing"],
            "temp_feed_drums_only": False,
        })
    plan["selected_stems"] = normalized
    if free_tier_safe:
        for spec in plan["passes"]:
            check = validate_mvsep_free_tier_request(spec["sep_type"], output_format, free_tier_safe=True)
            if not check.get("ok"):
                return {"ok": False, "reason": check["reason"], "passes": []}
    return plan


def default_destination_dir(source_file):
    """Return <source directory>/<song name>_Stems for an audio source."""
    source = os.path.abspath(os.fspath(source_file))
    parent = os.path.dirname(source)
    raw_name = os.path.splitext(os.path.basename(source))[0]
    safe_name = "".join("_" if c in '<>:\"/\\|?* ' else c for c in raw_name).strip("_") or "MVSep_Song"
    return os.path.join(parent, f"{safe_name}_Stems")


def list_destination_wavs(folder_path):
    """List destination WAV files, with role and size metadata, deterministically."""
    folder = os.path.abspath(os.fspath(folder_path))
    if not os.path.isdir(folder):
        return []
    entries = []
    for name in os.listdir(folder):
        full_path = os.path.join(folder, name)
        if os.path.isfile(full_path) and os.path.splitext(name)[1].lower() == ".wav":
            entries.append({"name": name, "full_path": full_path, "size": os.path.getsize(full_path),
                            "role": classify_mvsep_stem_role(name)})
    return sorted(entries, key=lambda item: item["name"].casefold())


def write_stem_metadata(source_file, destination_dir, log_callback=print):
    """Atomically preserve song mix settings and recipe data alongside extracted stems."""
    destination = Path(destination_dir).resolve()
    source_path = Path(source_file).resolve() if source_file else None
    song_name = source_path.stem if source_path else destination.name.removesuffix("_Stems")
    if not song_name:
        song_name = "Recovered_Stems"
    settings_name = f"{song_name}_MIX_SETTINGS.json"
    settings_parent = source_path.parent if source_path else destination
    settings_candidates = list(settings_parent.glob("*_MIX_SETTINGS.json"))
    settings_source = next(
        (path for path in settings_candidates if path.name.casefold() == settings_name.casefold()),
        settings_candidates[0] if settings_candidates else None,
    )
    if settings_source and settings_source.is_file():
        settings_bytes = settings_source.read_bytes()
    else:
        settings_bytes = json.dumps({
            "song_name": song_name,
            "mix_style": "heavy",
            "vocal_gate_db": -33.0,
            "bus_weights": {"Vocals": 1.08, "Rhythm": 1.04, "Music": 0.90},
            "vst_overrides": {},
            "stem_overrides": {},
        }, indent=2).encode("utf-8")
    atomic_write_bytes(destination / settings_name, settings_bytes)

    recipe_path = destination / f"{song_name}.hms_recipe.json"
    source_recipe = (
        source_path.parent / f"{song_name}.hms_recipe.json"
        if source_path else destination / f"{song_name}.hms_recipe.json"
    )
    recipe = {}
    existing_recipe = recipe_path if recipe_path.is_file() else source_recipe
    if existing_recipe.is_file():
        with existing_recipe.open("r", encoding="utf-8") as recipe_file:
            recipe = json.load(recipe_file)
    if not isinstance(recipe, dict):
        raise ValueError(f"Invalid stem recipe object: {existing_recipe}")
    recipe.setdefault("recipe_name", f"{song_name} HMS Stem Recipe")
    recipe.setdefault("mix_settings", {})
    recipe["stem_extraction"] = {
        "source_file": str(source_path) if source_path else "",
        "destination_dir": str(destination),
        "wav_files": [item["name"] for item in list_destination_wavs(destination)],
    }
    atomic_write_bytes(recipe_path, json.dumps(recipe, indent=2).encode("utf-8"))
    log_callback(f"[SUCCESS] Saved mix settings and recipe metadata in {destination}")


def atomic_write_bytes(target_path, contents):
    """Atomically write bytes beside their destination file."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    try:
        with temporary.open("wb") as target_file:
            target_file.write(contents)
            target_file.flush()
            os.fsync(target_file.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def run_self_test():
    print("[RUN] hms_stem_engine self-test")
    single = plan_selected_stems(["Vocals", "Drums", "Bass", "Guitar", "Piano", "Other_Synths"])
    assert single["ok"] and len(single["passes"]) == 1, single
    multi = plan_selected_stems(["Drums", "DrumSep Kit"])
    assert multi["ok"] and len(multi["passes"]) == 2, multi
    assert not plan_selected_stems(["Lead/Backing Split"], free_tier_safe=True)["ok"]
    lead_backing = plan_selected_stems(["Lead/Backing Split"], free_tier_safe=False)
    assert lead_backing["ok"] and lead_backing["passes"][0]["sep_type"] == 49
    assert "other" in single["passes"][0]["keep_stems"], "Other_Synths must remain in the six-stem split."
    assert not validate_mvsep_free_tier_request(26, 1, free_tier_safe=True)["ok"]
    assert not validate_mvsep_free_tier_request(999, 1, free_tier_safe=True)["ok"]
    assert not validate_mvsep_free_tier_request(63, 5, free_tier_safe=True)["ok"]
    assert classify_mvsep_stem_role("mix_no_vocals.wav") == "instrumental"
    assert classify_mvsep_stem_role("drums_snare.wav") == "drum_kit"
    assert classify_mvsep_stem_role("karaoke_lead.wav") == "lead"
    assert classify_mvsep_stem_role("karaoke_backing.wav") == "backing"
    seen_roles = set()
    assert not _is_duplicate_stem_role("vocals", seen_roles)
    assert _is_duplicate_stem_role("vocals", seen_roles)
    with tempfile.TemporaryDirectory(prefix="hms_stem_engine_test_") as tmp:
        source_dir = Path(tmp) / "source"
        source_dir.mkdir()
        source_file = source_dir / "song.wav"
        source_file.write_bytes(b"RIFF")
        for name in ("z_vocals.wav", "a_guitar.wav", "ignore.mp3"):
            (Path(tmp) / name).write_bytes(b"RIFF")
        listed = list_destination_wavs(tmp)
        assert [item["name"] for item in listed] == ["a_guitar.wav", "z_vocals.wav"]
        assert [item["role"] for item in listed] == ["guitar", "vocals"]
        recipe = {"mix_settings": {"mix_style": "acoustic"}, "track_1_settings": {"enabled": True}}
        (source_dir / "song.hms_recipe.json").write_text(json.dumps(recipe), encoding="utf-8")
        settings = {"vst_overrides": {"master_ceiling_db": -0.8}, "stem_overrides": {"Vocals": {"solo": True}}}
        (source_dir / "song_MIX_SETTINGS.json").write_text(json.dumps(settings), encoding="utf-8")
        assert default_destination_dir(source_file) == os.path.join(str(source_dir), "song_Stems")
        write_stem_metadata(source_file, tmp)
        saved_recipe = json.loads((Path(tmp) / "song.hms_recipe.json").read_text(encoding="utf-8"))
        saved_settings = json.loads((Path(tmp) / "song_MIX_SETTINGS.json").read_text(encoding="utf-8"))
        assert saved_recipe["mix_settings"] == recipe["mix_settings"]
        assert saved_recipe["track_1_settings"] == recipe["track_1_settings"]
        assert saved_settings == settings
    print("[SUCCESS] Single/multi-pass planning, Safe Mode, duplicate classification, Other_Synths, and WAV listing passed.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Unified HMS stem separation engine")
    parser.add_argument("--self-test", action="store_true", help="Run network-free engine checks")
    parser.add_argument("--recover-hash", default="", help="Recover files for an existing MVSep job hash")
    parser.add_argument("--out", default="", help="Destination folder for hash recovery")
    parser.add_argument("--stems", default="", help="Comma-separated stems to keep")
    args = parser.parse_args()
    if args.recover_hash:
        output = os.path.abspath(args.out or os.path.join(os.getcwd(), f"Recovered_{args.recover_hash}_Stems"))
        result = download_mvsep_job_stems(args.recover_hash, output, f"{output}_Unused_Passes",
                                          pass_id="recovered", keep_stems=normalize_selected_stems(args.stems.split(",") if args.stems else None))
        if result.get("ok"):
            write_stem_metadata(None, output)
        sys.exit(0 if result["ok"] else 1)
    if args.self_test:
        run_self_test()
    else:
        parser.print_help()
