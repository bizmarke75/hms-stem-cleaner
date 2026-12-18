# Changelog — HMS Unified Studio Suite

## [1.8.0] - 2026-12-18
### Added
- **Free-Tier Gemini 4 Studio Mix Coach & Real Tab 3 Advisor (`hms_gemini_studio.py`):** Replaced the hardcoded Tab 3 stub in `337_west_hms_unified_studio_web_daw_v1.4.html` with an official `google-genai` (`>=3.0.0`) Interactions API engine supporting multimodal 12s 16 kHz audio listening, live engineering diagnostics, Suno v6 Custom Mode style tags, 1-click **Apply Suggested Mix Levers** (clamped to HMS studio bounds), stateful multi-turn coaching via `previous_interaction_id`, atomic `<Song>_GEMINI_ADVISOR_REPORT.json` saving, and offline local DSP fallback.
- **Synced Fast / Deep Model Selector across Tab 1 & Tab 3:** Added two-way synced **Fast (`gemini-3.5-flash-lite`)** and **Deep (`gemini-4-hydrogen`)** selectors on both Tab 1 (`GEMINI TUNE WAV`) and Tab 3 (`AI MIX & SUNO v6 ADVISOR`), defaulting to Fast for snappy interactive tuning while keeping Gemini 4 Hydrogen one click away.
- **Free-Tier Vocal Stem Lyric & Timing Extractor (`hms_lyric_extractor.py`):** Added `gemini-transcribe-1` (`v1beta`, `gemini-3.5-transcribe` fallback) vocal stem transcription with UTF-8 byte-offset word timestamps, optional lead/backing speaker diarization, language hints, vocal cadence stats (WPM / active time), automatic remote Files API cleanup, and atomic `.lrc`, `.srt`, REAPER Regions `.csv`, and `_LYRICS_TIMING.json` exports (`POST /api/gemini/lyrics`).
- **Free-Tier Automated Master & EP Batch QC Gate (`hms_master_qc.py`):** Added `gemini-decision-2` (`v1beta` Decisions API, 0 output tokens, `gemini-decision-1` fallback) single-master and EP-batch QC scoring across calibrated `noul` (vocal clarity, harsh sibilance, diffusion bleed, low-end mud), `choice` (priority fix bus), and `score` (1–5 release readiness), with deterministic local DSP fallback, atomic `*_MASTER_QC_REPORT.json` saving, and automatic `EP_BATCH_MANIFEST.json` enrichment (`POST /api/gemini/qc`).

### Changed & Fixed
- **Interactions API Migration (`hms_gemini_tuner.py`, `hms_ai_api_bridge.py`):** Removed legacy raw-REST `gemini-3.8-flash:generateContent` code, migrated tuning/verification/fallback calls onto `google-genai` Interactions API with `thinking_level="low"` (and `"minimal"` on Flash-Lite), removed slow `minItems`/`maxItems` JSON grammar compilation overhead, capped deep multi-song WAV folder walks (depth 2 / max 18 WAVs), enforced atomic JSON/WAV writes, and added `--selftest` to `hms_gemini_tuner.py`.
- **Chrome Web-DAW Native Browse Picker Fix:** Updated `browseNativeFolder()` in `337_west_hms_unified_studio_web_daw_v1.4.html` to fall back to `POST /api/browse_folder` and `POST /api/browse_song` when running in Chrome outside PyWebView.
- **Packaging (`HMS_Studio_Suite.spec`, `fix_v1_4_html_and_rebuild.py`, `build_v1_4_windows_installer.py`):** Bumped product/installer metadata to `v1.8.0` (`1.8.0.0`), bundled `hms_gemini_studio.py`, `hms_lyric_extractor.py`, `hms_master_qc.py`, and `google.genai`, and validated all three new Tab 3 UI markers before build.

### Verified
- All 6 Gemini/bridge/launcher `--selftest` gates (`hms_gemini_studio`, `hms_gemini_tuner`, `hms_lyric_extractor`, `hms_master_qc`, `hms_ai_api_bridge`, `hms_web_daw_launcher`) plus packaging selftest passed.
- Live Free-Tier end-to-end verification passed on `gemini-3.5-flash-lite` (5.64s live Tab 1 `GEMINI TUNE WAV`), `gemini-4-hydrogen` (live Advisor + stateful Mix Coach), `gemini-transcribe-1`, and `gemini-decision-2` with 0 JS console errors and 0 zero-byte tracked files.

## [1.7.0] - 2026-12-11
### Added
- **Track 5A — HMS_Audio Colab Drive Bridge (T4 GPU):** Added modular Google Drive for Desktop watch-folder integration in `hms_stem_engine.py`, `hms_web_daw_launcher.py`, `hms_ai_api_bridge.py`, and the Web-DAW Stem Separation Console (`HMS_COLAB_DRIVE_BRIDGE_UI_V1`). Atomically stages audio + `<song_name>_job_request.json` into `<bridge_root>\Inbox\`, optionally opens the Colab notebook URL, polls `<bridge_root>\Stems\<song_name>_Stems\<song_name>_COLAB_SPLIT_MANIFEST.json` (`hms_colab_split_manifest_v1`) rejecting missing or zero-byte WAVs, and atomically copies verified stems to a local `C:\` workspace (never running DSP inside Google Drive) with shared `active_song_dir` syncing.
- **Track 5B — In-Memory Auto-Target LUFS:** Added `apply_auto_target_lufs()` in `hms_dsp_v15_core.py` and wired `v15_auto_lufs_enable` + `v15_target_lufs` (`-20.0` to `-10.0 LUFS`, default `-16.0`) directly before the 4x oversampled true-peak limiter in `hms_stem_cleaner_app.py` (`2. Full Live Clean` and `3. Glue Master Only`), with near-silent protection (`< -60.0 LUFS`), `schema_version: "1.5.0"` JSON persistence in `hms_mix_json_manager.py`, and Master DSP UI controls including **"Match Slot A LUFS"**.
- Added `test_track5_colab_and_lufs.py` (8 tests) verifying Phase 5A and Phase 5B end-to-end alongside all Track 3/4 tests and module `--selftest` gates.

## [1.6.1] - 2026-12-11
### Fixed
- `BUG-v160-001` (Program Files Read-Only Crash): Updated `hms_wav_telemetry.py` (`_wrapped_resolve`) to write `_hms_web_daw_telemetry_runtime.html` atomically into `%LOCALAPPDATA%\HMS Studio Suite\runtime_ui` (with automatic `%TEMP%` fallback) via `hms_runtime_paths.resolve_writable_runtime_ui_dir()` instead of next to the read-only installed HTML under `C:\Program Files\HMS Studio Suite\_internal\`.
- Hardened `hms_web_daw_launcher.py` (`resolve_v1_4_ui_html`) Downloads auto-recovery to use atomic copies into the writable `runtime_ui` directory whenever running frozen or when the install directory is read-only.
- Added `--selftest` driver to `hms_wav_telemetry.py` and read-only install regression tests in `test_track4_stem_consolidation.py` (15 tests passing).

## [1.6.0] - 2026-12-10
### Added
- **Track 4A — Unified Stem Engine & Console:** Consolidated multi-pass and individual-stem separation pipelines inside `hms_stem_engine.py` behind a pluggable `SeparationProvider` interface with atomic `.part`/fsync writes, shared singleton `HMSWebDawBridge` across PyWebView and `:8765`, thread-safe native WAV/folder/JSON pickers, bidirectional `active_song_dir` sync across Tab 1 ↔ Tab 2 ↔ Track 3, `:8765` REST fallback, Free-Tier output format selector, and live pass-plan preview.
- **Track 4B — EP Batch Mastering & Multi-Format Export:** Added `hms_batch_master.py`, `/api/batch/*` REST routes, and the Web-DAW EP Batch Exporter panel (`#hms-ep-batch-panel`) supporting multi-song queues, iterative ITU-R BS.1770-4 target LUFS matching under a 4x True-Peak ceiling, atomic 24-bit WAV / 24-bit FLAC / 320 kbps MP3 export via Pedalboard, and `EP_BATCH_MANIFEST.json`.
- **Track 4C — Optional Offline `audio-separator` Fallback:** Added `LocalAudioSeparatorProvider` and `AutoFallbackSeparationProvider` in `hms_stem_engine.py` with lazy optional import, `%LOCALAPPDATA%\HMS Studio Suite\audio_separator_models` cache path, `/api/stem/providers`, and Engine Mode selector in the Stem Separation Console.
- **Track 4D — Single Canonical UI & `:8765` Consolidation:** Consolidated canonical HTML serving (`GET /`), `/api/list_song_wavs`, and HTTP 200/206 byte-range `/api/stream_wav` into `hms_ai_api_bridge.py`; converted `launch_chrome_web_daw.py` into a thin canonical launcher; made `.bat` launchers portable (`%~dp0`); and added `--selftest` drivers across all modified modules.

### Packaging & Verification
- Updated `fix_v1_4_html_and_rebuild.py` and `build_v1_4_windows_installer.py` to bundle `hms_batch_master.py` and `hms_wav_telemetry`, validate Track 4 UI markers, and build `HMS_Studio_Suite_v1.6.0_Setup.exe`.
- Verified with 12 Track 4 consolidation tests (`test_track4_stem_consolidation.py`), 12 Track 3 tests (`test_track3_micro_console.py`), all module `--selftest` gates, Track 1/2 DSP checks, `node --check`, and zero-byte verification.

## [1.5.1] - 2026-12-08
### Fixed
- `BUG-v150-001` (PR #12): Restored Track 3 `stem_overrides` in `glue_only` by resumming individual CLEAN stems and forwarding REST/PyWebView payloads.
- `BUG-v150-002` (PR #13): Routed native JSON picker through Track 3 hydration and prevented `MIX STYLE` changes from clobbering imported faders and CHOWTape drive aliases.

## [1.5.0] - 2026-12-03
### Added
- Track 1 master processing: voice-activated music ducking, Sub-Bass Mono/Weight, and a 4x oversampled true-peak limiter.
- Track 2 vocal-bus processing: adaptive vocal rider and 5.5–8.5 kHz de-esser with adjustable controls, presets, and `glue_only` payload forwarding.
- A/B audition source slots for loading and switching between two separate audio files; Sub-Bass controls now use styled, live-updating sliders.
- Multi-pass `.hms_recipe.json` files now include current mix and Track 1/2 settings and restore them when loaded for a later master render.
- Track 3 per-stem mute/solo, gain, pan, width, HPF, and LPF controls; linked local Mix Presets; and sample-locked RAW-minus-CLEAN null-diff audition.
- Telemetry now starts with no reference and zero deltas; set A as the baseline, compare B against A, or reset the baseline. Loading a new A clears the previous reference.
- Free-Tier MVSep model metadata now includes verified `add_opt2` support without enabling unverified model IDs.

### Verified
- Track 1 DSP and Tier 2/Tier 3 render tests, Track 2 synthetic DSP test, Track 3 per-stem and null-diff tests, bridge discovery/recipe settings, and MVSep free-tier checks.

### Packaging
- Updated the Windows build scripts to use the current checkout, validate the v1.5 UI, and avoid silently substituting the legacy interface.
- The Inno Setup builder stages replacement builds, embeds v1.5.0 file metadata, and backs up an existing same-version installer before replacement. The installer and portable ZIP are published in GitHub Release `v1.5.0`.
- The refreshed Windows installer and portable ZIP include Track 3, A/B telemetry, and the visible console (`--console`) for startup and processing logs. The application remains a folder-based `--onedir` package; run the EXE from the complete folder.

### Release notes
- The browser A/B deck does not run backend Track 1/2 processing; its DSP toggle is only a lightweight gain/music-pocket preview. Compare a rendered output in the A/B deck.
- Clean-machine installer testing and real-vocal listening sign-off remain pending.

## [1.4.1] - 2026-11-22
### Added
- Collapsible panel toggles (▾ / ▸) with persistent localStorage state across the Waveform Monitor, Stereo PCM Deck, Group A/B Mixer Racks, MVSep/Multi-Pass/Recipe Cards, and Telemetry Console.
- Live **Test APIs** header verifier wired through HMSWebDawBridge and /api/verify_keys (127.0.0.1:8765).
- Topmost native Windows JSON file picker (`browse_json_file`).

### Fixed
- Upgraded Gemini models from deprecated gemini-2.5-* to the active 2026 Free-Tier chain (gemini-3.8-flash -> gemini-3.6-flash -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite) with x-goog-api-key.
- Added frontend and backend guards blocking Gemini Tune and DSP runs when Source Song Dir is empty, ., or the HMS app folder.
- Installed HMS_DOM_ORDER_GUARD_V1_4_2 and enforced persistent %LOCALAPPDATA%\HMS Studio Suite\WebView2Cache (private_mode=False) to eliminate [WinError 2] temp-folder exit warnings.
- Upgraded `build_v1_4_windows_installer.py` to `v1.4.1` with PrivilegesRequired=admin, clean _internal upgrades, and pre-build UI-fix checks.

## [1.4.0] - 2026-11-20
- Admin Windows Installer (--onedir + Inno Setup 6), Real-Time Stereo PCM Waveform Engine, and MVSep Free-Tier Safe Sequential Multi-Pass Queue.
