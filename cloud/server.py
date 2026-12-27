"""Jarvis Cloud: servidor 24/7 para el iPhone, con voz neural + efecto Jarvis metálico.

Variables de entorno:
  JARVIS_PIN           PIN de acceso (si falta, se genera uno y se muestra en el log)
  JARVIS_SECRET        Clave de sesión (recomendable en producción)
  JARVIS_PUBLIC_URL    URL pública, p. ej. https://jarvis-xxxx.onrender.com
  JARVIS_DATA_DIR      Carpeta de configuración (por defecto ./cloud/data)
  GEMINI_API_KEY       Clave de Google AI Studio
  GEMINI_MODEL         gemini-3.5-flash-lite (por defecto, con fallback a 3.1-flash-lite)
  OPENAI_API_KEY       Clave OpenAI / Groq / OpenRouter
  OPENAI_BASE_URL      https://api.openai.com/v1 (o https://api.groq.com/openai/v1)
  OPENAI_MODEL         gpt-4o-mini (por defecto)
  EDGE_VOICE           es-ES-AlvaroNeural (por defecto)
  GOOGLE_CLIENT_JSON   JSON OAuth de Google como cadena (opcional)
"""

import asyncio
import hashlib
import hmac
import importlib.util
import json
import os
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from flask import Flask, Response, jsonify, redirect, request, send_file, session
from werkzeug.middleware.proxy_fix import ProxyFix

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("jarvis_voice", os.path.join(ROOT, "jarvis-voice.py"))
jarvis_voice = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jarvis_voice)  # mismo DSP que la versión local

DATA_DIR = os.environ.get("JARVIS_DATA_DIR") or os.path.join(os.path.dirname(__file__), "data")
UI_DIR = os.path.join(ROOT, "jarvis-web")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
CLIENT_PATH = os.path.join(DATA_DIR, "google-client.json")
PRESETS = sorted(jarvis_voice.PRESETS)
VOICE_PRESETS = ["jarvis", "radio", "deep", "natural"]
os.makedirs(DATA_DIR, exist_ok=True)

PIN = os.environ.get("JARVIS_PIN") or "".join(str(secrets.randbelow(10)) for _ in range(6))
if not os.environ.get("JARVIS_PIN"):
    print(f"[JARVIS] PIN generado: {PIN}", flush=True)
PIN_HASH = hashlib.sha256(PIN.encode()).hexdigest()

app = Flask(__name__, static_folder=None)
app.secret_key = os.environ.get("JARVIS_SECRET") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("JARVIS_PUBLIC_URL", "").startswith("https://"),
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
VOICE_CACHE = os.path.join(DATA_DIR, "voice-cache")
os.makedirs(VOICE_CACHE, exist_ok=True)

ATTEMPTS = {}


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    cfg.setdefault("memories", [])
    cfg.setdefault("google", None)
    cfg.setdefault("location", "Málaga, España")
    voice = cfg.get("voice") or {}
    if voice.get("preset") not in VOICE_PRESETS:
        voice = {"preset": "jarvis", "intensity": 1.0}
    try:
        voice["intensity"] = min(2.0, max(0.0, float(voice.get("intensity", 1.0))))
    except (TypeError, ValueError):
        voice["intensity"] = 1.0
    cfg["voice"] = voice
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def public_url():
    return (os.environ.get("JARVIS_PUBLIC_URL") or request.host_url.rstrip("/")).rstrip("/")


def http_json(url, method="GET", data=None, headers=None, timeout=30):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail).get("error", {}).get("message", detail)
        except Exception:
            pass
        raise RuntimeError(f"Error del servicio de IA: {detail[:300]}") from e


def google_client():
    env_json = os.environ.get("GOOGLE_CLIENT_JSON")
    if env_json:
        try:
            raw = json.loads(env_json)
            return raw.get("installed") or raw.get("web") or raw
        except Exception:
            pass
    try:
        with open(CLIENT_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
            return raw.get("installed") or raw.get("web") or raw
    except Exception:
        return None


def google_token(cfg):
    token = cfg.get("google") or {}
    if not token.get("refresh_token"):
        raise RuntimeError("Primero conecta tu cuenta de Google desde Ajustes.")
    if token.get("expires_at", 0) > time.time() + 60:
        return token["access_token"]
    client = google_client()
    if not client:
        raise RuntimeError("No hay cliente OAuth de Google configurado.")
    form = urllib.parse.urlencode({
        "client_id": client["client_id"], "client_secret": client["client_secret"],
        "refresh_token": token["refresh_token"], "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=form,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as response:
        data = json.loads(response.read().decode())
    cfg["google"].update(access_token=data["access_token"],
                         expires_at=time.time() + data.get("expires_in", 3600))
    save_config(cfg)
    return data["access_token"]


def google_api(cfg, url):
    token = google_token(cfg)
    data = http_json(url, headers={"Authorization": f"Bearer {token}"})
    return data


def google_context(cfg, text):
    lower = text.lower()
    if not cfg.get("google"):
        return None
    if re_word(lower, r"correo|email|gmail|mensaje"):
        q = "is:unread" if re_word(lower, r"no leído|sin leer") else "newer_than:14d"
        params = urllib.parse.urlencode({"maxResults": 5, "q": q})
        list_ = google_api(cfg, f"https://gmail.googleapis.com/gmail/v1/users/me/messages?{params}")
        msgs = [google_api(cfg, f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{m['id']}?format=metadata&metadataHeaders=From&metadataHeaders=Subject")
                for m in (list_.get("messages") or [])[:5]]
        return "Correos recientes: " + json.dumps([{"snippet": m.get("snippet"), "headers": m.get("payload", {}).get("headers")} for m in msgs], ensure_ascii=False)
    if re_word(lower, r"calendario|calendar|evento|agenda|cita"):
        now = time.time()
        params = urllib.parse.urlencode({
            "maxResults": 15, "orderBy": "startTime", "singleEvents": "true",
            "timeMin": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            "timeMax": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 14 * 86400)),
        })
        data = google_api(cfg, f"https://www.googleapis.com/calendar/v3/calendars/primary/events?{params}")
        return "Eventos próximos: " + json.dumps([{"summary": e.get("summary"), "start": (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date")} for e in data.get("items", [])], ensure_ascii=False)
    if re_word(lower, r"recordatorio|tarea|pendiente|tasks"):
        return tasks_for_today(cfg)["text"]
    return None


def re_word(text, pattern):
    import re
    return bool(re.search(pattern, text))


def tasks_for_today(cfg):
    if not cfg.get("google"):
        return {"text": "Conecta Google para consultar las tareas de hoy.", "connected": False}
    today = time.strftime("%Y-%m-%d")
    lists = google_api(cfg, "https://tasks.googleapis.com/tasks/v1/users/@me/lists")
    items = []
    for lst in lists.get("items") or []:
        data = google_api(cfg, f"https://tasks.googleapis.com/tasks/v1/lists/{urllib.parse.quote(lst['id'])}/tasks?showCompleted=false&maxResults=100")
        items += [t["title"] for t in data.get("items", [])
                  if t.get("status") != "completed" and (t.get("due") or "")[:10] == today]
    return {"text": ("Tareas de hoy: " + "; ".join(items) + ".") if items else "No tienes tareas de Google Tasks para hoy.",
            "connected": True, "items": items}


def create_reminder(cfg, title, due_text):
    lists = google_api(cfg, "https://tasks.googleapis.com/tasks/v1/users/@me/lists")
    lst = (lists.get("items") or [None])[0]
    if not lst:
        token = google_token(cfg)
        req = urllib.request.Request("https://tasks.googleapis.com/tasks/v1/users/@me/lists",
                                     data=json.dumps({"title": "Jarvis"}).encode(),
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                     method="POST")
        with urllib.request.urlopen(req, timeout=20) as response:
            lst = json.loads(response.read().decode())
    due = None
    if due_text:
        import datetime
        day = datetime.date.today() + datetime.timedelta(days=1 if due_text == "mañana" else 0)
        if due_text not in ("hoy", "mañana"):
            try:
                day = datetime.date.fromisoformat(due_text)
            except ValueError:
                day = None
        if day:
            due = f"{day.isoformat()}T00:00:00.000Z"
    token = google_token(cfg)
    body = json.dumps({"title": title, **({"due": due} if due else {})}).encode()
    req = urllib.request.Request(f"https://tasks.googleapis.com/tasks/v1/lists/{urllib.parse.quote(lst['id'])}/tasks",
                                 data=body, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.loads(response.read().decode())


WEATHER_ES = {
    0: "despejado", 1: "mayormente despejado", 2: "parcialmente nublado", 3: "nublado",
    45: "niebla", 51: "llovizna ligera", 61: "lluvia ligera", 63: "lluvia", 65: "lluvia intensa",
    71: "nieve ligera", 75: "nieve intensa", 80: "chubascos", 95: "tormenta",
}


def weather_for(city):
    if not city:
        return "Indícame una ciudad para consultar el tiempo."
    search = http_json("https://geocoding-api.open-meteo.com/v1/search?name="
                       + urllib.parse.quote(city) + "&count=1&language=es&format=json")
    place = (search.get("results") or [None])[0]
    if not place:
        return f"No encontré la ubicación “{city}”."
    params = urllib.parse.urlencode({
        "latitude": place["latitude"], "longitude": place["longitude"],
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m",
        "timezone": "auto",
    })
    data = http_json(f"https://api.open-meteo.com/v1/forecast?{params}")
    cur = data.get("current") or {}
    desc = WEATHER_ES.get(cur.get("weather_code"), "condiciones variables")
    return (f"{place['name']}{', ' + place['admin1'] if place.get('admin1') else ''}: {desc}, "
            f"{round(cur.get('temperature_2m', 0))} °C (sensación {round(cur.get('apparent_temperature', 0))} °C), "
            f"viento {round(cur.get('wind_speed_10m', 0))} km/h.")


def ai_provider():
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return None


def ai_chat(system, text):
    provider = ai_provider()
    if provider == "gemini":
        models = [os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"temperature": 0.6, "maxOutputTokens": 600},
        }
        last_error = None
        for model in dict.fromkeys(models):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(os.environ['GEMINI_API_KEY'])}"
            for _ in range(2):
                try:
                    data = http_json(url, "POST", body, timeout=20)
                    answer = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "").strip()
                    if answer:
                        return answer
                    last_error = RuntimeError("Respuesta vacía del modelo")
                except Exception as e:
                    last_error = e
        raise RuntimeError(str(last_error))
    if provider == "openai":
        base = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        model = os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
        data = http_json(base + "/chat/completions", "POST", {
            "model": model, "temperature": 0.6, "max_tokens": 600,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
        }, headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    raise RuntimeError("Configura GEMINI_API_KEY o OPENAI_API_KEY en el servidor cloud.")


def synth_neural(text, preset, intensity):
    import edge_tts
    import imageio_ffmpeg

    voice = os.environ.get("EDGE_VOICE") or "es-ES-AlvaroNeural"
    key = hashlib.sha256(f"{voice}|{text}|{preset}|{intensity:.2f}".encode("utf-8")).hexdigest()[:24]
    cached = os.path.join(VOICE_CACHE, key + ".wav")
    if os.path.isfile(cached):
        with open(cached, "rb") as f:
            return f.read()
    with tempfile.TemporaryDirectory(prefix="jarvis-speak-") as tmp:
        mp3 = os.path.join(tmp, "voz.mp3")
        wav_in = os.path.join(tmp, "bruto.wav")
        wav_out = os.path.join(tmp, "jarvis.wav")
        try:
            asyncio.run(edge_tts.Communicate(text, voice, rate="-6%", pitch="-4Hz").save(mp3))
        except Exception:
            # Respaldo gratuito si Microsoft rechaza Edge TTS
            from gtts import gTTS
            gTTS(text=text, lang="es").save(mp3)
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
                        "-i", mp3, "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", wav_in],
                       check=True, timeout=60)
        x, rate = jarvis_voice.read_wav(wav_in)
        jarvis_voice.write_wav(wav_out, jarvis_voice.apply_effect(x, rate, preset, intensity), rate)
        with open(wav_out, "rb") as f:
            audio = f.read()
        try:
            with open(cached, "wb") as f:
                f.write(audio)
            files = sorted((os.path.join(VOICE_CACHE, n) for n in os.listdir(VOICE_CACHE)), key=os.path.getmtime)
            for old in files[:-40]:
                os.remove(old)
        except OSError:
            pass
        return audio


PIN_GATE = """
<div id="pinGate" style="position:fixed;inset:0;z-index:50;display:none;place-items:center;background:rgba(3,6,11,.92);backdrop-filter:blur(16px)">
  <form id="pinForm" style="width:min(88vw,340px);padding:28px;border:1px solid rgba(245,166,35,.45);border-radius:20px;background:rgba(9,14,23,.96);box-shadow:0 0 60px rgba(245,166,35,.18);text-align:center">
    <div style="color:#ffd27a;font:700 15px ui-monospace,monospace;letter-spacing:.42em;margin-bottom:6px">JARVIS</div>
    <div style="color:#8ce8ff;font:10px ui-monospace,monospace;letter-spacing:.2em;margin-bottom:22px">ACCESO SEGURO · NUBE 24/7</div>
    <input id="pinInput" type="password" inputmode="numeric" pattern="[0-9]*" autocomplete="one-time-code" placeholder="PIN" style="width:100%;text-align:center;font:700 24px ui-monospace,monospace;letter-spacing:.4em;color:#f7f2e8;background:rgba(140,232,255,.06);border:1px solid rgba(140,232,255,.35);border-radius:12px;padding:13px;outline:none;margin-bottom:14px">
    <button type="submit" style="width:100%;padding:12px;border:0;border-radius:12px;background:linear-gradient(135deg,#d99216,#f5b63a);color:#070a10;font:700 11px ui-monospace,monospace;letter-spacing:.2em;cursor:pointer">DESBLOQUEAR</button>
    <div id="pinError" style="color:#ff9b7a;font:11px ui-monospace,monospace;margin-top:12px;min-height:14px"></div>
  </form>
</div>
<script>
(async()=>{
  try{
    const r=await fetch('/api/session');const s=await r.json();
    if(s.authenticated)return;
    const gate=document.getElementById('pinGate');gate.style.display='grid';
    document.getElementById('pinForm').onsubmit=async e=>{
      e.preventDefault();const pin=document.getElementById('pinInput').value.trim();
      const res=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin})});
      const data=await res.json();
      if(res.ok){location.reload()}else{document.getElementById('pinError').textContent=data.error||'PIN incorrecto';document.getElementById('pinInput').value='';document.getElementById('pinInput').focus()}
    };
    document.getElementById('pinInput').focus();
  }catch(e){}
})();
</script>
"""


@app.before_request
def require_pin():
    path = request.path
    open_paths = ("/", "/health", "/manifest.webmanifest", "/icon.svg", "/icon-192.png",
                  "/icon-512.png", "/sw.js", "/api/session", "/api/login")
    if path in open_paths or path.startswith("/static/"):
        return None
    if not session.get("auth"):
        return jsonify({"error": "Desbloquea Jarvis con tu PIN."}), 401
    return None


@app.get("/health")
def health():
    return jsonify({"ok": True, "ai": ai_provider(), "voice": "edge-tts+jarvis-dsp"})


@app.get("/api/session")
def api_session():
    return jsonify({"authenticated": bool(session.get("auth"))})


@app.post("/api/login")
def api_login():
    ip = request.remote_addr or "?"
    now = time.time()
    attempts = ATTEMPTS.get(ip, (0, 0))
    if attempts[1] > now - 60 and attempts[0] >= 8:
        return jsonify({"error": "Demasiados intentos. Espera un minuto."}), 429
    pin = str((request.get_json(silent=True) or {}).get("pin", ""))
    if hmac.compare_digest(hashlib.sha256(pin.encode()).hexdigest(), PIN_HASH):
        session["auth"] = True
        ATTEMPTS.pop(ip, None)
        return jsonify({"ok": True})
    ATTEMPTS[ip] = (attempts[0] + 1, now)
    return jsonify({"error": "PIN incorrecto, señor."}), 401


@app.post("/api/logout")
def api_logout():
    session.clear()
    return jsonify({"ok": True})


@app.get("/")
def index():
    with open(os.path.join(UI_DIR, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    return Response(html.replace("</body>", PIN_GATE + "</body>"), mimetype="text/html",
                    headers={"Cache-Control": "no-store, must-revalidate"})


@app.get("/<path:asset>")
def static_asset(asset):
    import mimetypes
    file = os.path.abspath(os.path.join(UI_DIR, asset))
    if not file.startswith(os.path.abspath(UI_DIR) + os.sep) or not os.path.isfile(file):
        return jsonify({"error": "No encontrado."}), 404
    mimetypes.add_type("application/manifest+json", ".webmanifest")
    resp = send_file(file, mimetype=mimetypes.guess_type(file)[0] or "application/octet-stream")
    if asset == "sw.js":
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/status")
def api_status():
    cfg = load_config()
    return jsonify({"cloud": True, "google": bool(cfg.get("google")),
                    "googleClient": bool(google_client()), "memories": len(cfg["memories"]),
                    "model": os.environ.get("GEMINI_MODEL") or os.environ.get("OPENAI_MODEL") or "sin IA",
                    "location": cfg.get("location", ""), "voice": cfg["voice"]})


@app.get("/api/voice")
def api_voice():
    return jsonify({**load_config()["voice"], "presets": VOICE_PRESETS})


@app.post("/api/voice")
def api_voice_set():
    body = request.get_json(silent=True) or {}
    cfg = load_config()
    if "preset" in body:
        if body["preset"] not in VOICE_PRESETS:
            return jsonify({"error": "Efecto no válido."}), 400
        cfg["voice"]["preset"] = body["preset"]
    if "intensity" in body:
        try:
            value = float(body["intensity"])
        except (TypeError, ValueError):
            return jsonify({"error": "Intensidad no válida."}), 400
        if not 0 <= value <= 2:
            return jsonify({"error": "Intensidad fuera de rango."}), 400
        cfg["voice"]["intensity"] = value
    save_config(cfg)
    return jsonify(cfg["voice"])


@app.post("/api/speak")
def api_speak():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text") or "").strip()[:2000]
    if not text:
        return jsonify({"error": "No hay texto para hablar."}), 400
    cfg = load_config()
    preset = body.get("preset") if body.get("preset") in VOICE_PRESETS else cfg["voice"]["preset"]
    try:
        intensity = float(body.get("intensity", cfg["voice"]["intensity"]))
    except (TypeError, ValueError):
        intensity = cfg["voice"]["intensity"]
    try:
        audio = synth_neural(text, preset, max(0.0, min(2.0, intensity)))
    except Exception as e:
        return jsonify({"error": f"No pude sintetizar la voz: {e}"}), 503
    return Response(audio, mimetype="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/api/teach")
def api_teach():
    fact = str((request.get_json(silent=True) or {}).get("fact") or "").strip()[:1000]
    if not fact:
        return jsonify({"error": "Escribe qué quieres que recuerde."}), 400
    cfg = load_config()
    if fact not in cfg["memories"]:
        cfg["memories"].append(fact)
    save_config(cfg)
    return jsonify({"ok": True})


@app.post("/api/location")
def api_location():
    cfg = load_config()
    cfg["location"] = str((request.get_json(silent=True) or {}).get("location") or "").strip()[:120]
    save_config(cfg)
    return jsonify({"ok": True, "location": cfg["location"]})


@app.get("/api/briefing")
def api_briefing():
    cfg = load_config()
    try:
        weather = weather_for(cfg.get("location"))
    except Exception:
        weather = "No pude consultar el tiempo ahora."
    try:
        tasks = tasks_for_today(cfg)
    except Exception as e:
        tasks = {"text": f"No pude consultar las tareas: {e}", "connected": False}
    return jsonify({"weather": weather, "weatherError": weather.startswith("No pude"),
                    "tasks": tasks["text"], "tasksConnected": tasks["connected"],
                    "location": cfg.get("location", "")})


@app.post("/api/chat")
def api_chat():
    text = str((request.get_json(silent=True) or {}).get("text") or "").strip()[:4000]
    if not text:
        return jsonify({"error": "Escribe un mensaje."}), 400
    cfg = load_config()
    import re
    reminder = re.match(r"^recuérdame\s+(.+?)(?:\s+(?:para\s+)?(hoy|mañana))?\.?$", text, re.I)
    if reminder:
        try:
            task = create_reminder(cfg, reminder.group(1).strip(), (reminder.group(2) or "").lower())
            return jsonify({"answer": f"Señor, listo. Te recordaré “{task['title']}”."})
        except Exception as e:
            return jsonify({"answer": f"Señor, no pude crear el recordatorio: {e}"})
    extra = ""
    try:
        extra = google_context(cfg, text) or ""
    except Exception as e:
        extra = f"No pude consultar Google: {e}"
    if re.search(r"tiempo|clima|temperatura|llueve", text, re.I):
        try:
            extra += " Tiempo actual: " + weather_for(cfg.get("location"))
        except Exception:
            extra += " No pude consultar el tiempo ahora."
    memory = "\n".join(f"- {m}" for m in cfg["memories"]) or "Sin enseñanzas guardadas todavía."
    system = (f"Eres Jarvis, un asistente personal que responde en español, de forma breve y natural. "
              f"Dirígete siempre al usuario como “señor”. Usa estas enseñanzas: {memory}\n"
              f"Datos conectados (úsalos como fuente y no inventes): {extra or 'No se consultaron servicios externos.'}")
    try:
        answer = ai_chat(system, text)
    except Exception:
        # Aun si el proveedor de IA falla, Jarvis responde y se le escucha
        return jsonify({"answer": "Señor, mis sistemas están recuperándose. Inténtelo de nuevo en un momento.", "fallback": True})
    if not re.search(r"\bseñor\b", answer, re.I):
        answer = f"Señor, {answer}"
    return jsonify({"answer": answer})


@app.post("/api/activity")
def api_activity():
    return jsonify({"ok": True})


@app.get("/api/activity")
def api_activity_get():
    return jsonify({"state": "idle"})


@app.post("/api/google/client")
def api_google_client():
    body = request.get_json(silent=True) or {}
    client = body.get("installed") or body.get("web") or body
    if not client.get("client_id") or not client.get("client_secret"):
        return jsonify({"error": "Ese archivo no parece un cliente OAuth de Google."}), 400
    with open(CLIENT_PATH, "w", encoding="utf-8") as f:
        json.dump(body, f, ensure_ascii=False, indent=2)
    return jsonify({"ok": True})


@app.get("/api/google/connect")
def api_google_connect():
    client = google_client()
    if not client:
        return jsonify({"error": "Sube primero el JSON OAuth de Google desde Ajustes."}), 400
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    params = urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": public_url() + "/oauth/callback",
        "response_type": "code", "access_type": "offline", "prompt": "consent", "state": state,
        "scope": " ".join(["openid", "email", "https://www.googleapis.com/auth/gmail.readonly",
                           "https://www.googleapis.com/auth/calendar.events",
                           "https://www.googleapis.com/auth/tasks"]),
    })
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + params)


@app.get("/oauth/callback")
def oauth_callback():
    if session.get("oauth_state") != request.args.get("state") or not request.args.get("code"):
        return jsonify({"error": "Autorización no válida."}), 400
    client = google_client()
    form = urllib.parse.urlencode({
        "code": request.args.get("code"), "client_id": client["client_id"],
        "client_secret": client["client_secret"], "redirect_uri": public_url() + "/oauth/callback",
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=form,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as response:
        data = json.loads(response.read().decode())
    cfg = load_config()
    cfg["google"] = {"access_token": data["access_token"], "refresh_token": data.get("refresh_token"),
                     "expires_at": time.time() + data.get("expires_in", 3600)}
    save_config(cfg)
    return "<meta name='viewport' content='width=device-width'><body style='background:#03060b;color:#ffd27a;font-family:system-ui;padding:32px'><h2>Google conectado, señor. Ya puedes volver a Jarvis.</h2></body>"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8090)), threaded=True)
