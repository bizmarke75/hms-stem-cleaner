# Build installer script : python.exe -u .\build_v1_4_windows_installer.py
# Validate .iss generation: python.exe -u .\build_v1_4_windows_installer.py --iss-only

import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

HMS_REPO_DIR = str(Path(__file__).resolve().parent)
APP_VERSION = "2.0.0"
APP_NAME = "HMS Unified Studio Suite"
APP_EXE_BASENAME = "HMS_Studio_Suite"
CURRENT_UI_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"

# Placeholder template avoids Python f-string vs Inno Setup {constant} brace collisions
INNO_SCRIPT_TEMPLATE = r"""; ==============================================================================
; HMS Unified Studio Suite v__APP_VERSION__ — Admin Windows Installer
; Generated automatically by build_v1_4_windows_installer.py
; ==============================================================================

#define MyAppName "__APP_NAME__"
#define MyAppVersion "__APP_VERSION__"
#define MyAppPublisher "337 West Productions"
#define MyAppURL "https://github.com/bizmarke75/hms-stem-cleaner"
#define MyAppExeName "__APP_EXE_NAME__"

[Setup]
; Fixed GUID ensures clean in-place upgrades without duplicate Installed Apps entries
AppId={{A4A9CA40-FF08-4C93-BD3F-0FDF3188C53F}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion=2.0.0.0
VersionInfoProductVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=HMS Unified Studio Suite Setup
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
UninstallDisplayIcon={app}\{#MyAppExeName}

; Elevate cleanly for C:\Program Files\HMS Studio Suite (prevents Access Denied & split installs)
PrivilegesRequired=admin
DefaultDirName={autopf}\HMS Studio Suite
DefaultGroupName={#MyAppName}
DisableDirPage=no
DisableProgramGroupPage=auto

; Auto-close any running instance before replacing binaries
CloseApplications=yes
CloseApplicationsFilter=*.exe

; 64-bit Windows mode & LZMA2 compression
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern

OutputDir="__OUTPUT_DIR__"
OutputBaseFilename=HMS_Studio_Suite_v__APP_VERSION___Setup
__LICENSE_LINE__
__ICON_LINE__

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Clear stale PyInstaller _internal runtime files before copying the new v2.0.0 bundle
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "__BUNDLE_DIR__\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
__EXTRA_DOC_FILES__

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
__DOC_SHORTCUTS__
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
"""


# ==============================================================================
# FUNCTION 1: VALIDATE --ONEDIR BUNDLE, UI FIX MARKERS & INNO SETUP COMPILER
# ==============================================================================
def validate_bundle_and_find_iscc(repo_dir=HMS_REPO_DIR, app_exe_basename=APP_EXE_BASENAME):
    """
    Validates that the compiled PyInstaller --onedir bundle exists, confirms the
    bundled Web-DAW HTML contains the UI layout order fix, and locates ISCC.exe.
    """
    norm_repo = os.path.normpath(repo_dir)
    bundle_dir = os.path.join(norm_repo, "dist", app_exe_basename)
    exe_path = os.path.join(bundle_dir, f"{app_exe_basename}.exe")
    internal_html = os.path.join(bundle_dir, "_internal", CURRENT_UI_HTML_NAME)
    required_runtime_files = (
        "hms_stem_engine.py",
        "hms_batch_master.py",
        "hms_gemini_studio.py",
        "hms_lyric_extractor.py",
        "hms_master_qc.py",
        "repair_telemetry_isolation_and_graphs_v141.py",
    )

    print("=" * 75)
    print(f"[RUN] Function 1: Validating v{APP_VERSION} --onedir bundle & locating ISCC.exe")
    print("=" * 75)

    try:
        if not os.path.isfile(exe_path):
            print(f"[ERROR] Missing compiled executable: {exe_path}")
            print("[INFO] Run fix_v1_4_html_and_rebuild.py first.")
            return None

        if not os.path.isfile(internal_html):
            print(f"[ERROR] Missing bundled UI HTML inside _internal: {internal_html}")
            return None
        missing_runtime_files = [
            name for name in required_runtime_files
            if not os.path.isfile(os.path.join(bundle_dir, "_internal", name))
        ]
        if missing_runtime_files:
            print(f"[ERROR] Missing required bundled runtime modules: {', '.join(missing_runtime_files)}")
            print("[INFO] Rebuild the --onedir bundle with fix_v1_4_html_and_rebuild.py.")
            return None

        html_text = Path(internal_html).read_text(encoding="utf-8", errors="ignore")
        has_ui_fix = ("HMS_DOM_ORDER_GUARD_V1_4_2" in html_text) or ("HMS_LAYOUT_ORDER_FIX_V1_4_1" in html_text)
        has_bad_prepend = "host.prepend(card);" in html_text
        has_v15_controls = (
            "HMS_V15_SUB_BASS_UI_MARKER_CONTROLS_START" in html_text
            and "function applyRecipeMixSettings" in html_text
            and "v15_deesser_max_reduction_db" in html_text
            and "HMS_UNIFIED_STEM_CONSOLE_V1_START" in html_text
            and "HMS_COLAB_DRIVE_BRIDGE_UI_V1_START" in html_text
            and "HMS_EP_BATCH_PANEL_V1_START" in html_text
            and "chk-v15_auto_lufs_enable" in html_text
            and "HMS_GEMINI_MIX_COACH_V1_START" in html_text
            and "HMS_LYRIC_EXTRACTOR_V1_START" in html_text
            and "HMS_MASTER_QC_GATE_V1_START" in html_text
        )
        if not has_ui_fix or has_bad_prepend or not has_v15_controls:
            print(
                f"[ERROR] Bundled HTML validation failed "
                f"(UIFix={has_ui_fix}, BadPrepend={has_bad_prepend}, V15Controls={has_v15_controls})!"
            )
            print("[INFO] Rebuild from the current v2.0.0 HTML using fix_v1_4_html_and_rebuild.py.")
            return None

        bloat_dirs = [
            name for name in ("torch", "onnxruntime", "llvmlite", "audio_separator")
            if os.path.exists(os.path.join(bundle_dir, "_internal", name))
        ]
        if bloat_dirs:
            print(f"[ERROR] Refusing to package bloated _internal bundle containing: {bloat_dirs}")
            print("[INFO] Rebuild lean bundle via fix_v1_4_html_and_rebuild.py first.")
            return None

        print(f"[SUCCESS] Verified --onedir EXE : {exe_path}")
        print(f"[SUCCESS] Verified UI-fixed HTML: {internal_html}")

        iscc_candidates = [
            shutil.which("ISCC"),
            shutil.which("iscc"),
            r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
            r"C:\Program Files\Inno Setup 6\ISCC.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe"),
        ]
        iscc_path = next((p for p in iscc_candidates if p and os.path.isfile(p)), None)
        if iscc_path:
            print(f"[SUCCESS] Located ISCC.exe      : {iscc_path}")
        else:
            print("[ERROR] ISCC.exe not found! Install via: winget install JRSoftware.InnoSetup")

        license_path = os.path.join(norm_repo, "LICENSE")
        icon_path = os.path.join(norm_repo, "assets", "hms.ico")
        readme_path = os.path.join(norm_repo, "README.md")
        changelog_path = os.path.join(norm_repo, "CHANGELOG.md")
        pdf_candidates = [
            os.path.join(norm_repo, "HMS_Studio_Suite_v1_4_HowTo_Guide.pdf"),
            os.path.join(norm_repo, "docs", "HMS_Studio_Suite_v1_4_HowTo_Guide.pdf"),
            str(Path.home() / "Downloads" / "HMS_Studio_Suite_v1_4_HowTo_Guide.pdf"),
        ]
        howto_pdf_path = next((p for p in pdf_candidates if os.path.isfile(p)), None)

        extra_docs = [p for p in (readme_path, changelog_path, howto_pdf_path) if p and os.path.isfile(p)]
        return {
            "bundle_dir": bundle_dir,
            "exe_path": exe_path,
            "exe_name": f"{app_exe_basename}.exe",
            "iscc_path": iscc_path,
            "license_path": license_path if os.path.isfile(license_path) else None,
            "icon_path": icon_path if os.path.isfile(icon_path) else None,
            "howto_pdf_path": howto_pdf_path,
            "extra_docs": extra_docs,
        }
    except Exception:
        print("[ERROR] Function 1 failed:")
        print(traceback.format_exc())
        return None


# ==============================================================================
# FUNCTION 2: GENERATE CLEAN ADMIN INNO SETUP (.ISS) SCRIPT
# ==============================================================================
def generate_inno_setup_script(bundle_info, repo_dir=HMS_REPO_DIR, version=APP_VERSION):
    """
    Writes installer_out\\HMS_Studio_Suite_v<version>.iss atomically using UTF-8.
    """
    norm_repo = os.path.normpath(repo_dir)
    out_dir = os.path.join(norm_repo, "installer_out")
    iss_path = os.path.join(out_dir, f"HMS_Studio_Suite_v{version}.iss")

    print("\n" + "=" * 75)
    print(f"[RUN] Function 2: Generating Admin Inno Setup script -> {iss_path}")
    print("=" * 75)

    try:
        os.makedirs(out_dir, exist_ok=True)

        license_line = f'LicenseFile="{bundle_info["license_path"]}"' if bundle_info.get("license_path") else "; No LICENSE file"
        icon_path = bundle_info.get("icon_path")
        icon_line = f'SetupIconFile="{icon_path}"' if icon_path else "; Default installer icon"

        extra_doc_lines = [
            f'Source: "{doc_path}"; DestDir: "{{app}}\\docs"; Flags: ignoreversion'
            for doc_path in bundle_info.get("extra_docs", [])
        ]
        doc_shortcut_lines = []
        if bundle_info.get("howto_pdf_path"):
            pdf_name = os.path.basename(bundle_info["howto_pdf_path"])
            doc_shortcut_lines.append(
                f'Name: "{{group}}\\HMS Studio Suite How-To Guide (PDF)"; Filename: "{{app}}\\docs\\{pdf_name}"'
            )

        iss_content = (
            INNO_SCRIPT_TEMPLATE
            .replace("__APP_NAME__", APP_NAME)
            .replace("__APP_VERSION__", version)
            .replace("__APP_EXE_NAME__", bundle_info["exe_name"])
            .replace("__OUTPUT_DIR__", out_dir)
            .replace("__BUNDLE_DIR__", bundle_info["bundle_dir"])
            .replace("__LICENSE_LINE__", license_line)
            .replace("__ICON_LINE__", icon_line)
            .replace("__EXTRA_DOC_FILES__", "\n".join(extra_doc_lines))
            .replace("__DOC_SHORTCUTS__", "\n".join(doc_shortcut_lines))
        )

        tmp_iss = f"{iss_path}.{os.getpid()}.tmp"
        try:
            with open(tmp_iss, "w", encoding="utf-8", newline="\n") as f:
                f.write(iss_content)
                f.flush()
                os.fsync(f.fileno())
            if not os.path.isfile(tmp_iss) or os.path.getsize(tmp_iss) <= 0:
                raise IOError(f"Generated .iss is 0 bytes: {tmp_iss}")
            os.replace(tmp_iss, iss_path)
        except Exception:
            if os.path.exists(tmp_iss):
                try:
                    os.remove(tmp_iss)
                except OSError:
                    pass
            raise

        print(f"[SUCCESS] Wrote Inno Setup script ({os.path.getsize(iss_path)} bytes) -> {iss_path}")
        return iss_path
    except Exception:
        print("[ERROR] Function 2 failed:")
        print(traceback.format_exc())
        return None


# ==============================================================================
# FUNCTION 3: COMPILE HMS_STUDIO_SUITE_V2.0.0_SETUP.EXE VIA ISCC.EXE
# ==============================================================================
def compile_windows_installer(iss_path, iscc_path, version=APP_VERSION):
    """
    Compiles to a staging directory, backs up an existing installer, and replaces it
    only after the new Setup.exe has been verified.
    """
    out_dir = os.path.dirname(os.path.abspath(iss_path))
    expected_setup_exe = os.path.join(out_dir, f"HMS_Studio_Suite_v{version}_Setup.exe")

    print("\n" + "=" * 75)
    print(f"[RUN] Function 3: Compiling HMS_Studio_Suite_v{version}_Setup.exe via ISCC.exe...")
    print("=" * 75)

    if not iscc_path or not os.path.isfile(iscc_path):
        print("[ERROR] Cannot compile: ISCC.exe is missing.")
        return None

    try:
        os.makedirs(out_dir, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".hms-installer-build-", dir=out_dir) as staging_dir:
            staged_setup_exe = os.path.join(staging_dir, os.path.basename(expected_setup_exe))
            print(f'[INFO] Executing: "{iscc_path}" /O"{staging_dir}" "{iss_path}"')
            subprocess.run([iscc_path, f"/O{staging_dir}", iss_path], check=True)

            if not os.path.isfile(staged_setup_exe):
                print(f"[ERROR] ISCC exited 0, but Setup.exe was not found at: {staged_setup_exe}")
                return None

            if os.path.isfile(expected_setup_exe):
                backup_dir = os.path.join(out_dir, "backups")
                os.makedirs(backup_dir, exist_ok=True)
                timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                backup_path = os.path.join(
                    backup_dir,
                    f"HMS_Studio_Suite_v{version}_Setup_{timestamp}.exe",
                )
                if os.path.exists(backup_path):
                    backup_path = os.path.join(
                        backup_dir,
                        f"HMS_Studio_Suite_v{version}_Setup_{timestamp}-{os.getpid()}.exe",
                    )
                shutil.copy2(expected_setup_exe, backup_path)
                print(f"[INFO] Backed up existing installer -> {backup_path}")

            os.replace(staged_setup_exe, expected_setup_exe)

        size_mb = round(os.path.getsize(expected_setup_exe) / (1024 * 1024), 2)
        print("=" * 75)
        print(f"[SUCCESS] WINDOWS INSTALLER COMPILED! ({size_mb} MB)")
        print(f"          Installer Path : {expected_setup_exe}")
        print("=" * 75)
        return expected_setup_exe
    except Exception:
        print("[ERROR] Function 3 failed compiling with ISCC.exe:")
        print(traceback.format_exc())
        return None


def run_selftest() -> bool:
    """Validate Track 4 bundle verification and atomic .iss generation inside a temp directory."""
    print("[RUN] build_v1_4_windows_installer self-test")
    try:
        src_html = Path(HMS_REPO_DIR) / CURRENT_UI_HTML_NAME
        assert src_html.is_file() and src_html.stat().st_size > 0
        with tempfile.TemporaryDirectory(prefix="hms_installer_selftest_") as tmp:
            fake_repo = Path(tmp)
            bundle = fake_repo / "dist" / APP_EXE_BASENAME
            internal = bundle / "_internal"
            internal.mkdir(parents=True)
            (bundle / f"{APP_EXE_BASENAME}.exe").write_bytes(b"MZ-stub")
            shutil.copy2(src_html, internal / CURRENT_UI_HTML_NAME)
            for mod in (
                "hms_stem_engine.py",
                "hms_batch_master.py",
                "hms_gemini_studio.py",
                "hms_lyric_extractor.py",
                "hms_master_qc.py",
                "repair_telemetry_isolation_and_graphs_v141.py",
            ):
                (internal / mod).write_text("# stub\n", encoding="utf-8")

            info = validate_bundle_and_find_iscc(str(fake_repo))
            assert info is not None and info["exe_name"] == f"{APP_EXE_BASENAME}.exe"
            iss_path = generate_inno_setup_script(info, str(fake_repo), version=APP_VERSION)
            assert iss_path and os.path.isfile(iss_path) and os.path.getsize(iss_path) > 0
            iss_text = Path(iss_path).read_text(encoding="utf-8")
            assert f"HMS_Studio_Suite_v{APP_VERSION}_Setup" in iss_text
            assert not list((fake_repo / "installer_out").glob("*.tmp"))
        print("[SUCCESS] build_v1_4_windows_installer self-test PASSED 100%.")
        return True
    except Exception:
        print("[ERROR] build_v1_4_windows_installer self-test failed:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# ISOLATED TEST DRIVER & ENTRYPOINT
# ==============================================================================
if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(0 if run_selftest() else 1)
    iss_only = "--iss-only" in sys.argv
    print(f"=== HMS Unified Studio Suite v{APP_VERSION} — Admin Windows Installer Builder ===")

    info = validate_bundle_and_find_iscc(HMS_REPO_DIR)
    if not info:
        sys.exit(1)

    iss_file = generate_inno_setup_script(info, HMS_REPO_DIR, version=APP_VERSION)
    if not iss_file:
        sys.exit(1)

    if iss_only:
        print(f"\n[SUCCESS] --iss-only verification passed! Inspect: {iss_file}")
        sys.exit(0)

    setup_exe = compile_windows_installer(iss_file, info.get("iscc_path"), version=APP_VERSION)
    if setup_exe:
        from log_suite_status import sync_all_entries_with_repo
        sync_all_entries_with_repo(repo_dir=Path(HMS_REPO_DIR), promote_built=True)
    sys.exit(0 if setup_exe else 1)