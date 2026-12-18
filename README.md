# HMS Unified Studio Suite (`v1.8.0`)
**By 337 West Productions** | Automated MVSep Cloud Stem Splitting, Headless 64-Bit VST3 Stem Cleanup & 24-Bit Master Mixdown

> **PROVIDED STRICTLY "AS-IS" (MIT LICENSE — NO WARRANTY OR SUPPORT)**  
> This studio utility is shared openly for fellow Suno, MVSep, and AI-assisted music creators. Always keep backups of your raw `.wav` stems.

---

## About
HMS Unified Studio Suite is a Windows desktop audio workflow by 337 West Productions for turning AI-generated or other multitrack songs into organized, cleaned, and mix-ready audio. It combines MVSep cloud stem separation, local Python/Pedalboard and optional VST3 processing, bus and master rendering, A/B auditioning, and WAV telemetry in one WebView2 interface. The project is provided under the MIT License and is offered as-is, without warranty or support.

The application does not replace a full DAW: its browser A/B audition DSP is a lightweight preview, while cleanup and mastering happen in the Python audio engine. MVSep and optional Gemini features require the user's own API credentials and internet access.

## What This Suite Does
1. **Splits full songs into stems** directly inside the unified Web-DAW Stem Separation Console via MVSep Cloud (Free-Tier Safe sequential passes), the **HMS_Audio Colab Drive Bridge (T4 GPU)** watch folder (`G:\My Drive\HMS_Audio` -> atomic local `C:\` handoff), or optional local offline `audio-separator` fallback, with shared `active_song_dir` syncing.
2. **Cleans and mixes stems** with optional TDR Nova, MJUCjr, and CHOWTapeModel VST3 plug-ins plus native Pedalboard DSP fallbacks. Per-stem controls include mute, solo, gain, pan, width, HPF, and LPF.
3. **Renders Vocals, Rhythm, and Music buses** with adaptive vocal riding, de-essing, Sub-Bass Mono/Weight, optional in-memory **Auto-Target LUFS** (with one-click **Match Slot A LUFS**), and 4x true-peak limiting, then exports 24-bit WAV, 24-bit FLAC, or 320 kbps MP3 masters.
4. **Masters multi-song EPs in batch** with matched ITU-R BS.1770-4 integrated loudness (LUFS), 4x True-Peak limiting, multi-format Pedalboard export, and an atomic `EP_BATCH_MANIFEST.json`.
5. **Auditions and checks results** with A/B file slots, sample-aligned RAW-minus-CLEAN null-diff audition, stereo waveform monitoring, and telemetry that can use slot A as the baseline for comparison against B.
6. **Analyzes, coaches, transcribes, and QCs tracks with the Free-Tier Gemini 4 Studio Suite** (`google-genai` Interactions & Decisions APIs): live multimodal Mix Advisor & Suno v6 Tag Architect with 1-click **Apply Suggested Mix Levers**, stateful multi-turn Mix Coach (`previous_interaction_id`), synced **Fast (`gemini-3.5-flash-lite`) / Deep (`gemini-4-hydrogen`)** selector across Tab 1 & Tab 3, **Vocal Stem Lyric & Timing Extractor** (`gemini-transcribe-1` → `.lrc`, `.srt`, and REAPER Regions `.csv`), and **Automated Master & EP Batch QC Gate** (`gemini-decision-2`, 0 output tokens, `PASS`/`REVIEW`/`FAIL` badges + `EP_BATCH_MANIFEST.json` enrichment).

---

## Quick Start (Any Skill Level)

### Option A: Windows Installer (Recommended — No Python Required)
1. Download **`HMS_Studio_Suite_v1.8.0_Setup.exe`** from [GitHub Releases](https://github.com/bizmarke75/hms-stem-cleaner/releases/tag/v1.8.0) and run it.
2. Approve the Administrator prompt to install into `C:\Program Files\HMS Studio Suite` (or pick any drive/folder during setup).
3. *(Optional, Recommended)* Install the 3 free 64-bit `.vst3` plugins into `C:\Program Files\Common Files\VST3`:
   - **TDR Nova** (Dynamic EQ)
   - **Klanghelm MJUCjr** (Variable-Mu Vocal Compressor)
   - **CHOWTapeModel** (Analog Tape Saturation)
4. Launch **HMS Unified Studio Suite** from your Desktop or Start Menu.
**Package format:** HMS is built as a PyInstaller `--onedir` application, not a single-file EXE. Run `HMS_Studio_Suite.exe` from its complete application folder; do not copy the EXE by itself. The v1.8.0 release includes the Free-Tier Gemini 4 Studio Suite (Live Mix Advisor & Stateful Mix Coach, Vocal Stem Lyric & Timing Extractor, Automated Master & EP Batch QC Gate, synced Fast/Deep selector across Tab 1 & Tab 3, and Chrome REST Browse picker fallback), Track 5 (HMS_Audio Colab Drive Bridge T4 GPU integration + in-memory Auto-Target LUFS with Match Slot A LUFS), the `BUG-v160-001` read-only Program Files fix, Track 4 (Unified Stem Engine, EP Batch Mastering, optional offline `audio-separator` fallback, and canonical `:8765` server consolidation), Track 3, A/B telemetry, and visible-console logging.

### Option B: Run From Source (Python 3.11+ on Windows)
```powershell
pip install -r requirements.txt
python.exe hms_web_daw_launcher.py          # Current v1.8.0 WebView2 desktop UI
python.exe launch_chrome_web_daw.py         # Same canonical v1.8.0 UI in Chrome via :8765
```
Both launchers now serve the single canonical `337_west_hms_unified_studio_web_daw_v1.4.html` UI and share the unified `:8765` REST/bridge backend.

### Build the Portable App and Installer
The portable build is a folder-based **PyInstaller `--onedir`** app; distribute the entire `dist\HMS_Studio_Suite` folder (or zip it), not only the `.exe`. To build both artifacts on Windows:
```powershell
py -3.12 -m venv .venv-packaging
.\.venv-packaging\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python .\fix_v1_4_html_and_rebuild.py
winget install JRSoftware.InnoSetup
python .\build_v1_4_windows_installer.py
```
The portable bundle and installer are written under `dist\` and `installer_out\HMS_Studio_Suite_v1.8.0_Setup.exe`. If that exact installer already exists, the builder preserves a timestamped backup in `installer_out\backups` before replacing it. The build scripts use their own repository location, so they can be run from any checkout.

To watch logs from the portable build in PowerShell, run `& ".\dist\HMS_Studio_Suite\HMS_Studio_Suite.exe"` from the repository root. The current WebView2 UI also keeps its own in-app log console.

---

## Workflow Inside the v1.8.0 Web-DAW
1. **Enter API Keys Once (Top API Vault):** Save your **MVSep API Token** (for cloud splitting) and optional **Gemini API Key** (for Cloud AI listening). Keys are stored outside the repo in `~/.mvsep_hms_config.json`.
2. **Split or Load Stems:**
   - **From a Full Song:** Use **Step 1: MVSep Cloud Stem Splitter**. Leave **Free-Tier Safe Mode** checked on a Registered Free account to block Premium Ensemble models & 24/32-bit formats and run the Multi-Pass Recipe strictly 1 job at a time. Generated `.hms_recipe.json` files also store the current mix and Track 1/2 settings; loading a recipe restores them for a later master render, not for MVSep separation.
   - **From Existing Stems:** Place one song's raw `.wav` stems in a dedicated folder named after the song and select it with **Browse**. Optionally run **0. AI Auto-Tune** to generate starting mix settings, then run **2. Full Live Clean + Master**.
3. **Set the mix and render:**
   - In the mixer, adjust Group A (**Vocals**, **Rhythm**, **Music**), Track 2 controls **10 Vocal De-Esser** and **11 Dynamic Vocal Rider**, and the dedicated **Sub-Bass Mono & Weight** sliders.
   - Track 2 runs automatically on the vocal bus during master rendering. The de-esser knob sets maximum attenuation (0–12 dB; default 4 dB); the rider knob sets its automatic adjustment range (0–9 dB; default ±4 dB). Set either to zero to disable it.
   - Click **3. Glue Buses & Render Master Only** to update the 24-bit master without re-cleaning stems. Save/load settings with the mix JSON controls.
   - Switch **Mix Style Mode** to **Acoustic / Dynamic Rock** to preserve centered acoustic guitars and solos, or **Heavy Metal / Industrial** for stronger Mid/Side vocal-pocket carving.
4. **Compare audio files:** Load separate files into **A** and **B**, then switch the **AUDITION A/B** selector. Switching preserves the playback position when possible. **PROCESS: BYPASS/DSP** is a separate, lightweight browser gain/music-pocket preview; it is not the backend render and does not apply the full cleanup/mastering chain.
5. **Compare telemetry accurately:** In the Telemetry tab, load A and click **Use A as Baseline**, then load B and click **Compare B to A**. The baseline starts at zero/no reference, resets when A changes, and can be cleared with **Reset Baseline**. Full tempo/spectral analysis requires the Python bridge; browser quick-scan marks unavailable metrics instead of substituting another song's values.
6. **Use the Free-Tier Gemini 4 Studio Tools (Tab 1 & Tab 3):**
   - Switch between **Fast (`gemini-3.5-flash-lite`)** and **Deep (`gemini-4-hydrogen`)** on Tab 1 (`GEMINI TUNE WAV`) or Tab 3 (`AI MIX & SUNO v6 ADVISOR`); both dropdowns stay synced.
   - Click **Generate AI Mix Report & Suno v6 Style Tags** to inspect live mix diagnostics and apply studio-clamped recommendations in 1 click via **Apply Suggested Mix Levers**, or ask follow-up questions in the **Stateful Mix Coach**.
   - Click **Extract Synced Lyrics** to transcribe the isolated `Vocals` stem (`gemini-transcribe-1`) into `.lrc`, `.srt`, and REAPER Regions `.csv`.
   - Click **Run Master QC Gate** (`gemini-decision-2`, single track or full EP batch folder) to get `PASS`/`REVIEW`/`FAIL` badges and auto-enrich `EP_BATCH_MANIFEST.json`.

> **Audition note:** The local A/B player does not run backend Track 1/2 processing. Render or glue a master with the desired settings, load that output into one A/B slot, and compare it with the source.

---

## Core v1.8.0 Repository Layout
- `337_west_hms_unified_studio_web_daw_v1.4.html` — Canonical v1.8.0 Web-DAW UI with Free-Tier Gemini 4 Studio Suite (Live Mix Advisor & Stateful Coach, Vocal Lyric Extractor, Master & EP QC Gate, synced Tab 1/Tab 3 Fast/Deep selector), Unified Stem Separation Console (MVSep Cloud, Colab Drive Bridge T4 GPU, Local Offline), Auto-Target LUFS + Match Slot A LUFS, EP Batch Master & Multi-Format Exporter, Track 3 per-stem controls, A/B audition/telemetry, and Track 1/2 DSP controls.
- `hms_gemini_studio.py` — Official `google-genai` Interactions API engine (`gemini-3.5-flash-lite` Fast / `gemini-4-hydrogen` Deep Free-Tier chains), multimodal audio listening, stateful `previous_interaction_id` coaching, studio-clamped lever recommendations, atomic JSON report saves, and offline local DSP fallback.
- `hms_lyric_extractor.py` — Free-Tier `gemini-transcribe-1` (`v1beta`) vocal stem lyric & word-timing extractor with lead/backing speaker diarization and atomic `.lrc`, `.srt`, REAPER Regions `.csv`, and JSON exports.
- `hms_master_qc.py` — Free-Tier `gemini-decision-2` (`v1beta` Decisions API, 0 output tokens) single-master and EP-batch QC gate with `PASS`/`REVIEW`/`FAIL` badges, local DSP fallback, and atomic `EP_BATCH_MANIFEST.json` enrichment.
- `hms_stem_engine.py` — Unified stem separation engine (`MVSepCloudProvider`, optional `LocalAudioSeparatorProvider`, `AutoFallbackSeparationProvider`), Free-Tier Safe Mode guardrails, atomic `.part` downloads, and sequential single-job runner (`hms_mvsep_multipass.py` and `hms_stem_picker_engine.py` remain thin compatibility shims).
- `hms_batch_master.py` — Multi-song EP batch mastering queue with BS.1770-4 LUFS matching, 4x True-Peak limiting, atomic WAV/FLAC/MP3 export via Pedalboard, and `EP_BATCH_MANIFEST.json`.
- `hms_web_daw_launcher.py` — Native Windows Edge WebView2 (`pywebview`) desktop launcher & shared singleton JS bridge.
- `launch_chrome_web_daw.py` — Thin Chrome/browser launcher delegating to the canonical `:8765` server in `hms_ai_api_bridge.py`.
- `hms_runtime_paths.py` — Frozen/non-portable path resolver routing writable vault, logs, presets, offline models, `runtime_ui`, and `WebView2Cache` into `%LOCALAPPDATA%\HMS Studio Suite`.
- `hms_stem_cleaner_app.py` — Headless 64-bit VST3 & Pedalboard DSP engine, atomic WAV writer, and Rollback Vault.
- `hms_gemini_tuner.py` & `hms_ai_api_bridge.py` — Gemini Interactions API on-the-fly tuner & canonical `:8765` REST/HTML/WAV-streaming server.
- `hms_mix_json_manager.py` — Per-song `<Song_Name>_MIX_SETTINGS.json` preset persistence.
- `fix_v1_4_html_and_rebuild.py` & `build_v1_4_windows_installer.py` — PyInstaller `--onedir` bundle compiler and Inno Setup 6 Admin installer builder.
- `DEV_LOG.md` — Complete engineering notebook, VST3 C++ parameter tables, and troubleshooting history.

The Web-DAW HTML filename retains its historical `v1.4` suffix for packaging/runtime compatibility; the application and installer metadata are **1.8.0**. Real-vocal Track 2/3 A/B listening sign-off passed on Signal With No Return (-16.68 LUFS / -0.31 dBFS); live Free-Tier verification passed on `gemini-3.5-flash-lite`, `gemini-4-hydrogen`, `gemini-transcribe-1`, and `gemini-decision-2` with 0 JS console errors.
