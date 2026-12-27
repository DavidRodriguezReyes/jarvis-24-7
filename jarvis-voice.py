#!/usr/bin/env python3
"""Voz local de Jarvis: sintetiza con SAPI (Pablo) y aplica un efecto metálico de comunicador.

Uso:
  python jarvis-voice.py --text-file <utf8.txt> --out <salida.wav> [--preset jarvis] [--intensity 1.0]
  python jarvis-voice.py --input <bruto.wav> --out <salida.wav> [--preset jarvis]
"""

import argparse
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))

PRESETS = {
    # Metálico, algo más grave, filtro de comunicador y eco sutil (estilo Jarvis).
    "jarvis": {
        "pitch": -1.5,
        "hp": 150, "lp": 4700,
        "peaks": [(2400, 5.0, 5.0), (3500, 3.0, 7.0), (620, -2.0, 3.0)],
        "mods": [(58, 0.30, 0.0), (146, 0.08, 1.1)],
        "comb": [(2.4, 0.16), (4.9, 0.10), (7.3, 0.06)],
        "crush": 0.22,
        "drive": 1.25,
        "echo": (0.088, 0.16),
        "reverb": 0.07,
    },
    # Comunicación por radio más limpia y hablada.
    "radio": {
        "pitch": -0.5,
        "hp": 290, "lp": 3500,
        "peaks": [(2100, 3.5, 4.0), (340, 2.0, 2.5)],
        "mods": [],
        "comb": [(3.1, 0.06)],
        "crush": 0.16,
        "drive": 1.45,
        "echo": (0.065, 0.06),
        "reverb": 0.04,
    },
    # Más profundo y sintético.
    "deep": {
        "pitch": -3.5,
        "hp": 120, "lp": 3900,
        "peaks": [(1900, 4.0, 5.0), (3100, 4.5, 7.0), (500, -2.5, 3.0)],
        "mods": [(44, 0.42, 0.0), (118, 0.12, 0.7)],
        "comb": [(2.9, 0.22), (6.1, 0.14)],
        "crush": 0.36,
        "drive": 1.55,
        "echo": (0.11, 0.22),
        "reverb": 0.10,
    },
    # Sin efecto, solo limpieza y normalización (para comparar).
    "natural": {},
}


def read_wav(path):
    with wave.open(path, "rb") as w:
        channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(frames)
    if width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    elif width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0
    else:
        raise ValueError(f"Formato WAV no soportado: {width} bytes")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def write_wav(path, audio, rate):
    pcm = np.clip(audio, -1.0, 1.0)
    pcm = np.round(pcm * 32767.0).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(pcm.shape[1] if pcm.ndim == 2 else 1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def spectral_eq(x, rate, hp=0, lp=0, peaks=()):
    n = len(x)
    size = 1 << (n - 1).bit_length()
    freqs = np.fft.rfftfreq(size, 1.0 / rate)
    response = np.ones_like(freqs)
    if hp > 0:
        response /= np.sqrt(1.0 + (hp / np.maximum(freqs, 1.0)) ** 4)
    if lp > 0:
        response /= np.sqrt(1.0 + (freqs / lp) ** 6)
    for center, db, q in peaks:
        width = max(center / q, 20.0)
        response *= 10.0 ** ((db / 20.0) * np.exp(-0.5 * ((freqs - center) / width) ** 2))
    return np.fft.irfft(np.fft.rfft(x, size) * response, size)[:n]


def time_stretch(x, ratio, rate):
    """WSOLA ligero: cambia la duración sin alterar el tono."""
    target = max(1, int(round(len(x) * ratio)))
    if abs(ratio - 1.0) < 0.01:
        if ratio < 1.0:
            return x[:target]
        return np.pad(x, (0, target - len(x)))
    win = int(0.040 * rate)
    win -= win % 2
    hop_a = win // 2
    hop_s = max(1, int(round(hop_a * ratio)))
    window = np.hanning(win)
    out = np.zeros(target + win)
    norm = np.zeros(target + win)
    search = max(1, int(0.010 * rate))
    step = max(1, rate // 1000)
    pos_a, pos_s, prev_tail = 0, 0, None
    while pos_s < target:
        if prev_tail is None or len(x) < win:
            best = min(pos_a, max(0, len(x) - win))
        else:
            lo = max(0, pos_a - search)
            hi = min(len(x) - win, pos_a + search)
            best, score = lo, -np.inf
            for p in range(lo, hi + 1, step):
                dot = float(np.dot(x[p:p + len(prev_tail)], prev_tail))
                if dot > score:
                    score, best = dot, p
        frame = x[best:best + win]
        if len(frame) < win:
            frame = np.pad(frame, (0, win - len(frame)))
        seg = frame * window
        out[pos_s:pos_s + win] += seg
        norm[pos_s:pos_s + win] += window
        prev_tail = seg[hop_s:]
        pos_a = best + hop_a
        pos_s += hop_s
    return out[:target] / np.maximum(norm[:target], 1e-6)


def pitch_shift(x, rate, semitones):
    if abs(semitones) < 0.05:
        return x
    factor = 2.0 ** (semitones / 12.0)
    slower = np.interp(
        np.linspace(0, len(x) - 1, max(1, int(round(len(x) / factor)))),
        np.arange(len(x)), x,
    )
    return time_stretch(slower, len(x) / len(slower), rate)


def reverb_tail(n, rate, seed, cutoff=3200):
    rng = np.random.default_rng(seed)
    ir = rng.standard_normal(n) * np.exp(-6.5 * np.arange(n) / max(1, n))
    ir = spectral_eq(ir, rate, hp=180, lp=cutoff)
    return ir / (np.sqrt(np.sum(ir ** 2)) + 1e-9)


def convolve(x, ir):
    size = 1 << (len(x) + len(ir) - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)[:len(x)]


def apply_effect(x, rate, preset="jarvis", intensity=1.0):
    cfg = PRESETS.get(preset, PRESETS["jarvis"])
    k = float(np.clip(intensity, 0.0, 2.0))
    if preset == "natural":
        x = spectral_eq(x, rate, hp=90, lp=8000)
        return np.column_stack([x, x])

    # 1. Limpieza previa y recorte de silencios.
    x = spectral_eq(x, rate, hp=80, lp=9000)
    above = np.flatnonzero(np.abs(x) > 0.004)
    if len(above):
        pad = int(0.035 * rate)
        x = x[max(0, above[0] - pad):min(len(x), above[-1] + pad)]

    # 2. Bajada ligera de tono conservando la duración.
    x = pitch_shift(x, rate, cfg["pitch"] * min(k, 1.25))

    # 3. Filtro de canal de comunicaciones y resonancias metálicas.
    peaks = [(f, db * k, q) for f, db, q in cfg["peaks"]]
    x = spectral_eq(x, rate, hp=cfg["hp"], lp=cfg["lp"], peaks=peaks)

    # 4. Modulación en anillo: da el timbre robótico/metálico.
    t = np.arange(len(x)) / rate
    mod = np.ones_like(t)
    for freq, depth, phase in cfg["mods"]:
        mod -= min(depth * k, 0.6) * (0.5 + 0.5 * np.sin(2 * np.pi * freq * t + phase))
    x *= mod

    # 5. Peines cortos (resonancia metálica).
    for delay_ms, gain in cfg["comb"]:
        d = max(1, int(delay_ms * rate / 1000))
        if d < len(x):
            x[d:] += (gain * k) * x[:-d]

    # 6. Pequeño "grit" digital + saturación suave.
    crush = min(cfg["crush"] * k, 0.75)
    if crush > 0:
        step = 2
        held = np.repeat(x[::step], step)[:len(x)]
        levels = 64
        held = np.round(held * levels) / levels
        x = (1.0 - crush) * x + crush * held
    x = np.tanh(x * cfg["drive"] * (0.6 + 0.4 * k))

    # 7. Eco corto y reverb muy sutil, con apertura estéreo.
    delay_s, echo_mix = cfg["echo"]
    d = max(1, int(delay_s * rate))
    wet_echo = np.zeros_like(x)
    wet_echo[d:] = spectral_eq(x[:-d], rate, lp=2600)
    wet_echo[d * 2:] += 0.45 * spectral_eq(x[:-d * 2], rate, lp=2000) if d * 2 < len(x) else 0
    x = x + (echo_mix * k) * wet_echo / (1.0 + echo_mix * k)

    n_ir = int(0.34 * rate)
    ir_l = reverb_tail(n_ir, rate, 11)
    ir_r = reverb_tail(n_ir, rate, 29)
    wet = min(0.22, cfg["reverb"] * k)
    left = (1.0 - wet) * x + wet * convolve(x, ir_l)
    right = (1.0 - wet) * x + wet * convolve(x, ir_r)
    haas = max(1, int(0.00035 * rate))
    right[haas:] = 0.85 * right[haas:] + 0.15 * right[:-haas]

    stereo = np.column_stack([left, right])

    # 8. Puerta de ruido, limitador y fundidos para evitar clics.
    env = np.max(np.abs(stereo), axis=1)
    gate = np.clip((env - 0.002) / 0.010, 0.0, 1.0)
    stereo *= gate[:, None]
    peak = float(np.max(np.abs(stereo)))
    if peak > 1e-6:
        stereo *= 0.88 / peak
    stereo = np.tanh(stereo * 1.15) / np.tanh(1.15)
    fade = min(int(0.012 * rate), len(stereo) // 4)
    if fade > 1:
        ramp = np.linspace(0, 1, fade)
        stereo[:fade] *= ramp[:, None]
        stereo[-fade:] *= ramp[::-1, None]
    return stereo


def synthesize(text, wav_path):
    """Voz neural si hay red; si no, SAPI de Windows totalmente offline."""
    try:
        import asyncio
        import edge_tts
        import imageio_ffmpeg
        import subprocess

        with tempfile.TemporaryDirectory(prefix="jarvis-edge-") as td:
            mp3 = os.path.join(td, "voz.mp3")
            voice = os.environ.get("EDGE_VOICE", "es-ES-AlvaroNeural")
            asyncio.run(edge_tts.Communicate(text, voice, rate="-6%", pitch="-4Hz").save(mp3))
            subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
                 "-i", mp3, "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", wav_path],
                check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
        return
    except Exception:
        pass
    synthesize_sapi(text, wav_path)


def synthesize_sapi(text, wav_path):
    ps1 = os.path.join(HERE, "jarvis-say-raw.ps1")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as f:
        f.write(text)
        text_path = f.name
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
             "-File", ps1, "-TextFile", text_path, "-WavFile", wav_path],
            check=True, timeout=120,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
    finally:
        try:
            os.unlink(text_path)
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--text-file")
    parser.add_argument("--input")
    parser.add_argument("--out", required=True)
    parser.add_argument("--preset", default="jarvis", choices=sorted(PRESETS))
    parser.add_argument("--intensity", type=float, default=1.0)
    args = parser.parse_args()
    if not args.text_file and not args.input:
        parser.error("Indica --text-file o --input")

    tmp = None
    try:
        if args.text_file:
            with open(args.text_file, "r", encoding="utf-8") as f:
                text = f.read().strip()
            if not text:
                raise ValueError("Texto vacío")
            fd, tmp = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            synthesize(text, tmp)
            source = tmp
        else:
            source = args.input
        x, rate = read_wav(source)
        result = apply_effect(x, rate, args.preset, args.intensity)
        write_wav(args.out, result, rate)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Error de voz: {exc}", file=sys.stderr)
        sys.exit(1)
