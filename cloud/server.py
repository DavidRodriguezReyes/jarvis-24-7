"""Jarvis Cloud: interfaz privada, voz neural y asistente compartido con Windows."""

import asyncio
import hashlib
import hmac
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from flask import Flask, Response, jsonify, redirect, request, send_from_directory, session
from markupsafe import escape
from werkzeug.middleware.proxy_fix import ProxyFix

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from cloud.accounts import AssistantError, SLUG, callback_path, open_store, set_value, setting
from cloud.assistant import PRESETS, run
from cloud.conversation import model_names

DATA_DIR = Path(os.getenv("JARVIS_DATA_DIR") or Path(__file__).parent / "data")
UI_DIR = ROOT / "jarvis-web"
VOICE_CACHE = DATA_DIR / "voice-cache"
VOICE_CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)


def installation_value(key, generate):
    with closing(open_store(DATA_DIR)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        value = setting(db, key)
        if not value:
            value = generate()
            set_value(db, key, value)
        return value


PIN = os.getenv("JARVIS_PIN") or installation_value("pin", lambda: f"{secrets.randbelow(1000000):06d}")
if not os.getenv("JARVIS_PIN"):
    print(f"[JARVIS] PIN generado: {PIN}", flush=True)
PIN_HASH = hashlib.sha256(PIN.encode()).digest()
app = Flask(__name__, static_folder=None)
app.secret_key = os.getenv("JARVIS_SECRET") or installation_value("session_secret", lambda: secrets.token_hex(32))
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.getenv("JARVIS_PUBLIC_URL", "").startswith("https://"),
                  MAX_CONTENT_LENGTH=2 * 1024 * 1024)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
ATTEMPTS = {}


def result(op, args=None):
    with closing(run(DATA_DIR, op, args or {})) as items:
        return next(items)


def body():
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise AssistantError("Se requiere un objeto JSON.")
    return value


@app.errorhandler(AssistantError)
def request_error(error):
    return jsonify(error=str(error)), error.status


@app.before_request
def require_pin():
    if request.path in ("/", "/health", "/manifest.webmanifest", "/icon.svg", "/icon-192.png",
                        "/icon-512.png", "/sw.js", "/dialogue.js", "/api/session", "/api/login"):
        return None
    if not session.get("auth"):
        return jsonify(error="Desbloquea Jarvis con tu PIN."), 401
    return None


@app.get("/health")
def health():
    models = model_names(False)
    return jsonify(ok=True, ai=models[0][0] if models else None, voice="edge-tts+jarvis-dsp")


@app.get("/api/session")
def api_session():
    return jsonify(authenticated=bool(session.get("auth")))


@app.post("/api/login")
def api_login():
    ip, now = request.remote_addr, time.monotonic()
    attempts, last = ATTEMPTS.get(ip, (0, 0))
    if now - last >= 60:
        attempts = 0
    if attempts >= 8:
        return jsonify(error="Demasiados intentos. Espera un minuto."), 429
    if hmac.compare_digest(hashlib.sha256(str(body().get("pin", "")).encode()).digest(), PIN_HASH):
        session["auth"] = True
        ATTEMPTS.pop(ip, None)
        return jsonify(ok=True)
    ATTEMPTS[ip] = (attempts + 1, now)
    return jsonify(error="PIN incorrecto."), 401


@app.post("/api/logout")
def api_logout():
    session.clear()
    return jsonify(ok=True)


PIN_GATE = """
<dialog id="pinGate" style="border:1px solid #8c5c12;border-radius:20px;padding:24px;color:#ffd27a;background:#090e17">
  <form id="pinForm"><h2>Jarvis · acceso privado</h2>
    <label>PIN <input id="pinInput" type="password" inputmode="numeric" required autofocus></label>
    <button>Desbloquear</button><p id="pinError" role="alert"></p>
  </form>
</dialog>
<script>
  const gate=document.getElementById('pinGate');gate.showModal();
  document.getElementById('pinForm').onsubmit=async e=>{
    e.preventDefault();
    try {
      const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({pin:document.getElementById('pinInput').value})});
      if(r.ok){location.reload();return}
      document.getElementById('pinError').textContent=(await r.json()).error;
    }catch{document.getElementById('pinError').textContent='No hay conexión con Jarvis.'}
    document.getElementById('pinInput').select();
  };
  gate.addEventListener('cancel',e=>e.preventDefault());
</script>
"""


@app.get("/")
def index():
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    if not session.get("auth"):
        html = html.replace("</body>", PIN_GATE + "</body>")
    return Response(html, mimetype="text/html", headers={"Cache-Control": "no-store, must-revalidate"})


@app.get("/<path:asset>")
def static_asset(asset):
    res = send_from_directory(UI_DIR, asset)
    if asset == "sw.js":
        res.headers["Cache-Control"] = "no-store"
    return res


@app.get("/api/status")
@app.get("/api/briefing")
@app.route("/api/voice", methods=["GET", "POST"])
@app.post("/api/teach")
@app.post("/api/location")
@app.post("/api/google/client")
@app.post("/api/spotify/client")
@app.post("/api/apps")
def assistant_api():
    return jsonify(result(request.path[5:].replace("/", "_"), body() if request.method == "POST" else {}))


@app.post("/api/chat")
@app.post("/api/chat/stream")
def api_chat():
    data = body()
    text = str(data.get("text") or "").strip()[:4000]
    if not text:
        raise AssistantError("Escribe un mensaje.")
    events = run(DATA_DIR, "chat", {"text": text, "timezone": data.get("timezone"), "offset": data.get("offset")})
    if request.path.endswith("/stream"):
        def lines():
            try:
                for event in events:
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            except Exception:
                app.logger.exception("No se pudo completar la conversación")
                yield json.dumps({"error": "No se pudo completar la respuesta."}) + "\n"
            finally:
                events.close()
        return Response(lines(), mimetype="application/x-ndjson",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    for event in events:
        if event.get("done"):
            return jsonify({k: v for k, v in event.items() if k != "done"})


@app.route("/api/activity", methods=["GET", "POST"])
def activity():
    return jsonify(state="idle") if request.method == "GET" else jsonify(ok=True)


def callback_url(provider):
    base = os.getenv("JARVIS_PUBLIC_URL") or request.host_url
    return base.rstrip("/") + callback_path(provider)


@app.get("/api/<provider>/connect")
def connect(provider):
    if not SLUG.fullmatch(provider):
        raise AssistantError("Servicio desconocido.", 404)
    auth = result("authorize", {"provider": provider, "redirect": callback_url(provider)})
    session[provider + "_state"] = auth["state"]
    return redirect(auth["url"])


@app.get("/oauth/callback", defaults={"provider": "google"})
@app.get("/oauth/<provider>/callback")
def callback(provider):
    try:
        result("callback", {"provider": provider, "redirect": callback_url(provider), "state": request.args.get("state"),
                            "browser_state": session.pop(provider + "_state", ""), "code": request.args.get("code")})
    except AssistantError as error:
        return Response(f'<meta name="viewport" content="width=device-width"><p>{escape(str(error))}</p>'
                        '<a href="/?ajustes">Volver a los ajustes de Jarvis</a>', status=error.status,
                        mimetype="text/html", headers={"Cache-Control": "no-store"})
    return redirect("/?ajustes")


@app.post("/api/<provider>/disconnect")
def disconnect(provider):
    body()
    return jsonify(result("disconnect", {"provider": provider}))


@lru_cache(maxsize=1)
def voice_engine():
    spec = importlib.util.spec_from_file_location("jarvis_voice", ROOT / "jarvis-voice.py")
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    return engine


def synth_neural(text, preset, intensity):
    import edge_tts
    import imageio_ffmpeg

    voice = os.getenv("EDGE_VOICE") or "es-ES-AlvaroNeural"
    key = hashlib.sha256(f"{voice}|{text}|{preset}|{intensity:.2f}".encode()).hexdigest()[:24]
    cached = VOICE_CACHE / (key + ".wav")
    try:
        return cached.read_bytes()
    except FileNotFoundError:
        pass
    with tempfile.TemporaryDirectory(prefix="jarvis-speak-", dir=VOICE_CACHE) as tmp:
        mp3, raw, wav = (Path(tmp) / name for name in ("voz.mp3", "bruto.wav", "voz.wav"))
        try:
            asyncio.run(edge_tts.Communicate(text, voice, rate="-6%", pitch="-4Hz").save(str(mp3)))
        except Exception:
            from gtts import gTTS
            gTTS(text=text, lang="es").save(str(mp3))
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", mp3,
                        "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", raw], check=True, timeout=60)
        engine = voice_engine()
        samples, rate = engine.read_wav(raw)
        engine.write_wav(wav, engine.apply_effect(samples, rate, preset, intensity), rate)
        audio = wav.read_bytes()
        try:
            wav.replace(cached)
            for old in sorted(VOICE_CACHE.glob("*.wav"), key=os.path.getmtime)[:-40]:
                old.unlink(missing_ok=True)
        except OSError:
            pass
        return audio


@app.post("/api/speak")
def api_speak():
    data = body()
    text = str(data.get("text") or "").strip()[:2000]
    if not text:
        raise AssistantError("No hay texto para hablar.")
    v = result("voice")
    preset = data.get("preset") if data.get("preset") in PRESETS else v["preset"]
    try:
        intensity = float(data.get("intensity", v["intensity"]))
    except (ValueError, TypeError):
        intensity = v["intensity"]
    try:
        audio = synth_neural(text, preset, min(2, max(0, intensity)))
    except Exception:
        raise AssistantError("No pude preparar el efecto de voz.", 503) from None
    return Response(audio, mimetype="audio/wav", headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 8090)), threaded=True)
