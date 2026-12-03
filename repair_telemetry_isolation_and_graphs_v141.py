# Save as: C:\github\projects\hms-stem-cleaner\repair_telemetry_isolation_and_graphs_v141.py
# Self-Test : python.exe -u C:\github\projects\hms-stem-cleaner\repair_telemetry_isolation_and_graphs_v141.py --self-test
# Apply Fix : python.exe -u C:\github\projects\hms-stem-cleaner\repair_telemetry_isolation_and_graphs_v141.py

import math
import os
import py_compile
import re
import shutil
import sys
import tempfile
import traceback
import wave
from pathlib import Path

import numpy as np

DEFAULT_REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")
MAIN_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"
WAV_TELEMETRY_NAME = "hms_wav_telemetry.py"

# Markers for old stacked experimental blocks to purge cleanly
OBSOLETE_BLOCK_MARKERS = (
    "<!-- HMS_TELEMETRY_HOTZONE_GUARD_V1_4_1 -->",
    "<!-- HMS_TELEMETRY_CARD_HOTZONE_HOOK_V1_4_1 -->",
    "<!-- HMS_RENDER_TELEMETRY_RESULT_HOTZONE_V1_4_1 -->",
    "<!-- HMS_TELEMETRY_DIRECT_CANVAS_PAINTER_V1_4_1 -->",
    "<!-- HMS_TELEMETRY_DIRECT_CANVAS_PAINTER_V1_4_2 -->",
    "<!-- HMS_DECOUPLED_TELEMETRY_CANVAS_PAINTER_V1_4_3 -->",
    "<!-- HMS_CLEAN_TELEMETRY_GRAPH_RENDERER_V1_4_1 -->",
)


# ==============================================================================
# FUNCTION 1: COMPUTE 120-BIN RMS CURVE, 16-BAND LOG SPECTROGRAM & 12s HOTZONE
# ==============================================================================
def compute_full_graph_telemetry(
    wav_path: str,
    time_bins: int = 120,
    freq_bands: int = 16,
    hotzone_sec: float = 12.0,
) -> dict:
    """
    Streams any 16/24/32-bit PCM WAV using wave + NumPy (no pyloudnorm required)
    and returns RMS curve (dBFS), Peak curve (dBFS), 16-band log spectrogram,
    and the loudest 12-second Hotzone window.
    """
    p = Path(wav_path)
    if not p.is_file():
        print(f"[ERROR] WAV file not found for graph telemetry: {wav_path}")
        return {}

    try:
        with wave.open(str(p), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            duration_sec = n_frames / float(max(sr, 1))
            if n_frames <= 0 or sr <= 0:
                return {}

            nyquist = sr * 0.5
            max_hz = min(20000.0, nyquist)
            band_edges_hz = np.geomspace(20.0, max_hz, num=freq_bands + 1)

            frames_per_bin = max(1, n_frames // time_bins)
            rms_curve_db = []
            peak_curve_db = []
            heatmap_rows = []

            for b_idx in range(time_bins):
                to_read = frames_per_bin if b_idx < time_bins - 1 else max(1, n_frames - (frames_per_bin * b_idx))
                raw = wf.readframes(to_read)
                if not raw:
                    break

                if sampwidth == 2:
                    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                elif sampwidth == 3:
                    b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
                    vals = b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16)
                    vals = np.where(vals >= 0x800000, vals - 0x1000000, vals)
                    arr = vals.astype(np.float32) / 8388608.0
                elif sampwidth == 4:
                    arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
                else:
                    arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0

                if n_channels > 1 and arr.size >= n_channels:
                    arr = arr[: (arr.size // n_channels) * n_channels].reshape(-1, n_channels).mean(axis=1)

                if arr.size == 0:
                    continue

                rms_val = float(np.sqrt(np.mean(arr * arr))) + 1e-12
                pk_val = float(np.max(np.abs(arr))) + 1e-12
                rms_curve_db.append(round(max(-72.0, 20.0 * math.log10(rms_val)), 2))
                peak_curve_db.append(round(max(-72.0, 20.0 * math.log10(pk_val)), 2))

                fft_len = min(4096, arr.size)
                mid = max(0, (arr.size - fft_len) // 2)
                seg = arr[mid : mid + fft_len] * np.hanning(fft_len)
                mag = np.abs(np.fft.rfft(seg)) / max(1.0, fft_len * 0.5)
                freqs = np.fft.rfftfreq(fft_len, d=1.0 / sr)

                band_vals = []
                for f_i in range(freq_bands):
                    lo, hi = band_edges_hz[f_i], band_edges_hz[f_i + 1]
                    mask = (freqs >= lo) & (freqs < hi) if f_i < freq_bands - 1 else (freqs >= lo) & (freqs <= hi)
                    if np.any(mask):
                        b_mag = float(np.sqrt(np.mean(mag[mask] ** 2))) + 1e-12
                        b_db = 20.0 * math.log10(b_mag)
                        norm = max(0.0, min(1.0, (b_db + 72.0) / 66.0))
                    else:
                        norm = 0.0
                    band_vals.append(round(norm, 3))
                heatmap_rows.append(band_vals)

        actual_bins = len(rms_curve_db)
        if actual_bins == 0:
            return {}

        sec_per_bin = duration_sec / float(actual_bins)
        win_bins = max(1, min(actual_bins, int(round(hotzone_sec / max(sec_per_bin, 0.05)))))
        best_start_bin = 0
        best_avg_db = -999.0
        for i in range(0, actual_bins - win_bins + 1):
            avg_db = sum(rms_curve_db[i : i + win_bins]) / float(win_bins)
            if avg_db > best_avg_db:
                best_avg_db = avg_db
                best_start_bin = i

        best_end_bin = min(actual_bins, best_start_bin + win_bins)
        start_sec = round(best_start_bin * sec_per_bin, 2)
        end_sec = round(min(duration_sec, best_end_bin * sec_per_bin), 2)
        win_peak_db = round(max(peak_curve_db[best_start_bin:best_end_bin]), 2)

        return {
            "duration_sec": round(duration_sec, 2),
            "rms_curve_db": rms_curve_db,
            "peak_curve_db": peak_curve_db,
            "spectral_heatmap_16": heatmap_rows,
            "band_edges_hz": [round(float(x), 1) for x in band_edges_hz],
            "hotzone": {
                "start_sec": start_sec,
                "end_sec": end_sec,
                "start_bin": best_start_bin,
                "end_bin": best_end_bin,
                "window_rms_db": round(best_avg_db, 2),
                "window_peak_dbfs": win_peak_db,
            },
        }
    except Exception:
        print("[ERROR] compute_full_graph_telemetry failed:")
        print(traceback.format_exc())
        return {}


# ==============================================================================
# FUNCTION 2: DECOUPLE L4957 A/B CANVAS MIRROR & PURGE STACKED PATCH BLOCKS
# ==============================================================================
def decouple_ab_canvas_mirror_in_html(repo_dir: Path = DEFAULT_REPO_DIR) -> bool:
    """
    1. Patches the L4957 'Mirror onto any visible legacy <canvas>' loop so it
       strictly ignores Telemetry & Hotzone canvases.
    2. Purges stacked obsolete experimental telemetry script blocks.
    """
    html_path = repo_dir / MAIN_HTML_NAME
    print("=" * 75)
    print(f"[RUN] Function 2: Decoupling L4957 A/B canvas mirror & cleaning -> {html_path.name}")
    print("=" * 75)
    try:
        if not html_path.is_file():
            print(f"[ERROR] Missing HTML file: {html_path}")
            return False

        raw = html_path.read_text(encoding="utf-8")

        # 1. Purge any previous stacked telemetry patch blocks cleanly
        removed_count = 0
        for marker in OBSOLETE_BLOCK_MARKERS:
            while True:
                s_idx = raw.find(marker)
                if s_idx == -1:
                    break
                e_idx = raw.find("</script>", s_idx)
                if e_idx == -1:
                    break
                raw = raw[:s_idx] + raw[e_idx + len("</script>") :]
                removed_count += 1
        print(f"[INFO] Purged {removed_count} obsolete stacked telemetry script block(s).")

        # 2. Patch the L4957 A/B legacy canvas mirror selector so Telemetry canvases are never touched
        mirror_anchor = "Mirror onto any visible legacy <canvas>"
        a_idx = raw.find(mirror_anchor)
        if a_idx != -1:
            # Inspect the 1,600-char window right after the L4957 comment
            window = raw[a_idx : a_idx + 1600]
            if "HMS_EXCLUDE_TELEMETRY_CANVAS_GUARD" not in window:
                # Replace document.querySelectorAll('canvas') or ("canvas") inside this mirror window
                patched_window, n_subs = re.subn(
                    r"""document\.querySelectorAll\(\s*['"]canvas['"]\s*\)""",
                    """Array.from(document.querySelectorAll("canvas")).filter(function(c){/* HMS_EXCLUDE_TELEMETRY_CANVAS_GUARD */ var id=(c.id||"").toLowerCase(); return !id.includes("telemetry") && !id.includes("hotzone") && !c.dataset.hmsTelemetryOwned && !c.closest("#tab-telemetry, [id*='telemetry'], [data-tab*='telemetry']");})""",
                    window,
                    count=1,
                )
                if n_subs > 0:
                    raw = raw[:a_idx] + patched_window + raw[a_idx + 1600 :]
                    print("[SUCCESS] Patched L4957 A/B legacy canvas mirror to strictly exclude Telemetry canvases.")
                else:
                    print("[INFO] L4957 mirror window did not match literal querySelectorAll('canvas'); printing lines for inspection:")
                    for ln_i, ln_txt in enumerate(window.splitlines()[:18], start=1):
                        print(f"       +{ln_i}: {ln_txt[:130]}")
            else:
                print("[INFO] L4957 A/B legacy canvas mirror exclusion guard already present.")
        else:
            print("[INFO] L4957 mirror anchor not present in this HTML file.")

        tmp = html_path.with_suffix(".tmp.html")
        tmp.write_text(raw, encoding="utf-8", newline="\n")
        shutil.copy2(html_path, html_path.with_suffix(".html.bak"))
        os.replace(tmp, html_path)
        print(f"[SUCCESS] Saved cleaned & decoupled HTML -> {html_path.name}")
        return True
    except Exception:
        print("[ERROR] Function 2 (decouple_ab_canvas_mirror_in_html) failed:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# FUNCTION 3: HOOK ACTIVE hms_wav_telemetry.py PIPELINE
# ==============================================================================
WAV_TELEMETRY_HOOK_CODE = '''
# === HMS_WAV_TELEMETRY_GRAPH_HOOK_V1_4_1 ===
_HMS_LAST_TELEMETRY_WAV_PATH = None

def _hms_attach_graph_payload(target_dict: dict) -> dict:
    global _HMS_LAST_TELEMETRY_WAV_PATH
    if not isinstance(target_dict, dict):
        return target_dict
    wav_candidate = (
        target_dict.get("file_path")
        or target_dict.get("wav_path")
        or target_dict.get("path")
        or _HMS_LAST_TELEMETRY_WAV_PATH
    )
    if not wav_candidate or "rms_curve_db" in target_dict:
        return target_dict
    try:
        from repair_telemetry_isolation_and_graphs_v141 import compute_full_graph_telemetry
        g = compute_full_graph_telemetry(str(wav_candidate))
        if g:
            target_dict["rms_curve_db"] = g["rms_curve_db"]
            target_dict["rms_curve"] = g["rms_curve_db"]
            target_dict["peak_curve_db"] = g["peak_curve_db"]
            target_dict["spectral_heatmap_16"] = g["spectral_heatmap_16"]
            target_dict["spectral_heatmap"] = g["spectral_heatmap_16"]
            target_dict["hotzone"] = g["hotzone"]
            hz = g["hotzone"]
            print(f"[SUCCESS] Graph & Hotzone DSP -> {len(g['rms_curve_db'])} bins | Hotzone {hz['start_sec']}s-{hz['end_sec']}s ({hz['window_rms_db']} dB RMS, {hz['window_peak_dbfs']} dBFS peak)")
    except Exception as _g_err:
        print(f"[ERROR] Graph & Hotzone DSP enrichment failed: {_g_err}")
    return target_dict

if "read_pcm_wav_channels" in globals() and not getattr(read_pcm_wav_channels, "__hms_path_wrapped__", False):
    _orig_read_pcm = read_pcm_wav_channels
    def read_pcm_wav_channels(wav_path, *args, **kwargs):
        global _HMS_LAST_TELEMETRY_WAV_PATH
        _HMS_LAST_TELEMETRY_WAV_PATH = str(wav_path)
        return _orig_read_pcm(wav_path, *args, **kwargs)
    read_pcm_wav_channels.__hms_path_wrapped__ = True

if "compute_telemetry_metrics" in globals() and not getattr(compute_telemetry_metrics, "__hms_metrics_wrapped__", False):
    _orig_compute_metrics = compute_telemetry_metrics
    def compute_telemetry_metrics(*args, **kwargs):
        res = _orig_compute_metrics(*args, **kwargs)
        return _hms_attach_graph_payload(res)
    compute_telemetry_metrics.__hms_metrics_wrapped__ = True

if "compare_against_baseline" in globals() and not getattr(compare_against_baseline, "__hms_baseline_wrapped__", False):
    _orig_compare_baseline = compare_against_baseline
    def compare_against_baseline(*args, **kwargs):
        res = _orig_compare_baseline(*args, **kwargs)
        return _hms_attach_graph_payload(res)
    compare_against_baseline.__hms_baseline_wrapped__ = True
'''


def hook_wav_telemetry_backend(repo_dir: Path = DEFAULT_REPO_DIR) -> bool:
    """
    Replaces or appends the clean NumPy Graph & Hotzone hook inside hms_wav_telemetry.py.
    """
    wt_path = repo_dir / WAV_TELEMETRY_NAME
    print("=" * 75)
    print(f"[RUN] Function 3: Hooking active WAV telemetry engine -> {wt_path.name}")
    print("=" * 75)
    try:
        if not wt_path.is_file():
            print(f"[ERROR] Missing {wt_path}")
            return False

        raw = wt_path.read_text(encoding="utf-8")
        marker = "# === HMS_WAV_TELEMETRY_GRAPH_HOOK_V1_4_1 ==="
        if marker in raw:
            raw = raw[: raw.find(marker)].rstrip()

        updated = raw.rstrip() + "\n\n" + WAV_TELEMETRY_HOOK_CODE.lstrip()
        tmp = wt_path.with_suffix(".tmp.py")
        tmp.write_text(updated, encoding="utf-8", newline="\n")
        py_compile.compile(str(tmp), doraise=True)
        shutil.copy2(wt_path, wt_path.with_suffix(".py.bak"))
        os.replace(tmp, wt_path)
        print(f"[SUCCESS] Hooked {wt_path.name} cleanly (backup -> {wt_path.name}.bak).")
        return True
    except Exception:
        print(f"[ERROR] Function 3 (hook_wav_telemetry_backend) failed:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# FUNCTION 4: INJECT SINGLE CLEAN TELEMETRY GRAPH & HOTZONE RENDERER
# ==============================================================================
CLEAN_RENDERER_JS = r"""<!-- HMS_CLEAN_TELEMETRY_GRAPH_RENDERER_V1_4_1 -->
<script id="hms-clean-telemetry-graph-renderer-js">
(function () {
  if (window.__HMS_CLEAN_TELEMETRY_RENDERER__) return;
  window.__HMS_CLEAN_TELEMETRY_RENDERER__ = true;
  window.__HMS_SCANNED_TELEMETRY_DATA__ = null;

  function fmtSec(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const r = (s % 60).toFixed(1).padStart(4, "0");
    return m + ":" + r;
  }

  function unwrapPayload(raw) {
    let d = raw;
    if (typeof d === "string") {
      try { d = JSON.parse(d); } catch (_) { return null; }
    }
    if (!d || typeof d !== "object") return null;
    if (d.rms_curve_db || d.spectral_heatmap_16) return d;
    for (const k of ["report", "metrics", "data", "deltas", "baseline"]) {
      if (d[k] && typeof d[k] === "object" && (d[k].rms_curve_db || d[k].spectral_heatmap_16)) {
        return d[k];
      }
    }
    return null;
  }

  // Locate ALL Telemetry RMS & Heatmap canvases (covers both static #telemetry-*-graph and runtime-injected canvases)
  function collectTelemetryTargets() {
    const rmsSet = new Set();
    const heatSet = new Set();
    let rmsHeaderEl = null;

    const directRms = document.getElementById("telemetry-rms-graph");
    const directSpec = document.getElementById("telemetry-spec-graph");
    if (directRms) rmsSet.add(directRms);
    if (directSpec) heatSet.add(directSpec);

    const nodes = document.querySelectorAll("div, label, span, p, h3, h4");
    for (let i = 0; i < nodes.length; i++) {
      const txt = (nodes[i].textContent || "").trim();
      if (txt.startsWith("RMS Energy Curve")) {
        if (!rmsHeaderEl || nodes[i].offsetParent !== null) rmsHeaderEl = nodes[i];
        let p = nodes[i].parentElement;
        for (let d = 0; d < 4 && p; d++, p = p.parentElement) {
          const c = p.querySelector("canvas");
          if (c) { rmsSet.add(c); break; }
        }
      } else if (txt.startsWith("Spectral Heatmap")) {
        let p = nodes[i].parentElement;
        for (let d = 0; d < 4 && p; d++, p = p.parentElement) {
          const c = p.querySelector("canvas");
          if (c && !rmsSet.has(c)) { heatSet.add(c); break; }
        }
      }
    }

    // Mark every Telemetry canvas as owned so A/B Deck mirror never touches it
    rmsSet.forEach(function (c) { c.dataset.hmsTelemetryOwned = "1"; });
    heatSet.forEach(function (c) { c.dataset.hmsTelemetryOwned = "1"; });

    return {
      rmsCanvases: Array.from(rmsSet),
      heatCanvases: Array.from(heatSet),
      rmsHeaderEl: rmsHeaderEl
    };
  }

  function sizeCanvas(canvas) {
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(360, Math.floor(rect.width || (canvas.parentElement && canvas.parentElement.clientWidth) || 640));
    const h = Math.max(130, Math.floor(rect.height || (canvas.parentElement && canvas.parentElement.clientHeight) || 165));
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    return { w: w, h: h };
  }

  function updateHotzoneBadge(headerEl, hz) {
    if (!headerEl || !hz) return;
    let badge = document.getElementById("hms-hotzone-inline-badge");
    if (!badge) {
      badge = document.createElement("span");
      badge.id = "hms-hotzone-inline-badge";
      badge.style.cssText = "margin-left:10px;padding:2px 8px;border-radius:4px;border:1px solid rgba(245,158,11,0.7);background:rgba(245,158,11,0.18);color:#fbbf24;font-family:monospace;font-size:11px;font-weight:700;";
      headerEl.appendChild(badge);
    }
    badge.innerHTML =
      "HOTZONE: " + fmtSec(hz.start_sec) + " &rarr; " + fmtSec(hz.end_sec) +
      " (" + hz.window_rms_db + " dB RMS | " + hz.window_peak_dbfs + " dBFS) " +
      '<button type="button" id="hms-hz-jump-btn" style="margin-left:6px;padding:1px 6px;border-radius:3px;border:1px solid #f59e0b;background:#f59e0b;color:#0f172a;font-weight:800;cursor:pointer;">JUMP</button>';

    const jumpBtn = document.getElementById("hms-hz-jump-btn");
    if (jumpBtn) {
      jumpBtn.onclick = function (e) {
        e.stopPropagation();
        document.querySelectorAll("audio").forEach(function (a) {
          if (isFinite(a.duration) && a.duration > Number(hz.start_sec)) {
            a.currentTime = Number(hz.start_sec);
            a.play().catch(function () {});
          }
        });
      };
    }
  }

  function drawRmsCurve(canvas, payload) {
    const rmsArr = payload.rms_curve_db || [];
    const peakArr = payload.peak_curve_db || [];
    const hz = payload.hotzone || null;
    if (!Array.isArray(rmsArr) || rmsArr.length < 2) return;

    const dim = sizeCanvas(canvas);
    const w = dim.w, h = dim.h;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);

    ctx.fillStyle = "#080d17";
    ctx.fillRect(0, 0, w, h);

    const minDb = -60.0, maxDb = 0.0;
    const dbToY = function (db) {
      const clamped = Math.max(minDb, Math.min(maxDb, Number(db)));
      const norm = (clamped - minDb) / (maxDb - minDb);
      return h - (norm * (h - 24)) - 10;
    };

    ctx.strokeStyle = "rgba(148, 163, 184, 0.14)";
    ctx.lineWidth = 1;
    ctx.font = "10px monospace";
    ctx.fillStyle = "#64748b";
    [-6, -18, -30, -45].forEach(function (gDb) {
      const y = dbToY(gDb);
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
      ctx.fillText(gDb + " dB", 6, y - 3);
    });

    if (hz && typeof hz === "object") {
      const n = rmsArr.length;
      const sBin = Number(hz.start_bin ?? 0);
      const eBin = Number(hz.end_bin ?? Math.min(n, sBin + 6));
      const x1 = (sBin / n) * w;
      const x2 = Math.max(x1 + 14, (eBin / n) * w);

      ctx.fillStyle = "rgba(245, 158, 11, 0.24)";
      ctx.fillRect(x1, 0, x2 - x1, h);

      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(x1, 0); ctx.lineTo(x1, h);
      ctx.moveTo(x2, 0); ctx.lineTo(x2, h);
      ctx.stroke();

      const label = "HOTZONE " + fmtSec(hz.start_sec) + "-" + fmtSec(hz.end_sec) + " (" + hz.window_rms_db + " dB)";
      ctx.font = "bold 11px monospace";
      const tw = ctx.measureText(label).width + 10;
      const bx = Math.min(w - tw - 6, Math.max(46, x1 + 4));
      ctx.fillStyle = "rgba(15, 23, 42, 0.92)";
      ctx.fillRect(bx, 5, tw, 17);
      ctx.strokeStyle = "#f59e0b";
      ctx.strokeRect(bx, 5, tw, 17);
      ctx.fillStyle = "#fbbf24";
      ctx.fillText(label, bx + 5, 17);
    }

    if (Array.isArray(peakArr) && peakArr.length === rmsArr.length) {
      ctx.strokeStyle = "rgba(251, 191, 36, 0.45)";
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      for (let i = 0; i < peakArr.length; i++) {
        const x = (i / (peakArr.length - 1)) * w;
        const y = dbToY(peakArr[i]);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }

    ctx.beginPath();
    for (let i = 0; i < rmsArr.length; i++) {
      const x = (i / (rmsArr.length - 1)) * w;
      const y = dbToY(rmsArr[i]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = "#22d3ee";
    ctx.lineWidth = 2;
    ctx.stroke();

    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, "rgba(34, 211, 238, 0.34)");
    grad.addColorStop(1, "rgba(16, 185, 129, 0.04)");
    ctx.fillStyle = grad;
    ctx.fill();
  }

  function heatColor(v) {
    const t = Math.max(0, Math.min(1, Number(v) || 0));
    if (t < 0.25) {
      const k = t / 0.25;
      return "rgb(" + Math.round(12 + k * 10) + "," + Math.round(20 + k * 55) + "," + Math.round(45 + k * 115) + ")";
    } else if (t < 0.55) {
      const k = (t - 0.25) / 0.30;
      return "rgb(" + Math.round(22 + k * 16) + "," + Math.round(75 + k * 145) + "," + Math.round(160 - k * 30) + ")";
    } else if (t < 0.80) {
      const k = (t - 0.55) / 0.25;
      return "rgb(" + Math.round(38 + k * 212) + "," + Math.round(220 - k * 25) + "," + Math.round(130 - k * 110) + ")";
    } else {
      const k = (t - 0.80) / 0.20;
      return "rgb(250," + Math.round(195 - k * 145) + "," + Math.round(20 + k * 25) + ")";
    }
  }

  function drawHeatmap(canvas, payload) {
    const mat = payload.spectral_heatmap_16 || [];
    const hz = payload.hotzone || null;
    if (!Array.isArray(mat) || mat.length < 2) return;

    const dim = sizeCanvas(canvas);
    const w = dim.w, h = dim.h;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);

    const cols = mat.length;
    const rows = Array.isArray(mat[0]) ? mat[0].length : 16;
    const cw = w / cols;
    const rh = h / rows;

    for (let c = 0; c < cols; c++) {
      const colData = mat[c] || [];
      for (let r = 0; r < rows; r++) {
        const y = h - ((r + 1) * rh);
        ctx.fillStyle = heatColor(colData[r]);
        ctx.fillRect(c * cw, y, Math.ceil(cw), Math.ceil(rh));
      }
    }

    if (hz && typeof hz === "object") {
      const sBin = Number(hz.start_bin ?? 0);
      const eBin = Number(hz.end_bin ?? Math.min(cols, sBin + 6));
      const x1 = (sBin / cols) * w;
      const x2 = Math.max(x1 + 14, (eBin / cols) * w);
      ctx.strokeStyle = "#fbbf24";
      ctx.lineWidth = 2;
      ctx.strokeRect(x1, 1, x2 - x1, h - 2);
    }

    ctx.font = "10px monospace";
    ctx.fillStyle = "rgba(248, 250, 252, 0.9)";
    ctx.fillText("20 kHz", 6, 12);
    ctx.fillText("1 kHz", 6, Math.floor(h * 0.52));
    ctx.fillText("20 Hz", 6, h - 5);
  }

  function paintAll(raw) {
    const payload = unwrapPayload(raw);
    if (!payload) return;
    window.__HMS_SCANNED_TELEMETRY_DATA__ = payload;
    const targets = collectTelemetryTargets();
    updateHotzoneBadge(targets.rmsHeaderEl, payload.hotzone);
    targets.rmsCanvases.forEach(function (c) { drawRmsCurve(c, payload); });
    targets.heatCanvases.forEach(function (c) { drawHeatmap(c, payload); });
  }

  function installTelemetryHooks() {
    collectTelemetryTargets();

    if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.analyze_wav_telemetry === "function") {
      const api = window.pywebview.api;
      if (!api.analyze_wav_telemetry.__hmsCleanWrapped) {
        const orig = api.analyze_wav_telemetry.bind(api);
        const wrapped = async function () {
          const res = await orig.apply(null, arguments);
          setTimeout(function () { paintAll(res); }, 50);
          return res;
        };
        wrapped.__hmsCleanWrapped = true;
        api.analyze_wav_telemetry = wrapped;
      }
    }

    ["renderTelemetryResult", "renderTelemetryCards"].forEach(function (fnName) {
      if (typeof window[fnName] === "function" && !window[fnName].__hmsCleanWrapped) {
        const origFn = window[fnName];
        const wrappedFn = function (data) {
          const out = origFn.apply(this, arguments);
          setTimeout(function () { paintAll(data); }, 30);
          return out;
        };
        wrappedFn.__hmsCleanWrapped = true;
        window[fnName] = wrappedFn;
      }
    });
  }

  installTelemetryHooks();
  window.addEventListener("pywebviewready", installTelemetryHooks);
  window.addEventListener("DOMContentLoaded", installTelemetryHooks);
  setInterval(installTelemetryHooks, 500);

  window.addEventListener("resize", function () {
    if (window.__HMS_SCANNED_TELEMETRY_DATA__) paintAll(window.__HMS_SCANNED_TELEMETRY_DATA__);
  });
})();
</script>"""


def inject_clean_telemetry_renderer(repo_dir: Path = DEFAULT_REPO_DIR) -> bool:
    """Appends the single clean Telemetry Graph & Hotzone renderer before </body>."""
    html_path = repo_dir / MAIN_HTML_NAME
    print("=" * 75)
    print(f"[RUN] Function 4: Injecting single clean Telemetry renderer -> {html_path.name}")
    print("=" * 75)
    try:
        raw = html_path.read_text(encoding="utf-8")
        if "</body>" in raw:
            updated = raw.replace("</body>", CLEAN_RENDERER_JS + "\n</body>", 1)
        else:
            updated = raw + "\n" + CLEAN_RENDERER_JS

        tmp = html_path.with_suffix(".tmp.html")
        tmp.write_text(updated, encoding="utf-8", newline="\n")
        os.replace(tmp, html_path)
        print(f"[SUCCESS] Installed HMS_CLEAN_TELEMETRY_GRAPH_RENDERER_V1_4_1 in {html_path.name}.")
        return True
    except Exception:
        print("[ERROR] Function 4 (inject_clean_telemetry_renderer) failed:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# FUNCTION 5: ISOLATED SELF-TEST DRIVER
# ==============================================================================
def run_isolated_self_test() -> bool:
    print("[RUN] Running isolated self-test (DSP + L4957 mirror guard + HTML cleanup)...")
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_repo = Path(tmpdir)
            # 1. Test DSP math on synthetic WAV
            wav_file = tmp_repo / "probe.wav"
            sr, dur = 44100, 20
            t = np.linspace(0, dur, sr * dur, endpoint=False)
            env = np.where((t >= 6.0) & (t < 18.0), 0.78, 0.08)
            sig = env * (0.6 * np.sin(2 * np.pi * 110 * t) + 0.3 * np.sin(2 * np.pi * 1000 * t))
            with wave.open(str(wav_file), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes((sig * 32767.0).astype(np.int16).tobytes())

            res = compute_full_graph_telemetry(str(wav_file), time_bins=60, freq_bands=16, hotzone_sec=12.0)
            assert len(res["rms_curve_db"]) == 60
            assert len(res["spectral_heatmap_16"]) == 60 and len(res["spectral_heatmap_16"][0]) == 16
            assert 5.0 <= res["hotzone"]["start_sec"] <= 7.0

            # 2. Test L4957 mirror exclusion + stacked-block cleanup
            dummy_html = tmp_repo / MAIN_HTML_NAME
            dummy_html.write_text(
                "<html><body>\n"
                "// Mirror onto any visible legacy <canvas> outside our card\n"
                "const cs = document.querySelectorAll('canvas');\n"
                "<!-- HMS_DECOUPLED_TELEMETRY_CANVAS_PAINTER_V1_4_3 --><script>old();</script>\n"
                "</body></html>",
                encoding="utf-8",
            )
            assert decouple_ab_canvas_mirror_in_html(tmp_repo) is True
            assert inject_clean_telemetry_renderer(tmp_repo) is True
            final_html = dummy_html.read_text(encoding="utf-8")
            assert "HMS_EXCLUDE_TELEMETRY_CANVAS_GUARD" in final_html
            assert "HMS_DECOUPLED_TELEMETRY_CANVAS_PAINTER_V1_4_3" not in final_html
            assert "HMS_CLEAN_TELEMETRY_GRAPH_RENDERER_V1_4_1" in final_html

        print("[SUCCESS] Isolated self-test passed 100%.")
        return True
    except Exception:
        print("[ERROR] Isolated self-test failed:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(0 if run_isolated_self_test() else 1)

    ok2 = decouple_ab_canvas_mirror_in_html(DEFAULT_REPO_DIR)
    ok3 = hook_wav_telemetry_backend(DEFAULT_REPO_DIR)
    ok4 = inject_clean_telemetry_renderer(DEFAULT_REPO_DIR) if ok2 else False
    sys.exit(0 if (ok2 and ok3 and ok4) else 1)