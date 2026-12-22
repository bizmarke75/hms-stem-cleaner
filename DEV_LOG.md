# HMS Stem Cleaner & Headless VST3 Master Engine — Engineering Notebook
**Owner:** Charles Pinkerton Sr. / 337 West Productions
**Last Updated:** 2026-12-21
**Current Product Version:** `v1.8.0` (+ Track 6 Master Finishing EQ, **HMS Studio v2** default UI, and Fast Re-Master RAM Cache on `main`)
**Packaging Note:** PyInstaller `--onedir` spec and Inno Setup builder target `v1.8.0` and bundle both `hms_studio_v2.html` (default) and `337_west_hms_unified_studio_web_daw_v1.4.html` (Classic v1.8 fallback) alongside `hms_gemini_studio.py`, `hms_lyric_extractor.py`, `hms_master_qc.py`, and `google.genai`. The portable app remains a folder-based PyInstaller `--onedir` build, not a single-file EXE.
**Historical Scope:** Sections 1–7 describe the original v1.0-era architecture; later sections record subsequent releases and changes.
**Local Repository Path:** `C:\github\projects\hms-stem-cleaner`
**GitHub Remote URL:** `https://github.com/bizmarke75/hms-stem-cleaner`
**Original Workspace:** `H:\suno projects` (Diagnostic clutter archived to `_archive_diagnostics\`)

---

## 1. Project Overview & Philosophy
This utility automates the sorting, de-echoing, VST3 DSP cleanup, bus gluing, and 24-bit mastering of AI-generated music stems (Suno v5.5/v6 tracks split via MVSep / BS-RoFormer / Demucs).
- **Zero-Import Single-File Design:** All layers (Atomic WAV I/O, Rollback Vault, VST3 C++ Engine, AI Telemetry Auto-Tuner, and Tkinter GUI) are consolidated into a single file (`hms_stem_cleaner_app.py`) to eliminate cross-module `ImportError` desyncs.
- **Why Headless Pedalboard over Reaper/FL Studio:** Runs 64-bit C++ VST3 plugins in memory 10x-50x faster than a DAW GUI, with zero `ReaFIR` FFT pre-ringing and exact sample-locked buffer summing.
- **Release Policy:** Shared publicly on GitHub strictly **'AS-IS' (MIT License, No Warranty/Support)**.

---

## 2. Root-Cause Troubleshooting Log (Lessons Learned)

### Issue A: Metallic Slapback Echo on 'The Wolves Were a Lie'
1. **Duplicate / Ghost Stems in `[Music]` Folder:** MVSep folders contained both 4-stem and 6-stem Demucs outputs (`4_Keyboard_CLEAN.wav` at `-56.3 dB`, `6_Woodwinds_CLEAN.wav` at `-180.0 dB`, and composite `Music_CLEAN.wav` at `-58.5 dB` alongside `Guitars_CLEAN.wav` at `-25.3 dB`). Summing them triggered multi-stem gain scaling and doubled ghost vocal reverb tails.
   - **Fix (`filter_valid_bus_stems`):** Auto-rejects any stem with RMS `< -50.0 dB` and drops generic `*_Music_CLEAN.wav` or `*_Vocals_CLEAN.wav` composites when specific stems (`Guitars`, `Lead_Vocals`) exist.
2. **Center-Channel Vocal Bleed Inside Guitars (`suppress_vocal_bleed_in_music`):** MVSep dumps leftover vocal reverb tails into the center (`Mid`) channel of the `Music`/`Guitars` stem.
   - **Fix:** Decompose `Music` into `Mid = 0.5*(L+R)` and `Side = 0.5*(L-R)`. Apply `135 Hz` HPF + `-4.0 dB @ 420 Hz` + `-3.5 dB @ 1800 Hz` strictly to `Mid`, scale `Mid * 0.75` and `Side * 1.10`, then recombine.
3. **CHOWTapeModel Playhead Comb-Filtering & Pitch Drift:** By default, `CHOWTapeModel.vst3` loads with `loss_on_off = True` (playhead gap comb filter) and `wow_flutter_on_off = True`, shifting phase between buses.
   - **Fix:** Explicitly set `wow_flutter_on_off = False` and `loss_on_off = False` on all buses.
4. **Baked-In Mono Suno Vocal Delay:** When Suno bakes a ~120ms mono slapback directly into the vocal stem, heavy compression (`MJUCjr` at `22 dB`) pulls up the `-22 dB` delay repeats between words.
   - **Fix (`analyze_and_autotune_song`):** Measure 25th-percentile active vocal tail floor (`p25_tail_db`). If `> -34.0 dB`, automatically raise `NoiseGate` threshold to `-22.0 to -32.0 dB` and lower `MJUCjr` `compress` to `11.0 dB`.

### Issue B: Git Remote HTTP 400 Error on Initial Push
- **Cause:** Running `git remote add origin` with a bracketed placeholder URL caches the invalid URL in `.git/config`.
- **Fix:** Overwrite the cached remote URL via `git remote set-url origin [https://github.com/bizmarke75/hms-stem-cleaner.git](https://github.com/bizmarke75/hms-stem-cleaner.git)`.

### Issue C: Unterminated Triple-Quoted F-String in Notebook Generator
- **Cause:** Nested triple-backtick code blocks inside a Python triple-quoted f-string (`f"""`) can clip when copied across chat/browser buffers.
- **Fix:** Construct Markdown files using a list of standard single-line strings joined with `"\n".join(lines)`.

---

## 3. Verified 64-Bit VST3 C++ Parameter Keys (Do Not Guess Names!)

### A. `CHOWTapeModel.vst3`
- **Binary Path (Unwrapped Bundle):** `C:\Program Files\Common Files\VST3\CHOWTapeModel.vst3\Contents\x86_64-win\CHOWTapeModel.vst3`
- **Verified Keys (11 Levers):**
  - `wow_flutter_on_off`: `False` (bool) — **CRITICAL: Prevents phase drift**
  - `loss_on_off`: `False` (bool) — **CRITICAL: Disables playhead gap comb filter**
  - `flutter_depth`: `0.0` (`0.0` to `1.0`)
  - `wow_depth`: `0.0` (`0.0` to `1.0`)
  - `tape_on_off`: `True` (bool)
  - `tape_drive`: `0.38` on Rhythm / `0.30` on Music / `0.25` on Master (`0.0` to `1.0`)
  - `tape_saturation`: `0.45` on Rhythm / `0.35` on Music / `0.30` on Master (`0.0` to `1.0`)
  - `tone_on_off`: `True` (bool)
  - `tone_bass`: `0.15` (`-1.0` to `1.0`)
  - `tone_treble`: `0.10` (`-1.0` to `1.0`)
  - `dry_wet`: `45.0` on Rhythm / `35.0` on Music / `25.0` on Master (`0.0` to `100.0` %)

### B. `TDR Nova.vst3`
- **Binary Path:** `C:\Program Files\Common Files\VST3\TDR Nova.vst3`
- **Verified Keys (23 Vocal Levers / 16 Music Levers / 12 Master Levers):**
  - `hp_active`: `True` (bool), `hp_frequency_hz`: `95.0` (Vocals) / `115.0` (Music) / `28.0` (Master)
  - `band_X_active`: `True` (bool, where X = 1, 2, 3, 4)
  - `band_X_frequency_hz`: float (`10.0` to `40000.0` Hz)
  - `band_X_q`: float (`0.1` to `6.0`)
  - `band_X_gain_db`: float (`-18.0` to `18.0` dB)
  - `band_X_dyn`: `'On'` (valid strings: `'Off'`, `'On'`, `'Sticky'`)
  - `band_X_threshold_db`: float (`-50.0` to `0.0` dB)
  - `band_X_ratio`: float (`0.5` to `inf`)
  - `wide_band_dyn`: `True` (bool, Master Bus glue), `wide_band_threshold_db`: `-16.0`, `wide_band_ratio`: `1.5`

### C. `MJUCjr.vst3`
- **Binary Path:** `C:\Program Files\Common Files\VST3\MJUCjr.vst3`
- **Verified Keys (3 Levers):**
  - `compress`: `22.0` for clean vocals / `11.0` for echo-heavy vocals (`0.0` to `48.0` dB)
  - `makeup`: `2.0` (`-12.0` to `36.0` dB) — **Note: No underscore!**
  - `timing`: `'fast'` (valid strings: `'fast'`, `'slow'`, `'auto'`)

---

## 4. Verified Mix Balance Slider Profiles
- **Heavy Nu-Metal / Industrial Wall (Default — Tuned on 'Sensory Bleed'):**
  - `Vocals`: `1.18` | `Rhythm`: `0.92` | `Music`: `0.76` | `Vocal Gate`: `-36.0 dB`
- **Dynamic / Acoustic Intro-Outro Rock (Tuned on 'The Wolves Were a Lie'):**
  - `Vocals`: `1.10`-`1.12` | `Rhythm`: `0.92` | `Music`: `0.82` | `Vocal Gate`: `-24.0` to `-28.0 dB`

---

## 5. Original v1.0 Single-File Architecture Map (`hms_stem_cleaner_app.py`)
1. **Layer 1A (`get_app_base_dir`):** PyInstaller-safe path resolver (`sys.frozen` check).
2. **Layer 1B (`write_wav_atomic`):** Writes to `.tmp_<PID>.wav` first, checks `> 44 bytes`, then executes atomic `os.replace()` so interrupted renders never corrupt existing `.wav` files.
3. **Layer 1C (`create_song_checkpoint` & `restore_song_checkpoint`):** Backs up raw source `.wav` stems to `_HMS_Rollback_Vault\<Song_Name>\snapshot_<Timestamp>\` before any move or DSP render.
4. **Layer 2A (`resolve_vst3_binary_path`, `set_lever_exact`, `configure_*`):** Unwraps VST3 bundle directories and binds verified C++ parameters.
5. **Layer 2B (`filter_valid_bus_stems`, `suppress_vocal_bleed_in_music`, `render_master_mixdown`, `analyze_and_autotune_song`, `execute_stem_cleanup`):** Core headless DSP & AI telemetry auto-tuning engine.
6. **Layer 3 (`HMSStudioSingleFileGUI`):** Unified Dark-Mode Tkinter GUI featuring Sliders + Buttons `0. AI AUTO-TUNE`, `1. DRY-RUN AUDIT`, `2. FULL LIVE CLEAN + MASTER`, `3. GLUE BUSES & MASTER ONLY`, and `4. ROLLBACK CHECKPOINT`.

---

## 6. Completed Roadmap & Key Maintenance Commands
- [x] **Phase 1:** Bootstrapped `C:\github\projects\hms-stem-cleaner` (`README.md`, `LICENSE`, `.gitignore`, `DEV_LOG.md`, `src_backup\`).
- [x] **Phase 2:** Flattened all modules into `hms_stem_cleaner_app.py` with atomic file writes and Rollback Vault.
- [x] **Phase 3:** Compiled standalone `dist\HMS_Stem_Cleaner.exe` via `build_standalone_exe.py`.
- [x] **Phase 4:** Committed `v1.0.0`, packaged `release_upload\HMS_Stem_Cleaner_v1.0.0_Win64_Standalone.zip`, and pushed to `[https://github.com/bizmarke75/hms-stem-cleaner](https://github.com/bizmarke75/hms-stem-cleaner)`.

### Current v1.5.0 PowerShell Commands
- **Launch the current Web-DAW:** `python.exe .\hms_web_daw_launcher.py`
- **Run the Track 2 DSP self-test:** `python.exe .\hms_stem_cleaner_app.py --self-test-track2`
- **Run the Track 1 DSP self-test:** `python.exe .\hms_dsp_v15_core.py --self-test`
- **Run the Track 1 render tests:** `python.exe .\test_v15_track1_render.py --self-test`
- **Verify the bridge:** `python.exe .\hms_web_daw_launcher.py --test-bridge`
- **Build the Windows installer:** `python.exe .\build_v1_4_windows_installer.py` (requires the build tools described in that script)

---

## 7. Quick Copy-Paste Prompt for Future AI Chat Sessions
> We are working on the HMS Unified Studio Suite v1.5.0 in the `bizmarke75/hms-stem-cleaner` repository. Read `README.md` for current setup and workflow details, and `HANDOFF_COPILOT_v1.5.0.md` for Track 1–3 implementation status and known validation gaps. Treat the early sections of `DEV_LOG.md` as historical v1.0 notes; do not assume the old single-file architecture or commands still describe the current suite.


---

# HMS Stem Cleaner & Headless VST3 Master Engine v1.1.0 (Provided As-Is)

**Release Date:** 2026-11-14  
**Studio:** 337 West Productions  
**License:** MIT (Provided strictly **AS-IS** with no warranty or technical support)

---

## What's New in v1.1.0

### 1. Mix Style Mode Switch (`Auto-Detect`, `Acoustic / Dynamic Rock`, `Heavy Metal / Industrial`)
* **Auto-Detect (Smart Telemetry):** Automatically inspects song folder keywords (`acoustic`, `solo`, `unplugged`) and measures Guitar/Music Mid-vs-Side stereo energy to select the optimal DSP profile.
* **Acoustic / Dynamic Rock Mode:** Bypasses Mid-channel center guitar carving (`suppress_vocal_bleed_in_music`) so centered acoustic guitars and centered guitar solos stay 100% intact, while setting a natural vocal balance (`Vocals=0.90`, `Rhythm=1.02`, `Music=0.98`, `MJUCjr Makeup=+0.5 dB`).
* **Heavy Metal / Industrial Mode:** Engages the full Mid/Side center vocal pocket (`350 Hz – 2.8 kHz`) and punchy bus weights for dense high-gain guitar and synth walls.

### 2. 6-Stem MVSep (`BS Roformer SW`) Synth & `Other` Stem Retention Fix
* Fixed an issue where MVSep 6-stem `other` files (synths, atmospheric pads, electronic arpeggios, and industrial outros) were tagged as generic `*_Music_CLEAN.wav` and skipped when `*_Guitars_CLEAN.wav` was present in the `[Music]` bus.
* `other` stems are now routed as dedicated `Other_Synths` stems and summed cleanly alongside `Guitars` during bus gluing and 24-bit Master Mixdown rendering.

### 3. MVSep GUI Bridge Upgrades (`mvsep_gui.py`)
* **Persistent User Config (`~/.mvsep_hms_config.json`):** Saves your MVSep API token and preferred HMS Mix Style Mode locally across restarts.
* **Lossless WAV -> FLAC Pre-Compression & 600s Socket Write Timeout:** Compresses large uncompressed `.wav` masters (>15 MB) into temporary lossless `.flac` files before upload and uses a single-float `600.0s` socket timeout so 45+ MB uploads never drop at 20 seconds on Windows SSL sockets.


---

# 337 West Studio Suite — HMS Stem Cleaner & MVSep Cloud Splitter v1.2.0 (Provided As-Is)

**Release Date:** 2026-11-17
**Studio:** 337 West Productions
**License:** MIT (Provided strictly **AS-IS** with no warranty or technical support)

---

## What's New in v1.2.0

### 1. Unified 2-Tab Dark-Mode Studio GUI (`hms_unified_studio_app.py` / `HMS_Unified_Studio.exe`)
- Combines **Tab 1: MVSep Cloud Stem Splitter** and **Tab 2: HMS 9-Slider VST3 Cleaner & Master Mixer** into a single window.
- Shared top bar persists both your **MVSep API Token** and **Gemini 2.5 Flash API Key** (`~/.mvsep_hms_config.json`) and includes a 1-click **Local REST API (`127.0.0.1:8765`)** toggle.

### 2. Expanded 9-Slider Live Mixer & C++ VST3 Bus Controls
- Exposes 5 new live VST3 and mastering sliders alongside `Vocals`, `Rhythm`, `Music`, and `Vocal Gate (dB)`:
  1. **Vocal Pocket (dB)** (`nova_music_pocket_db`): Controls `TDR Nova` 2.2 kHz center-channel carving on the `Music` bus.
  2. **Vocal Comp (MJUCjr)** (`mjuc_compress`): Adjusts tube vocal compression (`0.0` to `40.0`).
  3. **Vocal Makeup (dB)** (`mjuc_makeup`): Adds front-of-mix vocal grit and presence (`0.0` to `6.0 dB`).
  4. **Rhythm Tape Drive** (`chow_rhythm_drive`): Controls `CHOWTapeModel` analog saturation on kick, snare, and sub-bass.
  5. **Master Ceiling (dB)** (`master_ceiling_db`): Sets the final brickwall limiter ceiling (`-2.0` to `-0.1 dB`).

### 3. Automatic Per-Song Mix Settings JSON (`hms_mix_json_manager.py`)
- Every Master Mix render automatically saves `<Song_Name>_MIX_SETTINGS.json` next to `<Song_Name>_MASTER_MIX.wav`.
- Includes **`💾 Save Mix JSON`** and **`📂 Load Mix JSON`** buttons (plus automatic preset loading when selecting a song folder).

### 4. Repository Declutter & Archive Organization
- Moved all one-time diagnostic, test, and patch scripts into `_archive_diagnostics\` so the repository root contains only clean production modules.

---
## 8. v1.3 Web-DAW Frontend & PyWebView Bridge Update (2026-11-17)
- Added hms_web_daw.html (60 FPS FFT spectrum analyzer, WAV audition deck, 9-slider hardware rack, JSON preset manager).
- Added hms_web_daw_launcher.py (native Windows Edge WebView2 desktop bridge + auto-starting 127.0.0.1:8765 REST server).

---

## 9. v1.4.0 Non-Portable Windows Installer, Real-Time Stereo PCM Waveform & MVSep Free-Tier Multi-Pass (2026-11-20 14:50)
- **Non-Portable Windows Installer Pipeline (`hms_runtime_paths.py`, `fix_v1_4_html_and_rebuild.py`, `build_v1_4_windows_installer.py`):**
  - Decoupled read-only installation assets (`sys._MEIPASS` / install dir) from writable Windows user data (`%LOCALAPPDATA%\HMS Studio Suite\` for `_HMS_Rollback_Vault`, `logs`, `presets`, and `WebView2Cache` via `WEBVIEW2_USER_DATA_FOLDER`).
  - Switched compiled distribution from `--onefile` to PyInstaller `--onedir` (`dist\HMS_Studio_Suite\HMS_Studio_Suite.exe`) wrapped in Inno Setup 6 (`PrivilegesRequired=admin`, `DisableDirPage=no`, fixed AppId GUID `{A4A9CA40-FF08-4C93-BD3F-0FDF3188C53F}`).
- **Real-Time Stereo PCM Waveform & Oscilloscope Engine (v1.4.3):**
  - Added early `<head>` `AudioNode.prototype.connect` stereo `ChannelSplitter` tap clocked via a zero-gain sink plus a Pure-JS 8/16/24/32-bit PCM & `WAVE_FORMAT_EXTENSIBLE (0xFFFE)` WAV parser.
  - Renders live 60 FPS L/R oscilloscope + FFT spectrum across both the main deck and legacy left-side canvases/meters alongside a split L/R full-track click-to-seek overview and 440 Hz Test Tone.
- **MVSep Registered Free-Tier Safe Mode & Sequential Multi-Pass Runner (`hms_mvsep_multipass.py`):**
  - Enforces Registered Free Tier guardrails (blocks Premium Ensemble `sep_type` `{26, 28, 30}`, blocks 24/32-bit `output_format` `{4, 5}`, enforces 100 MB cap with lossless FLAC pre-compression, and locks concurrency to max 1 active job).
  - Stages winning stems per pass into `<Song_Name>_Stems\` and isolates duplicate stems into sibling `<Song_Name>_Stems_Unused_Passes\`.
  - Wired into `hms_web_daw_launcher.py` (using AST/runtime bridge auto-discovery + `HMSWebDawBridge` alias), `hms_ai_api_bridge.py`, and `launch_chrome_web_daw.py`.

---

## 10. v1.4.1 WebView2 Dark-Lock Fix, Native JSON Pickers & Full v1.4 Bridge Parity (2026-11-21 21:32)
- **WebView2 Stability & Canvas Fix:** Guarded `animateSpectrumAndMeters()` against 60x/sec canvas reallocation and enforced `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--disable-gpu-compositing` + `%LOCALAPPDATA%\HMS Studio Suite\WebView2Cache`.
- **Native Topmost JSON File Pickers:** Added `browse_json_file()` to `HMSWebDawBridge` and intercepted `.json` `<input type="file">` elements in `337_west_hms_unified_studio_web_daw_v1.4.html` so desktop Load JSON / Load Recipe JSON never dim or lock the WebView2 surface.
- **Full v1.4 Bridge & AI Recipe Generator:** Attached `get_keys_status`, `save_keys`, `generate_recipe`, `execute_stem_cleanup`, `start_mvsep_single_pass`, `run_single_pass`, and `run_all_passes` before `if __name__ == "__main__":`. Verified end-to-end 4-pass recipe generation and master rendering on `C.R.E.A.M. (Blues).wav`.
- **API Bridge & Docs Hygiene:** Fixed `log_callback` typo in `hms_ai_api_bridge.py`, added `CHANGELOG.md`, archived stray `.rar`/test files, and bumped installer builder to `v1.4.1`.

---

## 11. v1.5.0 Track 1 + Track 2 DSP and Web-DAW Integration (2026-12-03)
- **Track 1:** Integrated voice-activated music ducking, Sub-Bass Mono/Weight, and the 4x oversampled true-peak limiter into master rendering, including `glue_only` override forwarding.
- **Track 2:** Added an adaptive vocal rider and 5.5–8.5 kHz de-esser to the vocal bus during master rendering. The Web-DAW exposes rider range (0–9 dB, default ±4 dB) and maximum de-esser reduction (0–12 dB, default 4 dB); both effects can be disabled at zero.
- **Web-DAW controls:** Added resettable/persisted Sub-Bass sliders and independent A/B audio-file slots. The A/B selector switches files at the current playback position when possible; BYPASS/DSP is a separate preview mode. Generated multi-pass recipes now carry current mix and Track 1/2 render settings and restore them when loaded.
- **Verification:** Track 1 DSP, Track 1 Tier 2/Tier 3 render, Track 2 DSP, JSON preset round-trip, Python syntax, inline JavaScript syntax, Sub-Bass reset/import/payload, A/B switching, and `git diff --check` passed.
- **Release caveats:** Track 2 tests use synthetic fixtures; real-vocal listening remains pending. The local browser A/B player does not execute backend Track 2 DSP. Installer metadata is set to 1.5.0, but the Windows installer has not been built.

---

## 12. v1.8.0 Free-Tier Gemini 4 Studio Suite & Interactions/Decisions Migration (2026-12-18)
- **Official `google-genai` SDK Migration (`hms_gemini_studio.py`, `hms_gemini_tuner.py`, `hms_ai_api_bridge.py`):**
  - Replaced legacy raw-REST `gemini-3.8-flash:generateContent` calls across the suite with the official `google-genai` (`>=3.0.0`) Interactions API (`client.interactions.create`) and Decisions API (`client.decisions.create`).
  - Built three 100% Free-Tier-compatible studio modules:
    1. `hms_gemini_studio.py` — Live multimodal Mix Advisor, Suno v6 Tag Architect, 1-click clamped lever apply, and stateful multi-turn Mix Coach (`previous_interaction_id` with interaction-scoped `system_instruction` re-sent each turn).
    2. `hms_lyric_extractor.py` — `gemini-transcribe-1` (`v1beta`) vocal stem transcriber decoding UTF-8 byte-offset `WordInfo` annotations + speaker diarization into atomic `.lrc`, `.srt`, REAPER Regions `.csv`, and JSON exports, deleting remote Files API uploads in `finally`.
    3. `hms_master_qc.py` — `gemini-decision-2` (`v1beta`, 0 output tokens) single-master and EP-batch QC gate scoring `noul`, `choice`, and 1–5 `score` rubrics with `PASS`/`REVIEW`/`FAIL` badges and atomic `EP_BATCH_MANIFEST.json` enrichment.
- **Latency & UX Engineering Lessons Learned:**
  - Deeply nested `response_format.schema` objects with `minItems`/`maxItems` triggered 30–45s of server-side grammar compilation; switching to JSON mode (`mime_type: "application/json"`) + Python boundary clamping cut Free-Tier calls to ~2–6s on `gemini-3.5-flash-lite`.
  - `gemini-4-hydrogen` defaults to `thinking_level="high"`; passing `thinking_level="low"` and adding a two-way synced **Fast (`gemini-3.5-flash-lite`) / Deep (`gemini-4-hydrogen`)** selector across Tab 1 (`GEMINI TUNE WAV`) and Tab 3 gives instant interactive tuning with deep Gemini 4 reasoning on demand.
  - Wired `browseNativeFolder()` in Chrome mode to fall back to `POST /api/browse_folder` and `POST /api/browse_song` so native Windows Explorer pickers work identically in Chrome and PyWebView.
- **Verification:** All 6 module `--selftest` gates, `fix_v1_4_html_and_rebuild.py --selftest`, `node --check` (0 JS errors across 17 script blocks), live browser E2E checks, and live API calls across `gemini-3.5-flash-lite`, `gemini-4-hydrogen`, `gemini-transcribe-1`, and `gemini-decision-2` passed.

---

## 13. Track 6 Master Finishing EQ, HMS Studio v2 UI & Fast Re-Master RAM Cache (2026-12-21)
- **Track 6 — 5-Band Master Finishing EQ & Reference Tone Matcher (`hms_dsp_v15_core.py`, `hms_stem_cleaner_app.py`, `hms_mix_json_manager.py`, `hms_gemini_studio.py`):**
  - Added exact RBJ Audio EQ Cookbook biquad filters (`apply_master_finishing_eq`) matching browser Web Audio `BiquadFilterNode` 1-to-1 (`65 Hz` Low Shelf, `280 Hz` Mud, `2.2 kHz` Presence, `5.0 kHz` Bite, `11 kHz` Air Shelf, plus `1 kHz` Warm↔Bright Tone Tilt), wired directly before Auto-Target LUFS and the 4x True-Peak Limiter.
  - Added 6 genre presets (`flat`, `industrial_metal`, `acoustic_rock`, `dark_synth_pop`, `hiphop_sub`, `warm_vintage`) and loudness-invariant median-normalized 5-band Reference WAV EQ matching (`match_reference_wav_eq`, `POST /api/eq/match-reference`).
- **HMS Studio v2 Streamlined UI (`hms_studio_v2.html`, `hms_web_daw_launcher.py`, `hms_ai_api_bridge.py`):**
  - Made `hms_studio_v2.html` the default UI on launch (`GET /`, `/v2`) with a 1-click **Classic v1.8** switch (`--classic`, `GET /classic`).
  - Consolidated Mix Style + 5-Band EQ into one **Sound Profile**, defaulted Auto-Target LUFS ON at `-14.5 LUFS`, added 1-click **Match Reference (Slot A)** (LUFS + 5-Band EQ), and replaced ambiguous DSP/EQ bypass controls with a single **Live EQ Preview (`OFF` / `ON`)** toggle that automatically turns OFF when a rendered master loads into Slot B.
- **Fast Re-Master Pre-EQ RAM Cache (`hms_stem_cleaner_app.py`):**
  - Removed redundant `*_GLUED.wav` disk writes inside `render_master_mixdown()` and cached the summed pre-EQ master buffer in `_PRE_EQ_MASTER_CACHE` (auto-invalidated on stem mtime/size, bus weight, or pre-EQ parameter changes), cutting EQ/LUFS/Ceiling iteration time from ~84s to ~3–5s.
- **Live-Test Reliability Fixes:**
  - Configured `google-genai` client defaults to `timeout_ms=25_000` and `retry_options={"attempts": 1}` so `429`/`503` failover completes in ~3–5s instead of hanging 90–300s, and routed key verification through `GEMINI_FAST_FREE_TIER_MODELS`.
  - Fixed `hms_studio_v2.html` Master QC Gate parsing (`average_score_5`, `tracks[0].primary_fix_bus`, `tracks[0].checks`, `tracks[0].reasons`) with an inline Tab 1 scorecard (`#inline-qc-panel`).
  - Flattened `analyze_wav_lufs()` top-level keys (`lufs_integrated`, `peak_dbfs`, `bpm`, `spectral_centroid_hz`, `stereo_width_pct`, `phase_correlation`) and replaced the flat 18-WAV scan cap in `hms_gemini_tuner.py` with a per-bus cap (6 WAVs/bus) prioritizing `*_CLEAN.wav` so `Vocals/` is never skipped.
- **Verification:** **33/33** unit tests (`test_v2_studio_ui_and_fast_remaster.py`, `test_track6_master_eq.py`, `test_track5_colab_and_lufs.py`, `test_track4_stem_consolidation.py`), all `--selftest` gates, `node --check` on both HTMLs, zero-byte check, and live browser + `gemini-decision-2` QC/Telemetry checks on `Signal_lost_554_Stems_Cleaned` all passed with 0 JS console errors.
