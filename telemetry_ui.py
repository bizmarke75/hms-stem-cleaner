import json
import os
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, messagebox
from pathlib import Path
import numpy as np
import soundfile as sf
import librosa
import librosa.display
import pyloudnorm as pyln
import matplotlib.pyplot as plt


def run_telemetry(wav_path: str) -> dict:
    path = Path(wav_path)
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    duration_sec = data.shape[0] / sr
    mono = np.mean(data, axis=1)

    meter = pyln.Meter(sr)
    lufs = float(meter.integrated_loudness(data))
    lra = float(meter.loudness_range(data)) if duration_sec >= 3.0 else None

    peak_lin = float(np.max(np.abs(data)))
    peak_dbfs = float(20.0 * np.log10(peak_lin)) if peak_lin > 0 else -np.inf
    rms_lin = float(np.sqrt(np.mean(data ** 2)))
    rms_dbfs = float(20.0 * np.log10(rms_lin)) if rms_lin > 0 else -np.inf
    crest_db = float(peak_dbfs - rms_dbfs) if np.isfinite(peak_dbfs) and np.isfinite(rms_dbfs) else None
    clipped_pct = float(np.mean(np.abs(data) >= 0.9999) * 100.0)

    if data.shape[1] >= 2:
        left, right = data[:, 0], data[:, 1]
        mid, side = 0.5 * (left + right), 0.5 * (left - right)
        side_e = float(np.sum(side ** 2))
        mid_e = float(np.sum(mid ** 2))
        width_pct = float(np.clip((side_e / (mid_e + side_e + 1e-12)) * 200.0, 0.0, 100.0))
        denom = float(np.sqrt(np.sum(left ** 2) * np.sum(right ** 2)))
        phase_corr = float(np.sum(left * right) / denom) if denom > 0 else 1.0
    else:
        width_pct, phase_corr = 0.0, 1.0

    centroid = librosa.feature.spectral_centroid(y=mono, sr=sr)[0]
    rolloff = librosa.feature.spectral_rolloff(y=mono, sr=sr, roll_percent=0.85)[0]
    tempo, _ = librosa.beat.beat_track(y=mono, sr=sr)
    tempo_val = float(np.asarray(tempo).item()) if np.size(tempo) > 0 else 0.0

    stft_mag = np.abs(librosa.stft(mono, n_fft=2048, hop_length=sr))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
    power = stft_mag ** 2
    total_power = float(np.sum(power)) + 1e-12
    low_pct = float(np.sum(power[freqs < 250.0]) / total_power * 100.0)
    mid_pct = float(np.sum(power[(freqs >= 250.0) & (freqs < 4000.0)]) / total_power * 100.0)
    high_pct = float(np.sum(power[freqs >= 4000.0]) / total_power * 100.0)

    hop = sr
    rms_db = [
        20.0 * np.log10(max(float(np.sqrt(np.mean(mono[i : i + hop] ** 2))), 1e-7))
        for i in range(0, len(mono), hop)
        if len(mono[i : i + hop]) > 0
    ]
    times = np.arange(len(rms_db), dtype=float)
    spec_db = librosa.amplitude_to_db(stft_mag, ref=np.max)

    plt.style.use("dark_background")
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 6.5), dpi=150)
    fig.patch.set_facecolor("#0b0f0c")

    ax1.set_facecolor("#111813")
    ax1.plot(times, rms_db, color="#4ade80", linewidth=1.8, label="1s RMS (dBFS)")
    ax1.set_title(
        f"{path.name}  |  {lufs:.1f} LUFS  |  Peak {peak_dbfs:.1f} dBFS  |  "
        f"Centroid {np.mean(centroid):.0f} Hz  |  Width {width_pct:.0f}%  |  Phase {phase_corr:+.2f}",
        fontsize=10,
        color="#e5e7eb",
    )
    ax1.set_ylabel("dBFS")
    ax1.set_ylim(-60, 0)
    ax1.grid(alpha=0.2)
    ax1.legend(loc="lower right")

    ax2.set_facecolor("#111813")
    img = librosa.display.specshow(
        spec_db,
        sr=sr,
        hop_length=sr,
        x_axis="time",
        y_axis="log",
        ax=ax2,
        cmap="Greens",
    )
    ax2.set_title("Spectral Texture Over Time", fontsize=10, color="#e5e7eb")
    fig.colorbar(img, ax=ax2, format="%+2.0f dB")

    plt.tight_layout()
    out_png = path.with_name(f"{path.stem}_telemetry.png")
    plt.savefig(out_png, facecolor=fig.get_facecolor())
    plt.close(fig)

    return {
        "file": path.name,
        "graph_saved": str(out_png),
        "duration_sec": round(duration_sec, 2),
        "integrated_lufs": round(lufs, 2),
        "loudness_range_lu": round(lra, 2) if lra is not None else None,
        "rms_dbfs": round(rms_dbfs, 2),
        "peak_dbfs": round(peak_dbfs, 2),
        "crest_factor_db": round(crest_db, 2) if crest_db is not None else None,
        "clipped_samples_pct": round(clipped_pct, 4),
        "stereo_width_pct": round(width_pct, 1),
        "phase_correlation": round(phase_corr, 2),
        "mean_centroid_hz": round(float(np.mean(centroid)), 1),
        "rolloff_85_khz": round(float(np.mean(rolloff)) / 1000.0, 2),
        "estimated_bpm": round(tempo_val, 1),
        "low_mid_high_pct": f"{round(low_pct, 1)}% / {round(mid_pct, 1)}% / {round(high_pct, 1)}%",
    }


def open_file(path_str: str) -> None:
    if not path_str or not os.path.exists(path_str):
        return
    if sys.platform.startswith("win"):
        os.startfile(path_str)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", path_str], check=False)
    else:
        subprocess.run(["xdg-open", path_str], check=False)


class TelemetryApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("HMS Audio Telemetry UI")
        self.geometry("740x520")
        self.configure(bg="#121417")
        self.last_png = ""

        top = tk.Frame(self, bg="#121417", padx=12, pady=12)
        top.pack(fill="x")

        self.path_var = tk.StringVar()
        tk.Entry(
            top,
            textvariable=self.path_var,
            bg="#1e2229",
            fg="#f3f4f6",
            insertbackground="#f3f4f6",
            relief="flat",
        ).pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=6)

        tk.Button(
            top,
            text="Browse WAV",
            command=self.browse_wav,
            bg="#2b303a",
            fg="#f3f4f6",
            relief="flat",
            padx=12,
            pady=6,
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            top,
            text="Analyze & Graph",
            command=self.analyze,
            bg="#16a34a",
            fg="#ffffff",
            relief="flat",
            padx=12,
            pady=6,
        ).pack(side="left", padx=(0, 6))

        self.open_btn = tk.Button(
            top,
            text="Open PNG",
            command=lambda: open_file(self.last_png),
            bg="#2b303a",
            fg="#f3f4f6",
            relief="flat",
            padx=10,
            pady=6,
            state="disabled",
        )
        self.open_btn.pack(side="left")

        self.output_box = tk.Text(
            self,
            bg="#0b0d10",
            fg="#d1fae5",
            insertbackground="#d1fae5",
            relief="flat",
            font=("Consolas", 10),
            padx=12,
            pady=12,
        )
        self.output_box.pack(fill="both", expand=True, padx=12, pady=(0, 12))

    def browse_wav(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Select WAV File",
            filetypes=[("WAV Audio", "*.wav"), ("All Files", "*.*")],
        )
        if file_path:
            self.path_var.set(file_path)

    def analyze(self) -> None:
        wav_path = self.path_var.get().strip()
        if not wav_path or not os.path.exists(wav_path):
            messagebox.showwarning("Missing File", "Select a valid .wav file first.")
            return
        try:
            report = run_telemetry(wav_path)
        except Exception as exc:
            messagebox.showerror("Telemetry Error", str(exc))
            return

        self.last_png = report.get("graph_saved", "")
        if self.last_png and os.path.exists(self.last_png):
            self.open_btn.configure(state="normal")

        self.output_box.delete("1.0", "end")
        self.output_box.insert("1.0", json.dumps(report, indent=2))


if __name__ == "__main__":
    TelemetryApp().mainloop()