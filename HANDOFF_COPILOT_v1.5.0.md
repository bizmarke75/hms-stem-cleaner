# HMS Unified Studio Suite — Copilot Handoff (v1.5.0)

## Release status
The v1.5.0 Track 1–3 implementation, refreshed Windows installer/portable ZIP, and documentation are published. The assets include the latest Track 3, A/B telemetry, and `--console` changes. Automated DSP, render, preset, bridge, and UI checks pass; clean-machine install testing and real-vocal listening sign-off remain outstanding.

Latest merge: `4c89684` (PR #7). The branch is synchronized with `main`; no CI checks are configured.

## Delivered
- **Track 1:** voice-activated music ducking, Sub-Bass Mono/Weight, and 4x oversampled true-peak limiting in the master render path.
- **Track 2:** adaptive vocal rider and 5.5–8.5 kHz de-esser applied to the vocal bus during master rendering, with user controls for rider range and maximum de-esser reduction.
- **Track 3:** per-stem mute/solo, gain, pan, width, HPF, and LPF controls; linked local Mix Presets; and sample-locked RAW-minus-CLEAN null-diff audition.
- **Web-DAW:** A/B file slots, persisted mix and Track 1/2 settings in multi-pass recipes, and telemetry that starts with no reference, uses A as the explicit baseline, compares B against A, and resets when A changes.
- **Bridge and processing:** forwards render settings and recipe/preset operations; packaged builds use a visible console for startup and processing logs.
- **MVSep:** verified Free-Tier metadata support for `add_opt2`; no unverified model IDs are enabled.
- **Packaging:** The deliverable is a folder-based PyInstaller `--onedir` app, not a single-file executable; distribute the entire portable folder/ZIP or use the installer.

## Verification
- `python hms_stem_cleaner_app.py --self-test-track2`
- `python hms_dsp_v15_core.py --self-test`
- `python test_v15_track1_render.py --self-test`
- `python hms_web_daw_launcher.py --test-bridge` (including recipe mix-settings persistence)
- `python hms_mix_json_manager.py`
- `python -m unittest test_track3_micro_console.py`
- Inline JavaScript parsing and focused reset, preset hydration, payload, and A/B switching checks.

## Known validation gap
The browser A/B player does not run the backend Track 2 vocal effects. Render/glue a master with Track 2 enabled, load it into one audition slot, and compare it with the source. Automated Track 2 tests use synthetic fixtures; audition real vocal material before public release.

## Compatibility note
The Web-DAW asset keeps the historical `337_west_hms_unified_studio_web_daw_v1.4.html` filename because runtime and installer paths still reference it. The product version and installer metadata are 1.5.0.
