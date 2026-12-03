# HMS Unified Studio Suite — Copilot Handoff (v1.5.0)

## Release status
Track 1 and Track 2 implementation is complete. Automated DSP, render, preset, and UI checks pass. Real-vocal listening sign-off and a packaged Windows installer are still pending.

The v1.5.0 changes are merged to `main` (merge commit `b61993e`, PR #2). The feature branch is pushed; no CI checks are configured for it.

## Delivered
- **Track 1:** voice-activated music ducking, Sub-Bass Mono/Weight, and 4x oversampled true-peak limiting in the master render path.
- **Track 2:** adaptive vocal rider and 5.5–8.5 kHz de-esser applied to the vocal bus during master rendering, with user controls for rider range and maximum de-esser reduction.
- **Web-DAW:** mix JSON and reset support for the Sub-Bass sliders; A/B file slots for comparing separate files while preserving playback position; generated multi-pass recipes also save and restore mix and Track 1/2 render settings.
- **Bridge:** forwards Track 2 and Track 1 overrides on live cleanup and `glue_only` render paths.

## Verification
- `python hms_stem_cleaner_app.py --self-test-track2`
- `python hms_dsp_v15_core.py --self-test`
- `python test_v15_track1_render.py --self-test`
- `python hms_web_daw_launcher.py --test-bridge` (including recipe mix-settings persistence)
- `python hms_mix_json_manager.py`
- Inline JavaScript parsing and focused reset, preset hydration, payload, and A/B switching checks.

## Known validation gap
The browser A/B player does not run the backend Track 2 vocal effects. Render/glue a master with Track 2 enabled, load it into one audition slot, and compare it with the source. Automated Track 2 tests use synthetic fixtures; audition real vocal material before public release.

## Compatibility note
The Web-DAW asset keeps the historical `337_west_hms_unified_studio_web_daw_v1.4.html` filename because runtime and installer paths still reference it. The product version and installer metadata are 1.5.0.
