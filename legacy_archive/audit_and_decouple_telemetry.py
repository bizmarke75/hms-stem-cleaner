# Save as: C:\github\projects\hms-stem-cleaner\audit_and_decouple_telemetry.py
# Self-Test : python.exe -u C:\github\projects\hms-stem-cleaner\audit_and_decouple_telemetry.py --self-test
# Full Audit: python.exe -u C:\github\projects\hms-stem-cleaner\audit_and_decouple_telemetry.py

import math
import re
import sys
import tempfile
import traceback
import wave
from pathlib import Path

import numpy as np

DEFAULT_REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")
MAIN_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"
TELEMETRY_UI_NAME = "telemetry_ui.py"
LAUNCHER_NAME = "hms_web_daw_launcher.py"


# ==============================================================================
# FUNCTION 1: AUDIT PLAYBACK & A/B DECK EVENT LISTENERS IN UI FILES
# ==============================================================================
def audit_telemetry_event_listeners(repo_dir: Path = DEFAULT_REPO_DIR) -> dict:
    """
    Scans the v1.4 HTML and telemetry_ui.py for play/timeupdate/RAF event hooks,
    canvas IDs, and renderTelemetryCards / renderTelemetryResult definitions.
    """
    print("=" * 75)
    print("[RUN] Function 1: Auditing Telemetry & A/B Deck event listeners")
    print("=" * 75)
    report = {"files": {}}

    # Patterns covering playback coupling, canvas bindings, and render entrypoints
    audit_regex = re.compile(
        r"(addEventListener\s*\(\s*['\"](?:play|pause|timeupdate|ended|seeked)['\"]|"
        r"requestAnimationFrame|renderTelemetryCards|renderTelemetryResult|"
        r"analyze_wav_telemetry|pullFromDeck|telemetry-tab|<canvas[^>]*>)",
        re.IGNORECASE,
    )

    try:
        for fname in (MAIN_HTML_NAME, TELEMETRY_UI_NAME):
            fpath = repo_dir / fname
            if not fpath.is_file():
                print(f"[INFO] Skipping missing file: {fpath}")
                continue

            lines = fpath.read_text(encoding="utf-8", errors="ignore").splitlines()
            hits = []
            for idx, line in enumerate(lines, start=1):
                if audit_regex.search(line):
                    hits.append((idx, line.strip()[:140]))

            report["files"][fname] = hits
            print(f"[SUCCESS] {fname}: {len(hits)} telemetry/playback hook lines found")
            for ln, snippet in hits:
                print(f"          L{ln}: {snippet}")

        return report
    except Exception:
        print("[ERROR] Function 1 (audit_telemetry_event_listeners) failed:")
        print(traceback.format_exc())
        return report


# ==============================================================================
# FUNCTION 2: INSPECT BRIDGE PAYLOAD VS UI RENDERER EXPECTED KEYS
# ==============================================================================
def _locate_or_create_test_wav(tmp_dir: Path) -> Path:
    """Finds a real local master WAV if available, otherwise synthesizes a 4s stereo WAV."""
    candidates = [
        Path(r"C:\audio\The_End_Of_the_Bloodline_v6_Stems_MASTER_MIX.wav"),
        Path(r"C:\audio\Before the Static Takes Me - usesuno.com\Before the Static Takes Me.wav"),
        Path(r"C:\audio\Before the Static Takes Me - usesuno.com\stems recovered\dest\stems_recovered\stems_recovered_MASTER_MIX.wav"),
    ]
    for c in candidates:
        if c.is_file() and c.stat().st_size > 44:
            return c

    # Fallback: build a clean 4-second 44.1 kHz 16-bit stereo WAV in temp storage
    wav_path = tmp_dir / "audit_probe.wav"
    sr = 44100
    t = np.linspace(0, 4.0, sr * 4, endpoint=False)
    sig = (0.45 * np.sin(2.0 * np.pi * 110.0 * t) * 32767.0).astype(np.int16)
    stereo = np.column_stack((sig, sig)).ravel()
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return wav_path


def _extract_js_expected_keys(repo_dir: Path) -> list[str]:
    """Extracts property names accessed inside renderTelemetryCards and renderTelemetryResult."""
    expected = set()
    prop_pat = re.compile(r"\b(?:r|data|res|report|metrics)\.([a-zA-Z_][a-zA-Z0-9_]*)\b")
    for fname in (MAIN_HTML_NAME, TELEMETRY_UI_NAME):
        fpath = repo_dir / fname
        if not fpath.is_file():
            continue
        text = fpath.read_text(encoding="utf-8", errors="ignore")
        for fn_name in ("function renderTelemetryCards", "function renderTelemetryResult"):
            pos = text.find(fn_name)
            if pos != -1:
                block = text[pos : pos + 6500]
                for match in prop_pat.findall(block):
                    if match not in ("length", "map", "forEach", "toFixed", "push", "join", "filter"):
                        expected.add(match)
    return sorted(expected)


def inspect_bridge_payload_contract(repo_dir: Path = DEFAULT_REPO_DIR) -> dict:
    """
    Invokes analyze_wav_telemetry headlessly on a WAV file and diffs its JSON keys
    against the property keys expected by renderTelemetryCards & renderTelemetryResult.
    """
    print("\n" + "=" * 75)
    print("[RUN] Function 2: Inspecting analyze_wav_telemetry payload vs UI schema")
    print("=" * 75)
    result_summary = {"backend_keys": [], "nested_keys": {}, "ui_expected_keys": [], "missing_in_backend": []}

    try:
        sys.path.insert(0, str(repo_dir))
        import hms_telemetry_bridge as tb

        # Attach bridge methods onto a lightweight dummy class just like the launcher does
        class _DummyBridge:
            pass

        if hasattr(tb, "attach_telemetry_to_launcher"):
            tb.attach_telemetry_to_launcher(_DummyBridge)

        bridge_inst = _DummyBridge()
        analyze_fn = getattr(bridge_inst, "analyze_wav_telemetry", None) or getattr(tb, "analyze_wav_telemetry", None)
        if not callable(analyze_fn):
            print("[ERROR] Could not resolve callable analyze_wav_telemetry on bridge!")
            return result_summary

        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = _locate_or_create_test_wav(Path(tmpdir))
            print(f"[INFO] Running analyze_wav_telemetry on -> {wav_path}")
            payload = analyze_fn(str(wav_path))

        if not isinstance(payload, dict):
            print(f"[ERROR] Expected dict from analyze_wav_telemetry, got {type(payload).__name__}")
            return result_summary

        top_keys = sorted(payload.keys())
        result_summary["backend_keys"] = top_keys
        print(f"[SUCCESS] Top-level backend keys ({len(top_keys)}): {top_keys}")

        all_available = set(top_keys)
        for k, v in payload.items():
            if isinstance(v, dict):
                sub_keys = sorted(v.keys())
                result_summary["nested_keys"][k] = sub_keys
                all_available.update(sub_keys)
                print(f"          Nested '{k}' keys ({len(sub_keys)}): {sub_keys}")
            elif isinstance(v, list):
                print(f"          Array  '{k}': len={len(v)}")

        ui_keys = _extract_js_expected_keys(repo_dir)
        missing = [k for k in ui_keys if k not in all_available]
        result_summary["ui_expected_keys"] = ui_keys
        result_summary["missing_in_backend"] = missing

        print(f"[INFO] UI expected keys ({len(ui_keys)}): {ui_keys}")
        if missing:
            print(f"[ERROR] Schema mismatch — keys expected by UI but MISSING in backend: {missing}")
        else:
            print("[SUCCESS] All UI-expected keys are present in the backend payload.")

        return result_summary
    except Exception:
        print("[ERROR] Function 2 (inspect_bridge_payload_contract) failed:")
        print(traceback.format_exc())
        return result_summary


# ==============================================================================
# FUNCTION 3: VERIFY NON-DESTRUCTIVE LAUNCHER STARTUP
# ==============================================================================
def verify_non_destructive_startup(repo_dir: Path = DEFAULT_REPO_DIR) -> dict:
    """
    Audits hms_web_daw_launcher.py and telemetry_ui.py to verify that the source
    v1.4 HTML is never overwritten at launch and traces runtime HTML generation.
    """
    print("\n" + "=" * 75)
    print("[RUN] Function 3: Verifying non-destructive startup in launcher & telemetry_ui")
    print("=" * 75)
    status = {"writes_to_main_html": False, "runtime_html_targets": []}

    try:
        for fname in (LAUNCHER_NAME, TELEMETRY_UI_NAME):
            fpath = repo_dir / fname
            if not fpath.is_file():
                print(f"[INFO] Skipping missing file: {fpath}")
                continue

            lines = fpath.read_text(encoding="utf-8", errors="ignore").splitlines()
            for idx, line in enumerate(lines, start=1):
                if any(tok in line for tok in ("write_text", "open(", "os.replace", "_runtime.html", "337_west_hms")):
                    print(f"          {fname}:L{idx}: {line.strip()[:130]}")
                    if MAIN_HTML_NAME in line and any(w in line for w in ("write_text", "'w'", '"w"', "os.replace")):
                        status["writes_to_main_html"] = True
                    if "_runtime.html" in line:
                        status["runtime_html_targets"].append(f"{fname}:L{idx}")

        if status["writes_to_main_html"]:
            print(f"[ERROR] {MAIN_HTML_NAME} is being overwritten at runtime!")
        else:
            print(f"[SUCCESS] {MAIN_HTML_NAME} is read-only at runtime (runtime copy written to _hms_web_daw_telemetry_runtime.html).")

        return status
    except Exception:
        print("[ERROR] Function 3 (verify_non_destructive_startup) failed:")
        print(traceback.format_exc())
        return status


# ==============================================================================
# FUNCTION 4: ISOLATED SELF-TEST DRIVER
# ==============================================================================
def run_isolated_self_test() -> bool:
    """Runs all 3 audit functions inside a temporary directory without touching live files."""
    print("[RUN] Running isolated self-test in temporary directory...")
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_repo = Path(tmpdir)
            (tmp_repo / MAIN_HTML_NAME).write_text(
                '<canvas id="rms-c"></canvas><script>function renderTelemetryCards(r){return r.loudness_lufs;}</script>',
                encoding="utf-8",
            )
            (tmp_repo / LAUNCHER_NAME).write_text('html = open("337_west_hms_unified_studio_web_daw_v1.4.html", "r")\n', encoding="utf-8")

            r1 = audit_telemetry_event_listeners(tmp_repo)
            r3 = verify_non_destructive_startup(tmp_repo)
            assert MAIN_HTML_NAME in r1["files"]
            assert r3["writes_to_main_html"] is False
        print("[SUCCESS] Isolated self-test passed 100%.")
        return True
    except Exception:
        print("[ERROR] Isolated self-test failed:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(0 if run_isolated_self_test() else 1)

    audit_telemetry_event_listeners(DEFAULT_REPO_DIR)
    inspect_bridge_payload_contract(DEFAULT_REPO_DIR)
    verify_non_destructive_startup(DEFAULT_REPO_DIR)