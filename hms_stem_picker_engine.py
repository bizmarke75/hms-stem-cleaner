# Save as: C:\github\projects\hms_stem_picker_engine.py
# Isolated Test (Functions 2 & 3):
#   & "$env:LOCALAPPDATA\Programs\Python\Python314\python.exe" -u C:\github\projects\hms_stem_picker_engine.py
# Recover Any Finished MVSep Job Hash Directly:
#   & "$env:LOCALAPPDATA\Programs\Python\Python314\python.exe" -u C:\github\projects\hms_stem_picker_engine.py --recover-hash <HASH> --out "C:\path\to\Song_Stems" --stems vocals,guitar

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import unquote, urlparse

import requests

# ==============================================================================
# MVSEP REGISTERED FREE-TIER CONSTANTS & INDIVIDUAL STEM CATALOG
# ==============================================================================
MVSEP_API_CREATE_URL = "https://mvsep.com/api/separation/create"
MVSEP_API_GET_URL = "https://mvsep.com/api/separation/get"
PREMIUM_BLOCKED_SEP_TYPES = {26, 28, 30}   # Premium Ensemble models (blocked on Free Tier)
FREE_ALLOWED_OUTPUT_FORMATS = {
    0: "MP3 320 kbps",
    1: "WAV 16-bit (Uncompressed)",
    2: "FLAC 16-bit (Lossless)",
}

# Canonical individual stems the user can check/uncheck in the UI
SUPPORTED_INDIVIDUAL_STEMS = (
    "vocals",
    "instrumental",
    "drums",
    "bass",
    "guitar",
    "piano",
    "other",
    "drum_kit",
)

AUDIO_EXTENSIONS = {".wav", ".flac", ".mp3", ".m4a", ".ogg"}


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

    # 1. Instrumental / backing track check (must precede vocals!)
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

        for src_audio in expanded_audio_files:
            fname = os.path.basename(src_audio)
            role = classify_mvsep_stem_role(fname)
            should_keep = (keep_set is None) or (role in keep_set)

            if should_keep:
                dest_name = f"{pass_id}_{fname}" if not fname.startswith(f"{pass_id}_") else fname
                dest_path = os.path.join(song_workspace_dir, dest_name)
                shutil.move(src_audio, dest_path)
                result["kept"].append(dest_path)
                log_callback(f"[SUCCESS] [{role.upper():<12}] KEPT     -> {dest_name}")
                if role == "drums" and pass_id != "pass4_drumsep":
                    result["isolated_drums"] = dest_path
            else:
                arch_path = os.path.join(pass_unused_dir, fname)
                shutil.move(src_audio, arch_path)
                result["archived"].append(arch_path)
                log_callback(f"[INFO]    [{role.upper():<12}] ARCHIVED -> {pass_id}/{fname}")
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


# ==============================================================================
# ISOLATED VERIFICATION TEST DRIVER (LOCAL MOCK HTTP SERVER - ZERO CLOUD COST)
# ==============================================================================
def _run_isolated_self_tests():
    print("=== Verifying Functions 2 & 3 (Headless Local Mock Server) ===")

    # --- Function 2 sanity check ---
    plan = build_free_tier_stem_plan(["vocals", "guitar"], quality_mode="fast", output_format=1)
    assert plan["ok"] and len(plan["passes"]) == 1 and plan["passes"][0]["sep_type"] == 63

    # --- Role classifier boundary checks (no_vocals MUST NOT match vocals) ---
    assert classify_mvsep_stem_role("Built_To_Stay_(no_vocals).wav") == "instrumental"
    assert classify_mvsep_stem_role("Built_To_Stay_(instrum).wav") == "instrumental"
    assert classify_mvsep_stem_role("Built_To_Stay_(vocals).wav") == "vocals"
    assert classify_mvsep_stem_role("drums_snare.wav") == "drum_kit"
    assert classify_mvsep_stem_role("04_drums.wav") == "drums"
    assert classify_mvsep_stem_role("05_guitar.wav") == "guitar"
    print("[SUCCESS] Classifier boundary tests passed (no_vocals -> instrumental, snare -> drum_kit).")

    # --- Function 3 live HTTP retry + atomic .part + individual stem filter + ZIP tests ---
    with tempfile.TemporaryDirectory(prefix="hms_fn3_test_") as tmp_dir:
        # Build an in-memory ZIP payload for Test B
        zip_path = os.path.join(tmp_dir, "mock_bundle.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("track_(vocals).wav", b"RIFF" + b"V" * 1024)
            zf.writestr("track_(bass).wav", b"RIFF" + b"B" * 1024)
            zf.writestr("track_(other).wav", b"RIFF" + b"O" * 1024)
        with open(zip_path, "rb") as f:
            zip_bytes = f.read()

        attempt_counter = {"vocals_hits": 0}

        class _MockMVSepHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass  # Keep test console focused on [RUN]/[INFO]/[SUCCESS]

            def do_GET(self):
                host_base = f"http://127.0.0.1:{self.server.server_port}"
                if self.path.startswith("/api/get?hash=HASH_FILES"):
                    body = json.dumps({
                        "status": "done",
                        "data": {
                            "files": [
                                {"url": f"{host_base}/dl/vocals", "name": "Built:Stay_(vocals)?.wav"},
                                {"url": f"{host_base}/dl/novox", "name": "Built_Stay_(no_vocals).wav"},
                                {"url": f"{host_base}/dl/guitar", "name": "Built_Stay_(guitar).wav"},
                                {"url": f"{host_base}/dl/drums", "name": "Built_Stay_(drums).wav"},
                            ]
                        },
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/api/get?hash=HASH_ZIP"):
                    body = json.dumps({
                        "status": "done",
                        "data": {"link": f"{host_base}/dl/bundle.zip"},
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/dl/vocals":
                    attempt_counter["vocals_hits"] += 1
                    # Simulate a transient 503 failure on attempt 1 to prove retry recovery works!
                    if attempt_counter["vocals_hits"] == 1:
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b"Transient CDN error")
                        return
                    payload = b"RIFF" + b"A" * 2048
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path in ("/dl/novox", "/dl/guitar", "/dl/drums"):
                    payload = b"RIFF" + b"X" * 2048
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path == "/dl/bundle.zip":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), _MockMVSepHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            mock_api = f"http://127.0.0.1:{srv.server_port}/api/get"

            # Test A: Individual files + simulated 503 retry + Windows illegal chars + keep ONLY vocals & guitar
            ws_a = os.path.join(tmp_dir, "Built_To_Stay_Stems")
            un_a = os.path.join(tmp_dir, "Built_To_Stay_Stems_Unused_Passes")
            res_a = download_mvsep_job_stems(
                job_hash="HASH_FILES",
                song_workspace_dir=ws_a,
                unused_root_dir=un_a,
                pass_id="pass_6stem_sw",
                keep_stems=["vocals", "guitar"],
                temp_feed_drums_only=True,
                api_get_url=mock_api,
                max_retries=3,
            )
            assert res_a["ok"] is True
            assert attempt_counter["vocals_hits"] == 2, "Expected 1 retry after simulated 503!"
            assert len(res_a["kept"]) == 2, f"Expected strictly 2 kept stems, got {res_a['kept']}"
            assert len(res_a["archived"]) == 2, f"Expected 2 archived stems, got {res_a['archived']}"
            assert res_a["isolated_drums"] and os.path.isfile(res_a["isolated_drums"])
            assert not any(f.endswith(".part") for f in os.listdir(ws_a)), "Stale .part file left behind!"
            print("[SUCCESS] Test A Passed (503 retry recovery, filename sanitize, atomic swap, exact 2-stem filter).")

            # Test B: ZIP link archive + keep ONLY bass
            ws_b = os.path.join(tmp_dir, "ZipSong_Stems")
            un_b = os.path.join(tmp_dir, "ZipSong_Stems_Unused_Passes")
            res_b = download_mvsep_job_stems(
                job_hash="HASH_ZIP",
                song_workspace_dir=ws_b,
                unused_root_dir=un_b,
                pass_id="pass_zip",
                keep_stems=["bass"],
                api_get_url=mock_api,
                max_retries=2,
            )
            assert res_b["ok"] is True
            assert len(res_b["kept"]) == 1 and "bass" in os.path.basename(res_b["kept"][0]).lower()
            assert len(res_b["archived"]) == 2
            print("[SUCCESS] Test B Passed (ZIP archive extraction + single-stem 'bass' filter).")
        finally:
            srv.shutdown()

    print("\n[SUCCESS] ALL FUNCTION 3 TESTS PASSED! Ready for Step 4 (Wire Individual Stem Picker into HMS v1.4 Web-DAW).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Free-Tier Individual Stem Picker & MVSep Downloader")
    parser.add_argument("--recover-hash", type=str, default="", help="Recover & download stems from an existing MVSep job hash")
    parser.add_argument("--out", type=str, default="", help="Destination <Song_Name>_Stems folder for --recover-hash")
    parser.add_argument("--stems", type=str, default="", help="Comma-separated stems to keep (e.g. vocals,guitar); omit for all")
    args = parser.parse_args()

    try:
        if args.recover_hash:
            out_dir = os.path.abspath(args.out or os.path.join(os.getcwd(), f"Recovered_{args.recover_hash}_Stems"))
            unused_dir = f"{out_dir}_Unused_Passes"
            keep = [s.strip().lower() for s in args.stems.split(",") if s.strip()] if args.stems else None
            r = download_mvsep_job_stems(
                job_hash=args.recover_hash,
                song_workspace_dir=out_dir,
                unused_root_dir=unused_dir,
                keep_stems=keep,
            )
            sys.exit(0 if r["ok"] else 1)
        else:
            _run_isolated_self_tests()
    except Exception:
        print("[ERROR] Verification failed:")
        print(traceback.format_exc())
        sys.exit(1)