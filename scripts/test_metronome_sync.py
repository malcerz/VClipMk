"""Metronome / click-track synchronisation test.

1. Decoder timeline: Beat This! loads audio itself (torchaudio/soundfile); the
   player plays our FFmpeg decode. Their relative offset is measured.
2. PCM placement: each rendered click is located in the WAV and compared with
   round(t * sr) (error in samples).
3. Real playback: the monitoring WAV is played through QMediaPlayer and the
   default output device is recorded via WASAPI loopback. Clicks and music in
   the recording are aligned independently; their difference is the audible
   click-vs-music error. Player position vs recorded audio is also reported.
"""
import argparse
import json
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src.audio import metronome  # noqa: E402
from src.audio.io import decode_audio  # noqa: E402


def xcorr_lag(a, b, max_lag):
    """Lag (samples) that best aligns b to a: a[n] ~ b[n - lag]."""
    n = len(a) + len(b)
    size = 1 << (n - 1).bit_length()
    fa, fb = np.fft.rfft(a, size), np.fft.rfft(b, size)
    c = np.fft.irfft(fa * np.conj(fb), size)
    c = np.concatenate([c[-max_lag:], c[:max_lag + 1]])
    return int(np.argmax(c)) - max_lag, float(c.max() / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))


def decoder_offset(path, sr=22050, seconds=30):
    from beat_this.preprocessing import load_audio
    import soxr
    x, xsr = load_audio(str(path))
    if x.ndim > 1:
        x = x.mean(axis=1)
    x = soxr.resample(x.astype(np.float32), xsr, sr)
    y = decode_audio(path, sr=sr).samples
    n = int(seconds * sr)
    lag, score = xcorr_lag(y[:n], x[:n], int(0.2 * sr))
    return {"beat_this_loader_sample_rate": int(xsr), "ffmpeg_vs_beat_this_offset_ms": round(1000 * lag / sr, 3),
            "correlation": round(score, 4), "lengths_seconds": [round(len(x) / sr, 3), round(len(y) / sr, 3)],
            "interpretation": "dodatni = ścieżka FFmpeg opóźniona względem timeline Beat This!"}


def pcm_placement(path, sha, beats, downs, accents, out_dir, sr=44100):
    import soundfile as sf
    music = metronome.decode_stereo(path, sr)
    res = {}
    for mode in ("metronome", "beats", "downbeats", "accents"):
        info = metronome.render(path, sha, mode, beats, downs, accents, sr=sr, music=music, out_dir=out_dir)
        y, ysr = sf.read(info["path"], dtype="float32")
        mono = y.mean(axis=1)
        events = metronome.events_for(mode, beats, downs, accents)
        clicks, positions = metronome.click_track(len(music), sr, events)
        if mode != "metronome":
            m = music.mean(axis=1)
            mask = np.ones(len(m), bool)
            for p in positions:
                mask[p:p + int(.05 * sr)] = False
            a = float(np.dot(mono[mask], m[mask]) / (np.dot(m[mask], m[mask]) + 1e-12))
            resid = mono - a * m
        else:
            resid = mono
        errs = []
        win = int(0.01 * sr)
        shape = metronome.click(sr, 1500)
        for p in positions[:: max(1, len(positions) // 200)]:
            lo, hi = max(0, p - win), min(len(resid), p + win + len(shape))
            seg = resid[lo:hi]
            ref = clicks[lo:hi]
            lag, _ = xcorr_lag(seg, ref, win)
            errs.append(lag)
        errs = np.abs(np.array(errs))
        res[mode] = {"wav": Path(info["path"]).name, "events": len(positions), "checked": int(len(errs)),
                     "max_abs_error_samples": int(errs.max()) if len(errs) else None,
                     "mean_abs_error_samples": round(float(errs.mean()), 3) if len(errs) else None, "sample_rate": sr}
    return res, music


def playback_loopback(wav_path, music_ref, clicks_ref, sr, click_times, start_s=30.0, seconds=8.0, volume=0.3):
    import soundcard as sc
    from PySide6.QtCore import QUrl, QTimer, QEventLoop
    from PySide6.QtWidgets import QApplication
    from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
    app = QApplication.instance() or QApplication([])
    player = QMediaPlayer()
    out = QAudioOutput()
    out.setVolume(volume)
    player.setAudioOutput(out)
    player.setSource(QUrl.fromLocalFile(str(wav_path)))
    loop = QEventLoop()
    QTimer.singleShot(1500, loop.quit)
    loop.exec()
    rec = {}
    spk = sc.default_speaker()
    mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
    rate = 48000

    def record():
        with mic.recorder(samplerate=rate, channels=2) as r:
            rec["t0"] = time.perf_counter()
            rec["data"] = r.record(numframes=int(rate * (seconds + 1.5)))
    positions = []
    player.setPosition(int(start_s * 1000))
    th = threading.Thread(target=record)
    th.start()
    time.sleep(0.3)
    player.play()
    t_play = time.perf_counter()
    timer = QTimer()
    timer.timeout.connect(lambda: positions.append((time.perf_counter(), player.position())))
    timer.start(20)
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()
    timer.stop()
    player.stop()
    th.join()
    data = rec["data"].mean(axis=1)
    import soxr
    m = soxr.resample(music_ref.astype(np.float32), sr, rate)
    c = soxr.resample(clicks_ref.astype(np.float32), sr, rate)
    a0 = int((start_s - 1.0) * rate)
    a1 = int((start_s + seconds + 2.0) * rate)
    m_seg, c_seg = m[a0:a1], c[a0:a1]
    # Where in the file does the recording begin? (align against music only)
    lag_m, score_m = xcorr_lag(m_seg, data, len(m_seg) - 1)
    # Remove music then align clicks
    idx = np.arange(len(data)) + lag_m
    valid = (idx >= 0) & (idx < len(m_seg))
    mm = np.zeros_like(data)
    mm[valid] = m_seg[idx[valid]]
    gain = float(np.dot(data[valid], mm[valid]) / (np.dot(mm[valid], mm[valid]) + 1e-12))
    resid = data - gain * mm
    lag_c, score_c = xcorr_lag(c_seg, resid, len(c_seg) - 1)
    rec_start_file_s = (a0 + lag_m) / rate
    # Per-click measurement: matched filter (click shape) on the music-removed
    # recording, peak searched ±15 ms around where the click must be if it is
    # in sync with the recorded music.
    from scipy.signal import hilbert
    shape = metronome.click(rate, 1500)
    mf = np.convolve(resid, shape[::-1], mode="full")[len(shape) - 1:]
    env = np.abs(hilbert(mf))
    win = int(0.015 * rate)
    offsets = []
    for tc in click_times:
        n = int(round(tc * rate)) - a0 - lag_m
        if win <= n < len(env) - win:
            seg = env[n - win:n + win + 1]
            if seg.max() > 4 * np.median(env):
                offsets.append((int(np.argmax(seg)) - win) / rate * 1000)
    pos = np.array(positions)
    report = {"loopback_device": spk.name, "sample_rate": rate, "played_from_seconds": start_s, "recorded_seconds": round(len(data) / rate, 2),
              "music_alignment_correlation": round(score_m, 3), "click_alignment_correlation": round(score_c, 3),
              "click_minus_music_offset_ms_global_xcorr": round(1000 * (lag_c - lag_m) / rate, 3),
              "per_click_offset_ms": {"clicks_detected": len(offsets),
                                      "median": round(float(np.median(offsets)), 3) if offsets else None,
                                      "mean_abs": round(float(np.mean(np.abs(offsets))), 3) if offsets else None,
                                      "max_abs": round(float(np.max(np.abs(offsets))), 3) if offsets else None,
                                      "values": [round(x, 3) for x in offsets]},
              "recording_start_in_file_seconds": round(rec_start_file_s, 4), "player_volume": volume}
    if len(pos) > 10:
        t = pos[:, 0] - rec["t0"]
        p = pos[:, 1] / 1000.0
        heard = rec_start_file_s + t  # file time audible at wall time t (relative to recorder start)
        k = (p > start_s + 0.3)
        lat = heard[k] - p[k]
        slope = float(np.polyfit(t[k], p[k], 1)[0]) if k.sum() > 5 else None
        report.update({"player_position_samples": int(k.sum()), "position_rate_vs_wall_clock": round(slope, 5) if slope else None,
                       "audible_minus_player_position_ms_median": round(1000 * float(np.median(lat)), 1),
                       "audible_minus_player_position_ms_p05_p95": [round(1000 * float(np.percentile(lat, 5)), 1),
                                                                     round(1000 * float(np.percentile(lat, 95)), 1)],
                       "note": "Wartość opisuje opóźnienie kursora GUI względem słyszalnego dźwięku (bufor urządzenia + "
                               "ziarnistość positionChanged); nie wpływa na zgodność klików z muzyką, bo są w tym samym strumieniu PCM."})
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("analysis", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--no-playback", action="store_true")
    a = ap.parse_args()
    d = json.loads(a.analysis.read_text(encoding="utf-8"))
    beats = d["beats"]["items"]
    downs = d["downbeats"]["items"]
    accents = [c["time"] for c in d["cut_candidates"]["items"] if c["kind"] == "strong_accent"]
    a.out.mkdir(parents=True, exist_ok=True)
    report = {"decoder": decoder_offset(a.audio)}
    report["pcm"], music = pcm_placement(a.audio, d["audio"]["sha256"], beats, downs, accents, a.out / "wav")
    if not a.no_playback:
        sr = 44100
        import soundfile as sf
        wav = next((a.out / "wav").glob("beats-*.wav"))
        events = metronome.events_for("beats", beats, downs, accents)
        clicks, _ = metronome.click_track(len(music), sr, events)
        report["playback_loopback"] = playback_loopback(wav, music.mean(axis=1), clicks, sr, beats)
    (a.out / "metronome_sync.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
