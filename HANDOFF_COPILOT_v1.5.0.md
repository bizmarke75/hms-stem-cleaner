# HMS Unified Studio Suite — GitHub Copilot Handoff (v1.5.0)

## 1. Repository & Environment
- Local Repo: C:\github\projects\hms-stem-cleaner (branch: main, GitHub: bizmarke75/hms-stem-cleaner)
- Core Files: hms_web_daw_launcher.py, hms_stem_cleaner_app.py, 337_west_hms_unified_studio_web_daw_v1.4.html
- Backup Vault: C:\github\projects\_HMS_Offline_Backups

## 2. Completed & Verified (v1.5.0 Track 1)
- Sub-Bass Mono/Weight DSP (scipy_lr4_sosfiltfilt, 145.0 Hz, +1.1 dB; phase corr 0.9774 -> 1.0).
- 4x Oversampled True-Peak Limiter (scipy_resample_poly, -0.5 dBTP ceiling; verified -0.53 dBTP).
- Fixed STUDIO_DEFAULTS hmsReadNum ReferenceError; restored native Group B rotary dials (4-9), cleaning buttons, and Python bridge.
- Patched buildCurrentMixPayload() so master_ceiling_db, v15_sub_xover_hz, and v15_sub_weight_db pass live inside vst_overrides on glue_only runs.

## 3. Next Milestone: v1.5.0 Track 2
- Vocal Bus De-Esser (5.5-8.5 kHz) before master glue.
- Dynamic Vocal Rider before master glue to balance quiet verses vs. loud choruses.
- Wire Track 2 controls into Web-DAW UI and buildCurrentMixPayload().vst_overrides.

## 4. Engineering Rules
- Modular function-by-function Python with --self-test / dry-run verification before apply.
- Atomic writes (.tmp + os.replace) and pre-edit backups to C:\github\projects\_HMS_Offline_Backups.
- Never touch C:\audio stems/masters, _HMS_Rollback_Vault, or _HMS_Offline_Backups.
