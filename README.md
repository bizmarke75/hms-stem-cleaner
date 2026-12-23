# HMS Unified Studio Suite (`v2.0.3`)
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
3. **Shapes and masters tracks fast** with **HMS Studio v2** (`hms_studio_v2.html`, default UI with a 1-click **Classic v1.8** switch): unified **Sound Profiles** (combining cleanup mix style + 5-band RBJ Master Finishing EQ & Warm/Bright Tone Tilt), **1-Click Match Reference (Slot A)** (matching both Target LUFS and 5-band EQ), adaptive vocal riding, de-essing, Sub-Bass Mono/Weight, in-memory **Auto-Target LUFS** (default `-14.5 LUFS` in Studio v2), a **Fast Re-Master RAM Cache** (~3–5s EQ/LUFS/Ceiling re-renders without re-reading stems or re-running VST3 glue), and 4x true-peak limiting to 24-bit WAV, 24-bit FLAC, or 320 kbps MP3 masters.
4. **Masters multi-song EPs in batch** with matched ITU-R BS.1770-4 integrated loudness (LUFS), 4x True-Peak limiting, multi-format Pedalboard export, and an atomic `EP_BATCH_MANIFEST.json`.
5. **Auditions and checks results honestly** with an A/B deck featuring a single **Live EQ Preview (`OFF` / `ON`)** toggle that **automatically turns OFF** when a freshly rendered master loads into Slot B (preventing double-EQ), sample-aligned RAW-minus-CLEAN null-diff audition, stereo waveform monitoring, and full Python WAV telemetry (Integrated LUFS, Peak, BPM, Spectral Centroid, Stereo Width, Phase Correlation).
6. **Analyzes, coaches, transcribes, and QCs tracks with the Free-Tier Gemini 4 Studio Suite** (`google-genai` Interactions & Decisions APIs with fail-fast 25s timeouts and balanced per-bus `*_CLEAN.wav` scanning): live multimodal Mix Advisor & Suno v6 Tag Architect with 1-click **Apply AI Mix & EQ**, stateful multi-turn Mix Coach (`previous_interaction_id`), synced **Fast (`gemini-3.5-flash-lite`) / Deep (`gemini-4-hydrogen`)** selector, **Vocal Stem Lyric & Timing Extractor** (`gemini-transcribe-1` → `.lrc`, `.srt`, and REAPER Regions `.csv`), and **Automated Master & EP Batch QC Gate** (`gemini-decision-2`, 0 output tokens, inline `PASS`/`REVIEW`/`FAIL` scorecards + `EP_BATCH_MANIFEST.json` enrichment).

---

## Quick Start (Any Skill Level)

### Option A: Windows Installer (Recommended — No Python Required)
1. Download **`HMS_Studio_Suite_v2.0.3_Setup.exe`** from [GitHub Releases](https://github.com/bizmarke75/hms-stem-cleaner/releases/tag/v2.0.3) and run it.
2. Approve the Administrator prompt to install into `C:\Program Files\HMS Studio Suite` (or pick any drive/folder during setup).
3. *(Optional, Recommended)* Install the 3 free 64-bit `.vst3` plugins into `C:\Program Files\Common Files\VST3`:
   - **TDR Nova** (Dynamic EQ)
   - **Klanghelm MJUCjr** (Variable-Mu Vocal Compressor)
   - **CHOWTapeModel** (Analog Tape Saturation)
4. Launch **HMS Unified Studio Suite** from your Desktop or Start Menu.
**Package format:** HMS is built as a PyInstaller `--onedir` application, not a single-file EXE. Run `HMS_Studio_Suite.exe` from its complete application folder; do not copy the EXE by itself. The v2.0.3 release ships **HMS Studio v2** (streamlined default UI with 1-click Classic v1.8 switch, native Windows Slot A/B & Telemetry file loading, reverb-safe Vocal/Rhythm gating with `-60 dB (OFF)` tail-preserve bypass, full Colab Drive Bridge 1-Pass/2-Pass + 44.1/48 kHz + 16/24/32-bit Float controls), per-song `<Song>\<Song>_stems\` + `<Song>_Cleaned\` folder layout with Colab `Done\` original WAV auto-move, sequential final-mix versioning on reglue (`_v2_MASTER_MIX.wav`, `_v3_MASTER_MIX.wav`, …), persistent session `.log` files in `%LOCALAPPDATA%\HMS Studio Suite\logs\`, **Track 6** (5-Band RBJ Master Finishing EQ, Genre Tone Presets, Live Web Audio Preview, 1-Click Match Reference Slot A), the **Fast Re-Master Pre-EQ RAM Cache** (~3–5s re-masters), the Free-Tier Gemini 4 Studio Suite, Track 5 (HMS_Audio Colab Drive Bridge T4 GPU + Auto-Target LUFS defaulting to `-14.5 LUFS`), Track 4 (Unified Stem Engine, EP Batch Mastering, offline `audio-separator` fallback, canonical `:8765` server), Track 3, and A/B telemetry.

### Option B: Run From Source (Python 3.11+ on Windows)
```powershell
pip install -r requirements.txt
.\Launch_HMS_Source.bat                     # Recommended 1-click Source Mode launcher (WebView2)
.\Launch_HMS_Source.bat --chrome            # Open the same live Studio v2 UI in Chrome (:8765)
python.exe hms_web_daw_launcher.py          # HMS Studio v2 desktop UI (default)
python.exe hms_web_daw_launcher.py --classic # Launch Classic v1.8 desktop UI directly
python.exe launch_chrome_web_daw.py         # Chrome Web-DAW via canonical :8765 server
```
Both launchers serve **HMS Studio v2** (`hms_studio_v2.html`) by default at `/` (with a 1-click **Classic v1.8** switch in the header and `/classic` route for `337_west_hms_unified_studio_web_daw_v1.4.html`) on the unified `:8765` REST/bridge backend.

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
The portable bundle and installer are written under `dist\` and `installer_out\HMS_Studio_Suite_v2.0.3_Setup.exe`. If that exact installer already exists, the builder preserves a timestamped backup in `installer_out\backups` before replacing it. The build scripts use their own repository location, so they can be run from any checkout.

To watch logs from the portable build in PowerShell, run `& ".\dist\HMS_Studio_Suite\HMS_Studio_Suite.exe"` from the repository root. The current WebView2 UI also keeps its own in-app log console.

---

## Workflow Inside HMS Studio v2 (Default UI)
1. **Enter API Keys Once (API Vault Modal):** Click **API Vault** in the top header to save your **MVSep API Token** and optional **Gemini API Key** outside the repo in `~/.mvsep_hms_config.json`.
2. **Split or Load a Song Folder:**
   - **From a Full Song (Tab 2 — Split Stems):** Use MVSep Cloud (with **Free-Tier Safe Mode** checked), the **Colab Drive Bridge**, or optional offline `audio-separator`.
   - **From Existing Stems (Tab 1 — Mix & Master):** Pick your song folder; Studio v2 automatically inspects raw/cleaned stems, hydrates `<Song>_MIX_SETTINGS.json`, and auto-loads your latest rendered master into **Slot B**.
3. **Dial Tone & Loudness in Seconds:**
   - Pick a unified **Sound Profile** (sets both cleanup mix style and the **5-Band Master Finishing EQ + Tone Tilt**), drag any band on the live **20 Hz–20 kHz RBJ EQ curve**, or ask the **AI Mix Engineer** bar (Fast `gemini-3.5-flash-lite` or Deep `gemini-4-hydrogen`).
   - Load a commercial/Suno reference WAV in **Slot A** and click **Match Reference (Slot A)** to match both **Target LUFS** and **5-Band EQ** in one click.
   - Toggle **Live EQ Preview ON** to audition your EQ moves in real time via matching Web Audio `BiquadFilterNode`s.
4. **Fast Re-Master & Honest A/B Comparison:**
   - Click **FULL CLEAN + MASTER** on raw stems, or **FAST RE-MASTER** after EQ / LUFS / Ceiling tweaks. The **Fast Re-Master RAM Cache** skips stem I/O and VST3 bus glue on subsequent passes (~3–5s), auto-loads the baked 24-bit WAV into **Slot B**, and **automatically switches Live EQ Preview OFF** so A↔B comparisons never double-EQ.
   - Expand the **Pro Mixer, VST3 Overrides & Per-Stem Console** drawer anytime you want surgical bus weights, Track 1/2/3 per-stem controls, or named local presets (or click **Classic v1.8** in the top right to jump to the classic full-rack view).
5. **QC, Lyrics & EP Batch Mastering (Tabs 1, 3 & 4):**
   - Click **MASTER QC GATE** (`gemini-decision-2`, 0 output tokens) to display inline `PASS`/`REVIEW`/`FAIL` verdicts, 1–5 readiness scores, priority fix bus, and calibrated percentages (`Vocal Clarity`, `Harsh Sibilance`, `Diffusion Bleed`, `Low-End Mud`) directly on Tab 1 and Tab 3.
   - Use **Tab 3 (AI & Lyrics)** for stateful multi-turn Mix Coaching and `gemini-transcribe-1` `.lrc` / `.srt` / REAPER `.csv` lyric exports, and **Tab 4 (EP & Telemetry)** for matched-LUFS multi-song EP mastering and full A/B WAV telemetry.

> **Audition note:** Live EQ Preview auditions the 5-band Master Finishing EQ in real time in the browser; click **FAST RE-MASTER** to bake EQ, Auto-Target LUFS, and 4x True-Peak Limiting into your 24-bit master WAV.

---

## Step-by-Step How-To: Complete Song Mastering Example

```mermaid
flowchart LR
    A["1. Full Song WAV<br/>(Suno / DAW Export)"] --> B["2. Split Stems<br/>(Tab 2: MVSep / Colab / Local)"]
    B --> C["3. Full Clean + Master<br/>(Tab 1: VST3 + Bus Glue)"]
    C --> D["4. Shape Tone & LUFS<br/>(Sound Profile / Match Slot A / AI)"]
    D --> E["5. Fast Re-Master (~3–5s)<br/>(RAM-Cached EQ + LUFS + 4x Limiter)"]
    E --> F["6. Honest A↔B & QC Gate<br/>(Auto-OFF Preview + gemini-decision-2)"]
    F --> G["7. Release / EP Export<br/>(24-bit WAV, FLAC, 320k MP3 + Lyrics)"]
```

### Example Walkthrough: Turning a Raw Suno Track Into a Clean, Balanced Master
Suppose you exported `My_Song.wav` from Suno and want clean vocals, tighter low end, and tonal balance matched to your favorite commercial reference track (`Reference_Mix.wav`):

1. **Launch HMS Studio v2:**
   - Open **HMS Unified Studio Suite** from your Start Menu / Desktop installer shortcut, or double-click **`Launch_HMS_Source.bat`** (or `.\Launch_HMS_Source.bat --chrome` for browser mode).
   - *(Optional)* Click **API Vault** (top right) once to store your **MVSep API Token** and Free-Tier **Gemini API Key**.
2. **Split Stems (Skip if you already have stems):**
   - Open **Tab 2 (`2. Split Stems`)**, browse to `My_Song.wav`, leave **Free-Tier Safe Mode** checked, and run either **MVSep Cloud**, **Colab Drive Bridge (T4 GPU)**, or **Local Offline (`audio-separator`)**.
   - When splitting finishes, HMS creates `<DestRoot>\My_Song\` (moving your original `My_Song.wav` from Colab's `Done\` box directly into it) and places the raw split stems in `<DestRoot>\My_Song\My_Song_stems\`, auto-syncing directly to **Tab 1**.
3. **Run Your First Full Clean + Master (One Time Per Song):**
   - On **Tab 1 (`1. Mix & Master`)**, confirm your song folder is selected in **Active Song Folder**.
   - Pick a starting **Sound Profile** (for example: **Heavy Metal / Industrial** or **Acoustic / Dynamic Rock**). Auto-Target LUFS defaults to **ON at `-14.5 LUFS`**.
   - Click **FULL CLEAN + MASTER**. HMS snapshots your raw stems into the Rollback Vault, cleans each bus with 64-bit VST3/Pedalboard DSP into `<DestRoot>\My_Song\My_Song_Cleaned\`, glues the 3 buses, renders `My_Song_MASTER_MIX.wav`, auto-syncs the active folder to `My_Song_Cleaned\`, and loads the master into **Slot B**.
4. **Match a Reference Track or Shape the 5-Band Master EQ:**
   - Load `Reference_Mix.wav` into **Slot A** and click **Match Reference (Slot A)** to automatically match **both Target LUFS and 5-Band EQ** in one click — *or* tweak the **Low (65 Hz) / Mud (280 Hz) / Presence (2.2 kHz) / Bite (5 kHz) / Air (11 kHz) / Tilt** sliders yourself — *or* type a goal into the **AI Mix Engineer** bar (e.g., *"clearer vocals and less 280 Hz mud"*) and click **Auto-Dial Mix → Apply AI Mix & EQ**.
   - Click **Live EQ Preview: ON** while playing **Slot B** to hear your EQ adjustments in real time.
5. **Bake Changes in ~3–5 Seconds With Fast Re-Master:**
   - Click **FAST RE-MASTER**. Because the cleaned buses are warm in the **Pre-EQ RAM Cache**, HMS skips stem disk I/O and VST3 bus glue, writes a sequentially renamed 24-bit WAV (`My_Song_v2_MASTER_MIX.wav`, `My_Song_v3_MASTER_MIX.wav`, …) in ~3–5 seconds without replacing prior masters or rewriting `*_GLUED.wav` bus files, reloads **Slot B**, and **automatically turns Live EQ Preview OFF** so switching **A ↔ B** compares the real rendered master with zero double-EQ.
6. **Verify With Master QC Gate & Telemetry:**
   - Click **MASTER QC GATE** right under the render bar to get an inline `PASS` / `REVIEW` / `FAIL` verdict, `1–5` readiness score, priority fix bus, and calibrated percentages (`Vocal Clarity`, `Harsh Sibilance`, `Diffusion Bleed`, `Low-End Mud`).
   - Need surgical per-stem tweaks (mute/solo/pan/HPF/LPF/bus weights)? Expand the **Pro Mixer, VST3 Overrides & Per-Stem Console** drawer at the bottom of Tab 1 (or click **Classic v1.8** in the header anytime).
   - Switch to **Tab 3 (`3. AI & Lyrics`)** to export synced `.lrc`, `.srt`, and REAPER `.csv` lyrics, or **Tab 4 (`4. EP & Telemetry`)** to compare full A/B metrics (`LUFS`, `Peak`, `BPM`, `Spectral Centroid`, `Stereo Width`, `Phase`) and batch-export a matched-LUFS EP to WAV/FLAC/MP3.

---

## Core Repository Layout
- `hms_studio_v2.html` — Default **HMS Studio v2** streamlined Web-DAW UI (unified Sound Profiles, 5-band RBJ Master Finishing EQ + live curve, 1-click Match Reference Slot A, honest A/B deck with auto-OFF Live EQ Preview, inline Master QC Gate scorecard, collapsible Pro Mixer/Per-Stem drawer, Split Stems, AI Coach & Lyrics, EP Batch & Telemetry, and 1-click Classic v1.8 switcher).
- `337_west_hms_unified_studio_web_daw_v1.4.html` — Classic v1.8 full-rack Web-DAW UI (accessible via header switch, `--classic`, or `GET /classic`) including Track 6 Master Finishing EQ, Free-Tier Gemini 4 Studio Suite, Unified Stem Separation Console, Auto-Target LUFS, EP Batch Exporter, and Track 1–3 controls.
- `Launch_HMS_Source.bat` — Portable Windows Source Mode launcher with WebView2 dark-lock guard, automatic Python/venv detection, and `--chrome` option.
- `hms_dsp_v15_core.py` — Core DSP module: Voice-Activated Music Ducking, Sub-Bass Mono/Weight, 4x True-Peak Limiter, ITU-R BS.1770-4 Auto-Target LUFS, **5-Band RBJ Master Finishing EQ + 6 Genre Presets**, and **Loudness-Invariant Reference EQ Matcher**.
- `hms_gemini_studio.py` — Official `google-genai` Interactions API engine (`gemini-3.5-flash-lite` Fast / `gemini-4-hydrogen` Deep Free-Tier chains, fail-fast 25s timeouts / 0 SDK retries), multimodal audio listening, stateful `previous_interaction_id` coaching, studio-clamped Mix + Master EQ recommendations, atomic JSON report saves, and offline local DSP fallback.
- `hms_lyric_extractor.py` — Free-Tier `gemini-transcribe-1` (`v1beta`) vocal stem lyric & word-timing extractor with lead/backing speaker diarization and atomic `.lrc`, `.srt`, REAPER Regions `.csv`, and JSON exports.
- `hms_master_qc.py` — Free-Tier `gemini-decision-2` (`v1beta` Decisions API, 0 output tokens) single-master and EP-batch QC gate with `PASS`/`REVIEW`/`FAIL` badges, local DSP fallback, and atomic `EP_BATCH_MANIFEST.json` enrichment.
- `hms_stem_engine.py` — Unified stem separation engine (`MVSepCloudProvider`, `ColabDriveBridge`, optional `LocalAudioSeparatorProvider`, `AutoFallbackSeparationProvider`), Free-Tier Safe Mode guardrails, atomic `.part` downloads, and sequential single-job runner.
- `hms_batch_master.py` — Multi-song EP batch mastering queue with BS.1770-4 LUFS matching, 4x True-Peak limiting, atomic WAV/FLAC/MP3 export via Pedalboard, and `EP_BATCH_MANIFEST.json`.
- `hms_web_daw_launcher.py` — Native Windows Edge WebView2 (`pywebview`) desktop launcher, v2/Classic UI router, song inspector, flattened WAV telemetry bridge, and shared singleton JS API.
- `launch_chrome_web_daw.py` — Thin Chrome/browser launcher delegating to the canonical `:8765` server in `hms_ai_api_bridge.py`.
- `hms_runtime_paths.py` — Frozen/non-portable path resolver routing writable vault, logs, presets, offline models, `runtime_ui`, and `WebView2Cache` into `%LOCALAPPDATA%\HMS Studio Suite`.
- `hms_stem_cleaner_app.py` — Headless 64-bit VST3 & Pedalboard DSP engine, in-memory **Fast Re-Master Pre-EQ RAM Cache**, atomic WAV writer, and Rollback Vault.
- `hms_gemini_tuner.py` & `hms_ai_api_bridge.py` — Balanced per-bus (`*_CLEAN.wav` priority) Gemini tuner & canonical `:8765` REST/HTML/WAV-streaming server.
- `hms_mix_json_manager.py` — Per-song `<Song_Name>_MIX_SETTINGS.json` preset persistence (including Track 6 `v19_*` Master EQ keys).
- `fix_v1_4_html_and_rebuild.py` & `build_v1_4_windows_installer.py` — PyInstaller `--onedir` bundle compiler (bundling both `hms_studio_v2.html` and Classic v1.8) and Inno Setup 6 Admin installer builder.
- `test_track6_master_eq.py` & `test_v2_studio_ui_and_fast_remaster.py` — Automated integration tests for Track 6 Master EQ, Fast Re-Master RAM cache, v2/Classic routing, telemetry flattening, and per-bus stem scanning.
- `DEV_LOG.md` & `UPDATE_STATUS_LOG.md` — Complete engineering notebook, VST3 C++ parameter tables, and live status ledger.

The Classic Web-DAW HTML filename retains its historical `v1.4` suffix for packaging/runtime compatibility; the application and installer metadata are **2.0.3** (verified via automated unit tests, all module `--selftest` gates, `node --check` on both HTMLs, GitHub Actions CI + Windows Installer build, and live browser + `gemini-decision-2` QC verification on a cleaned multitrack test song).
