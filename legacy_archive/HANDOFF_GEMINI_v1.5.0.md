# Gemini Handoff — HMS Unified Studio Suite v1.5.0

**Prepared:** 2026-12-04  
**Repository:** `bizmarke75/hms-stem-cleaner`  
**Product/source baseline:** `e3d3bc7` (merge of the refreshed v1.5.0 package/docs in PR #9)  
**Release:** [HMS Unified Studio Suite v1.5.0](https://github.com/bizmarke75/hms-stem-cleaner/releases/tag/v1.5.0)

## Current status

The Track 1–3 source updates, documentation, and refreshed Windows packages are on the `v1.5.0` release. The source and installer metadata consistently identify the product as **1.5.0**. The packaged app is a folder-based PyInstaller `--onedir` application: launch `HMS_Studio_Suite.exe` from its complete folder and do not distribute the EXE alone.

The existing v1.5.0 release assets were replaced with builds from current source on 2026-12-04:

| Asset | Size | SHA-256 |
| --- | ---: | --- |
| `HMS_Studio_Suite_v1.5.0_Setup.exe` | 47,815,121 bytes | `9dc28517d20517d7ffe5bb9cc50d315c3b2d65a5b811245adbac5ec5ca595617` |
| `HMS_Studio_Suite_v1.5.0_Portable.zip` | 71,193,114 bytes | `f57eae59e7af4548384244ec8d2ca95e27b0753a89808d35a382710ed43848bc` |

These are Windows x64 builds. Optional TDR Nova, MJUCjr, and CHOWTapeModel VST3 plugins are not bundled. MVSep and optional Gemini features require the user's own API credentials.

## What is in v1.5.0

- **Track 1:** voice-activated music ducking, Sub-Bass Mono/Weight, and a 4x oversampled true-peak limiter in the master-render path.
- **Track 2:** adaptive vocal rider and a 5.5–8.5 kHz vocal-bus de-esser with adjustable controls.
- **Track 3:** per-stem mute/solo, gain, pan, width, HPF, and LPF; linked local Mix Presets; sample-aligned RAW-minus-CLEAN null-diff audition.
- **A/B and telemetry:** separate A/B audio slots; telemetry begins with no reference, supports setting A as baseline, compares B against A, and resets the baseline when A changes.
- **Recipes and bridge:** multi-pass recipes persist mix and Track 1/2 render settings; the WebView2 bridge exposes stem discovery and linked preset operations.
- **MVSep:** verified Free-Tier `add_opt2` metadata support; no unverified model IDs were enabled.
- **Packaging/logging:** PyInstaller `--console` keeps startup and processing logs visible. The browser A/B DSP remains a lightweight preview, not the backend cleanup/mastering chain.

Recent merge history: PR #7 contains Track 3 and telemetry (`53eb915`); PRs #8 and #9 refresh the documentation and package notes. PR #9 merged as `e3d3bc7`.

## How the Windows packages were built

Use Python 3.12 in a clean virtual environment. The first attempt used a globally populated Python environment and pulled in unrelated Torch/TensorFlow packages, creating an oversized 2.1 GB bundle; do not use that output. The isolated environment below produced a 174,713,850-byte onedir folder (2,192 files) and the published package sizes above.

```powershell
py -3.12 -m venv .venv-packaging
.\.venv-packaging\Scripts\python.exe -m pip install --upgrade pip
.\.venv-packaging\Scripts\python.exe -m pip install -r requirements.txt
.\.venv-packaging\Scripts\python.exe .\fix_v1_4_html_and_rebuild.py
.\dist\HMS_Studio_Suite\HMS_Studio_Suite.exe --test-bridge
.\.venv-packaging\Scripts\python.exe .\build_v1_4_windows_installer.py
```

The PyInstaller script validates the current v1.5 HTML and builds with `--onedir --console`. The installer builder verifies the bundle and HTML, emits Inno Setup metadata for version 1.5.0, backs up an existing installer, then compiles through Inno Setup 6.7.3. The portable ZIP must include the complete `dist\HMS_Studio_Suite` folder, including `_internal`; it was checked for the EXE and current HTML before publication.

To replace assets on the existing GitHub release after both builds are verified:

```powershell
gh release upload v1.5.0 --repo bizmarke75/hms-stem-cleaner `
  .\installer_out\HMS_Studio_Suite_v1.5.0_Setup.exe `
  .\installer_out\HMS_Studio_Suite_v1.5.0_Portable.zip --clobber
```

Update the release notes after replacing assets so they accurately name the included source features, package format, required credentials, and known validation gaps. Do not upload a one-file EXE under the current `--onedir` build configuration.

## Verification completed

- `python -m unittest test_track3_micro_console.py` — all 6 tests passed under both the preinstalled Python and isolated Python 3.12 environment.
- Packaged `HMS_Studio_Suite.exe --test-bridge` — passed; the frozen app resolved its bundled current UI, runtime directories, bridge modules, telemetry hooks, and MVSep Free-Tier checks.
- Installer compiled successfully and embeds `1.5.0` application/version metadata.
- Portable archive verified to contain both `HMS_Studio_Suite.exe` and the current Web-DAW HTML.
- The refreshed artifacts were uploaded to the existing GitHub release and the release notes were updated.

## Remaining validation gaps

- Test the installer on a clean Windows machine and verify upgrade/uninstall behavior.
- Listen to real vocal material and sign off the DSP results; current automated processing tests use synthetic fixtures.
- The A/B browser preview does not run backend Track 1/2 processing. Render a master with the desired settings before comparing it with the source.
- The published `--console` behavior is included in the refreshed app, but the end-user GUI workflow has not been manually exercised on a clean machine.

## Starting the next track or upgrade

Before making changes, read `README.md`, `CHANGELOG.md`, `HANDOFF_COPILOT_v1.5.0.md`, and the recent Track 3/telemetry changes in `hms_wav_telemetry.py`, `hms_mix_json_manager.py`, `hms_stem_cleaner_app.py`, `hms_web_daw_launcher.py`, and `337_west_hms_unified_studio_web_daw_v1.4.html`. Keep the existing WebView2/Python architecture unless a concrete requirement calls for a change.

Define the next track's user-visible behavior first, preserve backward-compatible recipe and mix JSON loading, add focused tests for new behavior, run the relevant source tests and packaged bridge smoke test, then update the changelog and handoff. If creating a new release, choose and consistently update its version in the launcher, installer metadata, UI, documentation, and release asset names; do not assume future features belong in 1.5.0. Keep API keys and user audio out of the repository and handoff.
