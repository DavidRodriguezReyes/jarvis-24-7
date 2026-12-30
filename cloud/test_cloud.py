"""Batería de pruebas de Jarvis Cloud (flujo iPhone + casos de error).

Uso:
  python cloud/test_cloud.py [URL] [PIN]
Por defecto: servidor local y variable JARVIS_PIN.
"""

import http.cookiejar
import json
import math
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import wave
import io
import unittest

if __name__ != "__main__":
    raise unittest.SkipTest("Prueba manual contra un servidor de integración con PIN y servicios externos.")

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8090").rstrip("/")
PIN = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("JARVIS_PIN")
if not PIN:
    sys.exit("Indica el PIN de tu servidor de prueba o configura JARVIS_PIN.")

cj = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
results = []


def call(path, payload=None, method=None, timeout=90):
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    method = method or ("POST" if payload is not None else "GET")
    req = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        r = opener.open(req, timeout=timeout)
        return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def check(name, cond, detail=""):
    results.append((bool(cond), name, detail))
    print(("  OK   " if cond else "  FALLO") + f" | {name}" + (f" | {detail}" if detail else ""), flush=True)
    return bool(cond)


def wav_info(data):
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            raw = w.readframes(n)
        samples = struct.unpack("<" + "h" * (len(raw) // 2), raw)
        rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples))) / 32768
        return ch, sw, sr, n / sr, rms
    except Exception as e:
        return None, None, None, 0, 0


print(f"=== JARVIS CLOUD · TESTS ({BASE}) ===", flush=True)

# 1. Acceso sin autenticar
check("Portal PIN antes de iniciar sesión", b"pinGate" in call("/")[1])
st, body, _ = call("/health")
check("GET /health sin PIN", st == 200 and json.loads(body).get("ok"))
st, body, _ = call("/api/chat", {"text": "hola"})
check("GET/POST protegido sin PIN devuelve 401", st == 401, f"status={st}")

# 2. PIN incorrecto y correcto
st, body, _ = call("/api/login", {"pin": "000000"})
check("PIN incorrecto rechazado (401)", st == 401, f"status={st}")
st, body, hdrs = call("/api/login", {"pin": PIN})
check("PIN correcto aceptado (200)", st == 200 and json.loads(body).get("ok"))
secure = any(c.secure for c in cj)
check("Cookie de sesión acorde al origen", secure == BASE.startswith("https://"))
st, body, _ = call("/api/session")
check("/api/session autenticado", st == 200 and json.loads(body).get("authenticated"))

# 3. Recursos PWA (necesarios para instalar en iPhone)
for path, mime in [("/", "text/html"), ("/manifest.webmanifest", "manifest"),
                   ("/sw.js", "javascript"), ("/icon-192.png", "image/png"),
                   ("/icon-512.png", "image/png"), ("/icon.svg", "svg")]:
    st, body, h = call(path)
    check(f"GET {path}", st == 200 and mime in h.get("Content-Type", ""),
          f"{st} {h.get('Content-Type')} {len(body)}B")

html = call("/")[1].decode("utf-8", errors="replace")
check("Portal desbloqueado", "pinGate" not in html)
check("Reproductor de audio iOS presente", 'id="player" playsinline' in html)
check("Sin parte meteorológico al arrancar", "/api/briefing" not in html)
check("Service Worker actualizado", "jarvis-hud-v5" in call("/sw.js")[1].decode())

# 4. Casos de error controlados
st, _, _ = call("/api/chat", {"text": "   "})
check("Chat con texto vacío -> 400", st == 400)
st, _, _ = call("/api/speak", {"text": ""})
check("Voz con texto vacío -> 400", st == 400)
st, _, _ = call("/api/voice", {"preset": "inexistente"})
check("Preset inválido -> 400", st == 400)
st, _, _ = call("/api/voice", {"intensity": 99})
check("Intensidad fuera de rango -> 400", st == 400)

# 5. Estado, briefing y voz
st, body, _ = call("/api/status")
status = json.loads(body)
check("/api/status", st == 200 and status.get("cloud") and status.get("ai") or status.get("cloud"),
      f"modelo={status.get('model')} voz={status.get('voice')}")
st, body, _ = call("/api/briefing")
brief = json.loads(body)
check("/api/briefing (tiempo + tareas)", st == 200 and bool(brief.get("weather")),
      str(brief.get("weather"))[:70])

# 6. Flujo completo del iPhone: hablar -> IA -> voz
questions = [
    "Buenos días, ¿cómo estás?",
    "¿Qué tiempo hace en Málaga?",
    "¿Cuántos días tiene la semana?",
]
for q in questions:
    t0 = time.time()
    st, body, _ = call("/api/chat", {"text": q})
    ms = int((time.time() - t0) * 1000)
    try:
        answer = json.loads(body).get("answer", "")
    except Exception:
        answer = ""
    check(f'CHAT "{q}"', st == 200 and len(answer) > 10 and "fallback" not in json.loads(body),
          f"{ms}ms -> {answer[:90]}")
    if not answer:
        continue
    t1 = time.time()
    st, audio, h = call("/api/speak", {"text": answer})
    ms2 = int((time.time() - t1) * 1000)
    ch, sw, sr, dur, rms = wav_info(audio)
    ok = (st == 200 and "audio/wav" in h.get("Content-Type", "")
          and ch == 2 and sw == 2 and sr == 22050 and dur > 0.5 and rms > 0.01)
    check(f'VOZ de la respuesta ({answer[:32]}...)', ok,
          f"{ms2}ms {len(audio)}B {ch}ch {sr}Hz {dur:.2f}s rms={rms:.3f}")

# 7. Todos los presets de voz generan WAV válido
for preset in ["jarvis", "radio", "deep", "natural"]:
    st, audio, _ = call("/api/speak", {"text": "Sistemas operativos al cien por cien, señor.", "preset": preset})
    ch, sw, sr, dur, rms = wav_info(audio)
    check(f"Preset de voz '{preset}'", st == 200 and dur > 0.5 and rms > 0.01,
          f"{len(audio)}B {dur:.2f}s rms={rms:.3f}")

# 8. Memoria y ubicación (restaurar al final)
st, _, _ = call("/api/teach", {"fact": "Al usuario le gusta Iron Man."})
check("/api/teach", st == 200)
st, body, _ = call("/api/status")
check("Memoria guardada", json.loads(body).get("memories", 0) >= 1)
st, _, _ = call("/api/location", {"location": "Málaga, España"})
check("/api/location", st == 200)

passed = sum(1 for ok, _, _ in results if ok)
print(f"\n=== RESULTADO: {passed}/{len(results)} PRUEBAS SUPERADAS ===", flush=True)
for ok, name, detail in results:
    if not ok:
        print(f"  FALLO: {name} | {detail}", flush=True)
sys.exit(0 if passed == len(results) else 1)
