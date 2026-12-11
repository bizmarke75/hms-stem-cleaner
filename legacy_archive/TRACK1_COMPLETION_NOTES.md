# Copilot Update Note — HMS Studio Suite v1.5.0 Track 1 (Completed & Verified)

## Summary
v1.5.0 Track 1 (Sub-Bass Mono/Weight + 4x Oversampled True-Peak Limiter + live Web-DAW `glue_only` pass-through) is implemented, bug-fixed, and verified end-to-end on real stems in `C:\github\projects\hms-stem-cleaner`.

## What Was Changed & Fixed

### 1. Backend DSP & `glue_only` Pass-Through
- **Files:** `hms_stem_cleaner_app.py`, `hms_web_daw_launcher.py`
- Wired **Sub-Bass Mono & Weight** (`scipy_lr4_sosfiltfilt` Linkwitz-Riley crossover, `v15_sub_xover_hz`, `v15_sub_weight_db`, `mono_blend: 1.0`) and **4x Oversampled True-Peak Limiter** (`scipy_resample_poly`, `4x`, `master_ceiling_db`) into `render_master_mixdown`.
- Patched the `glue_only` execution path on `HMSWebDawBridge.run_clean(...)` so `payload["vst_overrides"]` (`v15_sub_xover_hz`, `v15_sub_weight_db`, `master_ceiling_db`, `nova_music_pocket_db`) passes through directly into `render_master_mixdown`.
- Note: `run_clean` is attached onto `HMSWebDawBridge` at runtime via `_hms_attach_v1_4_bridge_methods`; automated tests must instantiate `HMSWebDawBridge()` after importing `hms_web_daw_launcher`.

### 2. Web-DAW UI Controls & Two Critical JS Bug Fixes
- **File:** `337_west_hms_unified_studio_web_daw_v1.4.html`
- **Added Sub-Bass UI Panel (`HMS_V15_SUB_BASS_UI_MARKER_CONTROLS`):**
  - Added `#v15-sub-xover-hz` (`60.0–250.0 Hz`, default `145.0`) and `#v15-sub-weight-db` (`-3.0 to +3.0 dB`, default `1.1`).
  - Exposed `window.hmsGetV15SubBassOverrides()`, `window.hmsAttachV15SubBassOverrides()`, and `window.hmsApplyV15SubBassPreset()`.
- **Fix #1 — Resolved Startup `ReferenceError` in `STUDIO_DEFAULTS` (Line ~1783):**
  - *Root cause:* `STUDIO_DEFAULTS` called private `hmsReadNum(...)` before it was defined or DOM inputs existed. That threw on load and aborted the main `<script>` block, which caused the bridge badge to stay stuck on `CONNECTING PYTHON BRIDGE...`, Group B (`#vst-rotary-grid`, slots 4–9) to render blank, and all 6 action buttons to stop responding.
  - *Fix:* Replaced the calls in `STUDIO_DEFAULTS` with plain numeric defaults (`v15_sub_xover_hz: 145.0, v15_sub_weight_db: 1.1`) and removed temporary fallback scripts (`HMS_GROUP_B_RENDER_GUARD`, `HMS_GROUP_B_ROTARY_DIALS`) so native `renderRotaryCards()`, `updateParam()`, `triggerAction()`, and the Python bridge handshake initialize cleanly.
- **Fix #2 — Resolved Click `ReferenceError` & Missing `vst_overrides` in `buildCurrentMixPayload()` (Lines ~2983–3005):**
  - *Root cause:* `buildCurrentMixPayload()` was still calling IIFE-scoped `hmsReadNum(...)` (throwing `ReferenceError` whenever any cleaning button called `triggerAction()`), and `master_ceiling_db`, `v15_sub_xover_hz`, and `v15_sub_weight_db` were placed at the top level of the payload instead of inside `vst_overrides`.
  - *Fix:* Removed the top-level `hmsReadNum(...)` calls and populated `master_ceiling_db`, `v15_sub_xover_hz`, and `v15_sub_weight_db` live inside `vst_overrides` using `window.hmsGetV15SubBassOverrides()`.

## Verification Results
- **Bridge `glue_only` Pass-Through (`Before the Static Takes Me`):**
  - `v15_sub_mono_stats`: `scipy_lr4_sosfiltfilt` @ `145.0 Hz`, `sub_weight_db: +1.1 dB`, phase correlation `0.9774 -> 1.0`, `low_side_reduction_db: -143.76 dB`.
  - `v15_limiter_stats`: `scipy_resample_poly` (`4x`), ceiling `-0.5 dBTP`, `+4.00 dBTP -> -0.53 dBTP` (`-0.53 dBFS`), max GR `-4.53 dB`, active `1.93%`.
  - Atomic WAV commit succeeded (`stems_recovered_MASTER_MIX.wav`, `58.95 MB`, `47.12s`).
- **Live Web-DAW UI & Audio A/B (`This Is My Obituary (Acoustic) (Remix)`):**
  - Verified Group B rotary dials (4–9), 6 cleaning buttons, and `3. GLUE MASTER (3s)` work cleanly from the UI.
  - A/B confirmed tighter centered sub-bass, cleaner chorus vocal pocket, and controlled `-0.5 dBTP` peaks without pumping.

## Guardrails for Copilot (Do Not Regress)
1. **Never call IIFE-scoped helpers (like `hmsReadNum`) inside `STUDIO_DEFAULTS` or `buildCurrentMixPayload()`.** Keep plain numbers in `STUDIO_DEFAULTS` and read live DOM inputs via `window.hmsGetV15SubBassOverrides()` inside `buildCurrentMixPayload().vst_overrides`.
2. **Keep existing UI guards intact:** Do not remove `HMS_DOM_ORDER_GUARD` or `HMS_EXCLUDE_TELEMETRY_CANVAS_GUARD` in `337_west_hms_unified_studio_web_daw_v1.4.html`.
3. **Superseded debug scripts:** `fix_group_b_rack.py` and `fix_group_b_rotary_dials.py` were temporary fallback patchers from debugging and should not be re-applied or committed.
4. **Track 2 status:** The Vocal Bus De-Esser (`5.5–8.5 kHz`) and Dynamic Vocal Rider were subsequently implemented, exposed in the Web-DAW, and verified with automated synthetic DSP tests. See `HANDOFF_COPILOT_v1.5.0.md`; real-vocal listening remains a manual release check.