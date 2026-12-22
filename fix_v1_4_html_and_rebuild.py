# Quick 1-Second Patch Test : python.exe .\fix_v1_4_html_and_rebuild.py --quick
# Clean Full --onedir Build : python.exe .\fix_v1_4_html_and_rebuild.py

import importlib.util
import os
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

HMS_REPO_DIR = str(Path(__file__).resolve().parent)
CURRENT_UI_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"
V2_UI_HTML_NAME = "hms_studio_v2.html"

# Exclude heavy optional ML/plotting runtimes (optional from-source only) so frozen
# builds stay lean (~45-60 MB) and never ship unused 500+ MB PyTorch/CUDA DLLs.
PYINSTALLER_EXCLUDED_MODULES = (
    "torch",
    "torchaudio",
    "torchvision",
    "onnxruntime",
    "audio_separator",
    "librosa",
    "numba",
    "llvmlite",
    "matplotlib",
    "PIL",
    "sympy",
    "pytest",
)


# ==============================================================================
# FUNCTION 1: VERIFY CURRENT v1.5 WEB-DAW HTML
# ==============================================================================
def resolve_and_stage_v1_5_html(repo_dir=HMS_REPO_DIR):
    """
    Validates that the current v1.5 UI and runtime path resolver are ready to package.

    Args:
        repo_dir (str): Path to the HMS Studio Suite repository root.

    Returns:
        list[str]: Verified list of absolute HTML paths to bundle via PyInstaller.
    """
    norm_repo = os.path.normpath(repo_dir)
    current_ui_path = os.path.join(norm_repo, CURRENT_UI_HTML_NAME)

    print("=" * 75)
    print(f"[RUN] Checking Web-DAW UI HTML files in: {norm_repo}")
    print("=" * 75)

    try:
        if not os.path.isfile(current_ui_path):
            print(f"[ERROR] Missing current v1.5 UI asset: {current_ui_path}")
            print("[INFO] Restore the tracked UI file; the legacy UI will not be substituted.")
            return []

        html_text = Path(current_ui_path).read_text(encoding="utf-8", errors="ignore")
        required_ui_markers = (
            "HMS_V15_SUB_BASS_UI_MARKER_CONTROLS_START",
            "function applyRecipeMixSettings",
            "v15_deesser_max_reduction_db",
            "HMS_DOM_ORDER_GUARD_V1_4_2",
            "HMS_UNIFIED_STEM_CONSOLE_V1_START",
            "HMS_COLAB_DRIVE_BRIDGE_UI_V1_START",
            "HMS_EP_BATCH_PANEL_V1_START",
            "chk-v15_auto_lufs_enable",
            "HMS_GEMINI_MIX_COACH_V1_START",
            "HMS_LYRIC_EXTRACTOR_V1_START",
            "HMS_MASTER_QC_GATE_V1_START",
            "HMS_V19_MASTER_EQ_UI_START",
            "chk-v19_master_eq_enable",
        )
        missing_markers = [marker for marker in required_ui_markers if marker not in html_text]
        if missing_markers:
            print(f"[ERROR] Current UI is missing v1.5 features: {', '.join(missing_markers)}")
            return []

        runtime_paths_file = os.path.join(norm_repo, "hms_runtime_paths.py")
        if not os.path.isfile(runtime_paths_file):
            print(f"[ERROR] Missing runtime path resolver: {runtime_paths_file}")
            return []
        with open(runtime_paths_file, "r", encoding="utf-8") as f:
            if CURRENT_UI_HTML_NAME not in f.read():
                print(f"[ERROR] Runtime path resolver does not prioritize {CURRENT_UI_HTML_NAME}.")
                return []

        print(f"[SUCCESS] Verified current v1.5 UI asset: {current_ui_path}")
        staged_htmls = [current_ui_path]
        v2_ui_path = os.path.join(norm_repo, V2_UI_HTML_NAME)
        if os.path.isfile(v2_ui_path):
            v2_text = Path(v2_ui_path).read_text(encoding="utf-8", errors="ignore")
            if "HMS_STUDIO_V2_UI_START" not in v2_text:
                print(f"[ERROR] {V2_UI_HTML_NAME} missing HMS_STUDIO_V2_UI_START marker.")
                return []
            staged_htmls.append(v2_ui_path)
            print(f"[SUCCESS] Verified Studio v2 UI asset: {v2_ui_path}")
        print(f"[SUCCESS] UI asset ready for bundling: {staged_htmls}")
        return staged_htmls

    except Exception:
        print("[ERROR] Failed validating current v1.5 Web-DAW HTML files:")
        print(traceback.format_exc())
        return []


# ==============================================================================
# FUNCTION 2: QUICK-PATCH EXISTING BUNDLE OR CLEAN v1.5 REBUILD
# ==============================================================================
def rebuild_v1_5_onedir_bundle(
    repo_dir=HMS_REPO_DIR,
    html_files=None,
    app_name="HMS_Studio_Suite",
    quick_patch_only=False,
):
    """
    Either quick-copies the current UI into an existing dist\\HMS_Studio_Suite\\_internal
    folder (--quick) or performs a clean PyInstaller --onedir v1.5 rebuild.

    Args:
        repo_dir (str): Repository root directory.
        html_files (list[str]): Staged HTML file paths returned by Function 1.
        app_name (str): Executable and output folder name.
        quick_patch_only (bool): If True, copies HTML straight into _internal without recompiling.

    Returns:
        str | None: Path to the verified dist\\HMS_Studio_Suite folder, or None on error.
    """
    norm_repo = os.path.normpath(repo_dir)
    dist_root = os.path.join(norm_repo, "dist")
    bundle_dir = os.path.join(dist_root, app_name)
    internal_dir = os.path.join(bundle_dir, "_internal")
    exe_path = os.path.join(bundle_dir, f"{app_name}.exe")
    launcher_path = os.path.join(norm_repo, "hms_web_daw_launcher.py")

    if not html_files:
        print("[ERROR] No current UI HTML asset was provided to rebuild_v1_5_onedir_bundle().")
        return None

    try:
        # Fast path: copy the current UI directly into _internal for quick verification.
        if quick_patch_only:
            print("\n" + "=" * 75)
            print(f"[RUN] Quick-Patching existing bundle folder: {internal_dir}")
            print("=" * 75)

            if not os.path.isdir(internal_dir):
                print(f"[ERROR] Existing _internal directory not found: {internal_dir}")
                print("[INFO] Run without --quick to compile the full --onedir bundle.")
                return None

            for html_src in html_files:
                dest_internal = os.path.join(internal_dir, os.path.basename(html_src))
                shutil.copy2(html_src, dest_internal)
                print(f"[SUCCESS] Copied -> {dest_internal}")

            return bundle_dir

        # Full clean PyInstaller --onedir build
        print("\n" + "=" * 75)
        print(f"[RUN] Rebuilding clean v1.5.0 PyInstaller --onedir bundle -> {bundle_dir}")
        print("=" * 75)

        if not os.path.isfile(launcher_path):
            print(f"[ERROR] Missing launcher script: {launcher_path}")
            return None

        cmd = [
            sys.executable, "-m", "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            "--console",
            "--name", app_name,
            "--distpath", dist_root,
            "--paths", norm_repo,
        ]

        # Bundle the current Web-DAW HTML into _internal (sys._MEIPASS root)
        for html_src in html_files:
            cmd.extend(["--add-data", f"{html_src};."])
            print(f"[INFO] Adding bundled UI asset: {os.path.basename(html_src)}")

        # Include all HMS backend modules and native libraries
        for mod in (
            "hms_runtime_paths",
            "hms_stem_cleaner_app",
            "hms_dsp_v15_core",
            "hms_mix_json_manager",
            "hms_gemini_tuner",
            "hms_gemini_studio",
            "hms_lyric_extractor",
            "hms_master_qc",
            "hms_ai_api_bridge",
            "hms_stem_engine",
            "hms_batch_master",
            "hms_wav_telemetry",
            "hms_mvsep_multipass",
            "hms_stem_picker_engine",
            "repair_telemetry_isolation_and_graphs_v141",
            "google.genai",
            "requests",
        ):
            cmd.extend(["--hidden-import", mod])

        for module_file in (
            "hms_stem_engine.py",
            "hms_batch_master.py",
            "hms_gemini_studio.py",
            "hms_lyric_extractor.py",
            "hms_master_qc.py",
            "repair_telemetry_isolation_and_graphs_v141.py",
        ):
            source_path = os.path.join(norm_repo, module_file)
            if not os.path.isfile(source_path):
                raise FileNotFoundError(f"Required runtime module is missing: {source_path}")
            cmd.extend(["--add-data", f"{source_path};."])
            print(f"[INFO] Bundling runtime module: {module_file}")

        # Exclude optional heavy ML/plotting packages from frozen PyInstaller bundles
        for excluded_mod in PYINSTALLER_EXCLUDED_MODULES:
            cmd.extend(["--exclude-module", excluded_mod])
        print(f"[INFO] Excluding optional ML/plotting modules: {', '.join(PYINSTALLER_EXCLUDED_MODULES)}")

        for pkg in ("webview", "pedalboard", "numpy", "google.genai"):
            cmd.extend(["--collect-all", pkg])

        if importlib.util.find_spec("soundfile") is not None:
            cmd.extend(["--collect-all", "soundfile"])

        icon_candidate = os.path.join(norm_repo, "assets", "hms.ico")
        if os.path.isfile(icon_candidate):
            cmd.extend(["--icon", icon_candidate, "--add-data", f"{icon_candidate};assets"])

        cmd.append(launcher_path)

        print("[INFO] Compiling clean --onedir bundle (~45-75 seconds)...")
        subprocess.run(cmd, cwd=norm_repo, check=True)

        # Verify the executable, current Web-DAW HTML, and lean bundle (no PyTorch bloat)
        bundled_ui = os.path.join(internal_dir, CURRENT_UI_HTML_NAME)
        if not os.path.isfile(exe_path) or not os.path.isfile(bundled_ui):
            print(f"[ERROR] Post-build verification failed! exe={os.path.isfile(exe_path)}, current_ui={os.path.isfile(bundled_ui)}")
            return None

        unexpected_ml_dirs = [
            name for name in ("torch", "onnxruntime", "llvmlite", "numba", "audio_separator")
            if os.path.exists(os.path.join(internal_dir, name))
        ]
        if unexpected_ml_dirs:
            print(f"[ERROR] Post-build lean-bundle check failed! Unexpected ML dirs in _internal: {unexpected_ml_dirs}")
            return None

        print("=" * 75)
        print("[SUCCESS] CLEAN LEAN --onedir BUNDLE VERIFIED (torch-free)!")
        print(f"          Executable : {exe_path}")
        print(f"          UI HTML    : {bundled_ui}")
        print("=" * 75)
        return bundle_dir

    except Exception:
        print("[ERROR] Failed updating/rebuilding v1.5.0 --onedir bundle:")
        print(traceback.format_exc())
        return None


def run_selftest() -> bool:
    """Validate canonical HTML staging, Track 4/5 packaging markers, and torch exclusion."""
    print("[RUN] fix_v1_4_html_and_rebuild self-test")
    try:
        staged = resolve_and_stage_v1_5_html(HMS_REPO_DIR)
        staged_names = [os.path.basename(p) for p in staged]
        assert CURRENT_UI_HTML_NAME in staged_names and V2_UI_HTML_NAME in staged_names, staged
        for req_file in (
            "hms_stem_engine.py",
            "hms_batch_master.py",
            "hms_gemini_studio.py",
            "hms_lyric_extractor.py",
            "hms_master_qc.py",
            "repair_telemetry_isolation_and_graphs_v141.py",
        ):
            full = os.path.join(HMS_REPO_DIR, req_file)
            assert os.path.isfile(full) and os.path.getsize(full) > 0, f"Missing/empty runtime module: {full}"
        for excluded in ("torch", "onnxruntime", "audio_separator", "llvmlite", "matplotlib"):
            assert excluded in PYINSTALLER_EXCLUDED_MODULES, f"Missing exclusion: {excluded}"
        print("[SUCCESS] fix_v1_4_html_and_rebuild self-test PASSED 100%.")
        return True
    except Exception:
        print("[ERROR] fix_v1_4_html_and_rebuild self-test failed:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# ISOLATED TEST DRIVER & ENTRYPOINT
# ==============================================================================
if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(0 if run_selftest() else 1)
    quick_mode = "--quick" in sys.argv
    staged = resolve_and_stage_v1_5_html(HMS_REPO_DIR)
    if not staged:
        sys.exit(1)

    bundle = rebuild_v1_5_onedir_bundle(HMS_REPO_DIR, staged, quick_patch_only=quick_mode)
    if bundle:
        print("\n[SUCCESS] Ready to launch dist\\HMS_Studio_Suite\\HMS_Studio_Suite.exe!")
        sys.exit(0)
    else:
        sys.exit(1)