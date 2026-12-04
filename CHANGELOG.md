# Changelog — HMS Unified Studio Suite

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
- New Windows portable builds retain a console window (`--console`) so launcher and processing logs remain visible from the packaged EXE and command line. The currently published v1.5.0 installer/ZIP predate the Track 3, A/B telemetry, and console changes; rebuild from current source to get them.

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
