# AGENTS.md — HMS Unified Studio Suite (`hms-stem-cleaner`)

You are working on **HMS Unified Studio Suite** (`bizmarke75/hms-stem-cleaner`), a Windows-first Python audio DSP, MVSep stem-splitting, and PyWebView Web-DAW studio suite. Follow every rule below strictly.

---

## 1. Architecture & Active Context

* **Core Pipeline:** Three-bus stem cleanup and mastering (**Red Rhythm Box**, **Blue Music Box**, **Green Vocal Box**) using `pedalboard` with Windows `.vst3` plugins (`CHOWTapeModel.vst3`, `MJUCjr.vst3`, `TDR Nova.vst3`, and Cockos ReaPlugs).
* **UI & Bridge:** PyWebView desktop shell + REST/JS bridge (`hms_ai_api_bridge.py`) driving **HMS Studio v2** (`hms_studio_v2.html`, default at `/` & `/v2`) with 1-click **Classic v1.8** fallback (`337_west_hms_unified_studio_web_daw_v1.4.html` via `--classic` / `/classic`).
* **Packaging:** PyInstaller `--onedir` bundles + Inno Setup Admin installer (`HMS_Studio_Suite_*_Setup.exe`), portable `.zip`, and `SHA256SUMS.txt`.
* **Current Milestone (v2.0.3):** Track 6 5-Band Master Finishing EQ + Reference Spectral Matcher (`hms_dsp_v15_core.py`), HMS Studio v2 streamlined UI (`hms_studio_v2.html`, including native Slot A/B & Telemetry file loading, Colab 1-Pass/2-Pass, 44.1/48 kHz, and 16/24/32-bit Float controls), reverb-safe Vocal/Rhythm gating with `-60 dB (OFF)` tail-preserve bypass (`hms_stem_cleaner_app.py`), per-song `<Song>\<Song>_stems\` + `<Song>_Cleaned\` layout with Colab `Done\` original WAV auto-move, sequential final-mix versioning (`_v2_MASTER_MIX.wav`) on reglue, persistent `%LOCALAPPDATA%\HMS Studio Suite\logs\` session logging, Fast Re-Master Pre-EQ RAM Cache (`hms_stem_cleaner_app.py`), and Free-Tier Gemini 4 Studio Suite (`hms_gemini_studio.py`, `hms_lyric_extractor.py`, `hms_master_qc.py`, `hms_gemini_tuner.py` on `google-genai>=3.0.0` Interactions & Decisions APIs) integrated alongside Track 4 (`hms_stem_engine.py`, `hms_batch_master.py`) and Track 5 (Colab Drive Bridge + Auto-Target LUFS) with shared `active_song_dir` syncing.
* **Platform Constraint:** Never assume Linux compatibility for VST3 loading or PyInstaller/Inno Setup builds. Always preserve Windows path handling (`pathlib.Path`).

---

## 2. Modular Python Standards & Debug-Friendly Commenting

* **Single-Responsibility Functions:** Break logic into small, pure, testable functions. Never dump multi-step DSP, file I/O, and UI state into one monolithic function.
* **Frequent, High-Signal Inline Commenting:** Comment often throughout every Python script so debugging and troubleshooting are fast and painless:
  * Begin every module with a concise top-level docstring explaining its purpose, inputs/outputs, dependencies, and CLI flags.
  * Separate major stages with clear section banners (e.g., `# === 1. CONFIG & PATHS ===`, `# === 2. DSP CORE ===`, `# === 3. CLI & SELFTEST ===`).
  * Place plain-English inline `# WHY / WHAT` comments directly above non-obvious logic, branch conditions, DSP/math formulas, regex patterns, API payloads, retry/fallback paths, and file-system mutations so a reader can trace what each step does and why it exists.
* **Explicit Type Hints & Docstrings:** Every public function must declare input/output types and a concise docstring explaining parameters, return values, and failure modes.
* **Traceable Step-by-Step Debug Logging:** Use Python's `logging` module with structured context (module name, function, target file path, key counts/settings, and full exception tracebacks via `logger.exception(...)`) at every major step start, fallback branch, and completion boundary. Never swallow exceptions with bare `except:` blocks.
* **No Silent Data Loss:** Validate file existence, non-zero byte size, required keys, and sample rate up front with actionable error messages before processing any `.wav` or `.json` file.

---

## 3. Mandatory `--selftest` Drivers

* Every new or modified Python module **must** include a `run_selftest() -> bool` function and a CLI entrypoint supporting `--selftest`:

  ```
  if __name__ == "__main__":
      import argparse, sys
      parser = argparse.ArgumentParser()
      parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
      args = parser.parse_args()
      if args.selftest:
          sys.exit(0 if run_selftest() else 1)
  ```

* **Self-Test Scope:** Use `tempfile.TemporaryDirectory()` for isolated I/O tests. Verify happy paths, edge cases (missing files, invalid paths, empty inputs), and atomic write behavior without touching real user audio or repo files.

* **Verification Gate:** Run `python <module>.py --selftest` after every edit and include the pass/fail output in your Antigravity Test Result artifact before asking for approval.

---

## 4. Atomic File Writes (Zero-Byte Protection)

* **Never** write directly to target files (`.json`, `.wav`, `.py`, ledgers, configs, or manifests) with `open(path, "w")`.
* Always write to a sibling temporary file in the same directory, `flush()` + `os.fsync()`, verify non-zero size, and commit via `os.replace(tmp_path, target_path)`.
* Clean up the temporary file in an `except` block if the write fails so partial or 0-byte files never overwrite working code or audio.

---

## 5. Safe Git & Repository Hygiene

* **Never** run `git push --force`, `git reset --hard`, or `git clean -fd` without explicit user approval.
* **Never** commit directly to `main` for multi-file refactors (e.g., Track 4). Create a descriptive feature branch (`feat/track4-stem-engine` or `fix/<issue-id>`).
* **Zero-Byte Check:** Before staging or committing, verify no tracked `.py`, `.html`, or `.json` file has been truncated to 0 bytes.
* **Keep Repo Clean:** Do not commit temporary test scripts (`test_*.py` scratch files), `.wav` renders, `__pycache__`, `build/`, `dist/`, or API keys.
* **Status Ledger:** When completing a milestone or bugfix, update the project status ledger / dev notebook (`update_dev_notebook.py`) if applicable, and summarize exact changed files and verification commands.

---

## 6. Antigravity Workflow Rules

* **Plan Before Refactoring:** For any change touching more than 2 files, present a concise implementation plan and file-impact list before editing.
* **Small, Reviewable Diffs:** Prefer incremental commits per module (e.g., backend engine first, bridge second, Web-DAW UI third) rather than one massive diff.
* **Web-DAW Verification:** When modifying `337_west_hms_unified_studio_web_daw_v1.4.html` or `hms_ai_api_bridge.py`, verify there are no JavaScript console errors and confirm bridge endpoints return valid JSON.