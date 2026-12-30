"""Mismo asistente para Flask y para el servidor Node (JSON por stdin, eventos por stdout)."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .accounts import (Accounts, AssistantError, ServiceError, client, open_store, providers,
                       read_json, remove_app, request_json, save_app, set_value, setting)
from .conversation import CREATOR, converse, history, model_names, remember_turn
from .organizer import DAY, Organizer, day_value, fold


PRESETS = ("jarvis", "radio", "deep", "natural")
REQUEST_VERBS = {
    "abrir": "abre", "entrar": "entra", "reproducir": "reproduce", "poner": "pon", "pausar": "pausa",
    "reanudar": "reanuda", "recordarme": "recuérdame", "crear": "crea", "anadir": "añade", "apuntar": "apunta",
    "completar": "completa", "aplazar": "aplaza", "mostrarme": "muéstrame", "listar": "lista",
    "leer": "lee", "leerme": "léeme", "conectar": "conecta", "organizar": "organiza",
}
WEB_APPS = {
    "Gmail": ("https://mail.google.com/", ("gmail", "correo", "mi correo")),
    "Calendar": ("https://calendar.google.com/", ("calendario", "google calendar", "calendar", "mi calendario")),
    "Drive": ("https://drive.google.com/", ("drive", "google drive", "mi drive")),
    "Google Tasks": ("https://tasks.google.com/", ("tareas", "google tasks")),
    "Google Maps": ("https://maps.google.com/", ("mapas", "maps", "google maps")),
    "Spotify": ("https://open.spotify.com/", ("spotify",)),
    "WhatsApp": ("https://web.whatsapp.com/", ("whatsapp", "whats app")),
    "YouTube": ("https://www.youtube.com/", ("youtube",)),
    "Outlook": ("https://outlook.live.com/", ("outlook",)),
}


# Quién te creó: se responde siempre con el nombre del creador, sin depender del modelo.
CREATOR_QUESTION = re.compile(
    r"quien (?:es|fue|sera) (?:tu|su|el|nuestro) (?:creador|desarrollador|padre)"
    r"|quien te (?:ha )?(?:creo|creado|hizo|hecho|desarrollo|programo|invento)"
    r"|quien (?:ha )?(?:creo|creado) a (?:ti|jarvis|usted|vos)"
    r"|quien (?:hizo|hecho|desarrollo|programo|invento) a (?:ti|jarvis|usted)"
    r"|(?:tu|su) creador (?:quien|cual) es"
    r"|creador de (?:jarvis|este asistente|ti|usted)"
    r"|como se llama (?:tu|su) creador|(?:el )?nombre de (?:tu|su) creador"
    r"|quien eres|como te llamas|de donde vienes"
)


def creator_answer():
    return f"Soy Jarvis, tu asistente personal. Mi creador es {CREATOR}."


def voice(db):
    value = setting(db, "voice") or {}
    preset = value.get("preset", "jarvis")
    try:
        intensity = min(2, max(0, float(value.get("intensity", 1))))
    except (TypeError, ValueError):
        intensity = 1
    return {"preset": preset if preset in PRESETS else "jarvis", "intensity": intensity}


def zone_for(args):
    try:
        return ZoneInfo(str(args.get("timezone", "")))
    except (ZoneInfoNotFoundError, ValueError):
        try:
            return timezone(timedelta(minutes=int(args["offset"])))
        except (KeyError, ValueError, TypeError, OverflowError):
            return datetime.now().astimezone().tzinfo


def connection(accounts, provider, args, explicit=False):
    name = accounts.name(provider)
    if accounts.connected(provider) and explicit:
        return {"answer": f"{name} ya está conectado. Puedes cambiar de cuenta en Ajustes."}
    if args.get("local") and not args.get("desktop"):
        return {"answer": f"Para conectar {name}, abre Jarvis en el PC. Después podrás usar la cuenta desde aquí."}
    accounts.credentials(provider)
    return {"answer": f"Autoriza tu cuenta de {name} para usarla con Jarvis.",
            "action": {"type": "connect", "url": f"/api/{provider}/connect",
                       "label": "Conectar " + name, "navigate": explicit}}


def open_app(directory, name, desktop):
    for label, (url, aliases) in WEB_APPS.items():
        if name in aliases:
            return {"answer": f"Abriendo {label}.", "action": {"type": "open", "url": url, "label": "Abrir " + label, "navigate": True}}
    if desktop and os.name == "nt":
        system = Path(os.environ["SystemRoot"])
        apps = {"calculadora": system / "System32/calc.exe", "bloc de notas": system / "System32/notepad.exe",
                "explorador": system / "explorer.exe", "explorador de archivos": system / "explorer.exe"}
        try:
            for label, value in read_json(Path(directory) / "apps.json").items():
                if isinstance(value, str):
                    path = Path(value)
                    if path.is_absolute() and not str(path).startswith("\\\\") and path.suffix.lower() == ".exe":
                        apps[fold(label)] = path
        except (ValueError, AttributeError):
            raise AssistantError("Revisa el formato de apps.json en la carpeta privada de Jarvis.") from None
        if name in apps:
            try:
                subprocess.Popen([str(apps[name])], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True)
            except OSError:
                raise AssistantError("Windows no pudo abrir esa aplicación. Comprueba que está instalada.") from None
            return {"answer": f"He abierto {name} en este PC."}
    hint = (" Puedes registrar tus programas de Windows en apps.json." if desktop else
            " Los programas de Windows solo se abren desde el propio PC.")
    return {"answer": "No tengo esa aplicación conectada. Puedo abrir " + ", ".join(WEB_APPS) + "." + hint}


def spotify_command(text):
    query = fold(text)
    for operation, pattern in (
        ("pause", r"(?:pausa|pausar|para|deten)(?: (?:la )?(?:musica|cancion|reproduccion)| spotify)(?: en spotify)?"),
        ("resume", r"(?:reanuda|continua|sigue con)(?: (?:la )?(?:musica|cancion|reproduccion)| spotify)?(?: en spotify)?"),
        ("next", r"(?:(?:pasa|salta|cambia) (?:a )?(?:la )?)?siguiente(?: cancion| pista| tema)?(?: en spotify)?"),
        ("previous", r"(?:vuelve (?:a )?(?:la )?)?(?:(?:cancion|pista) anterior|anterior(?: cancion)?)(?: en spotify)?"),
    ):
        if re.fullmatch(pattern, query):
            return operation, ""
    match = re.fullmatch(r"(?:reproduce|reproduzca|reproducir|p[oó]nme|p[oó]n|ponte|suena|suene|escucha|esc[uú]chame"
                         r"|b[uú]scame|quiero escuchar)\s+(.+)", text, re.I)
    if match:
        term = re.sub(r"\s+(?:en|de)\s+spotify$", "", match[1], flags=re.I)
        term = re.sub(r"^en spotify\s+", "", term, flags=re.I).strip(" «»\"")
        # «Pon una alarma / pon mi ciudad ...» no es una búsqueda musical.
        if "spotify" not in query and re.match(r"^(?:(?:una?|la|el|mi) )?(?:alarma|temporizador|tarea|recordatorio|ciudad|prioridad|evento|cita|ejemplo|caso|nombre|fecha|titulo|nota)\b", fold(term)):
            return None
        if fold(term) in ("musica", "la musica", "musica en spotify", "spotify", "mi musica"):
            return "resume", ""
        if re.match(r"^m[uú]sica de\s+", term, re.I):
            term = "artist:" + re.sub(r"^m[uú]sica de\s+", "", term, flags=re.I)
        else:
            term = re.sub(r"^(?:la|una) canci[oó]n\s+", "", term, flags=re.I)
        return "play", term
    return None


def control_spotify(accounts, command, term):
    base = "https://api.spotify.com/v1"
    if command == "play":
        data = accounts.api("spotify", base + "/search?" + urlencode({"type": "track", "limit": 1, "q": term}))
        tracks = (data.get("tracks") or {}).get("items") or []
        if not tracks:
            return f"No encuentro «{term}» en Spotify."
        track = tracks[0]
        accounts.api("spotify", base + "/me/player/play", "PUT", {"uris": [track["uri"]]})
        artist = ", ".join(a["name"] for a in track.get("artists", []))
        return f"Reproduciendo «{track['name']}»" + (f" de {artist}" if artist else "") + " en Spotify."
    method, path, message = {
        "pause": ("PUT", "pause", "Música en pausa."), "resume": ("PUT", "play", "Reproducción reanudada."),
        "next": ("POST", "next", "He pasado a la siguiente canción."),
        "previous": ("POST", "previous", "He vuelto a la canción anterior."),
    }[command]
    accounts.api("spotify", base + "/me/player/" + path, method)
    return message


def google_summary(accounts, text, today, zone, mail):
    if mail:
        base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
        unread = re.search(r"sin leer|no le[ií]dos?", text, re.I)
        data = accounts.api("google", base + "?" + urlencode({"maxResults": 5, "q": "is:unread" if unread else "newer_than:14d"}))
        lines = []
        for item in data.get("messages") or []:
            message = accounts.api("google", base + "/" + quote(item["id"], safe="") + "?format=metadata&metadataHeaders=From&metadataHeaders=Subject")
            headers = {h["name"].lower(): h["value"] for h in message.get("payload", {}).get("headers", [])}
            lines.append(headers.get("from", "").split("<")[0].strip(' "') + ": " + headers.get("subject", "(sin asunto)"))
        return "Tus correos:\n" + "\n".join(lines) if lines else "No hay correos con ese filtro."
    day = re.search(r"\b(" + DAY + r")\b", text, re.I)
    start = datetime.combine(day_value(day[1], today), time.min, zone) if day else datetime.now(zone)
    end = start + timedelta(days=1 if day else 14)
    params = urlencode(dict(maxResults=15, orderBy="startTime", singleEvents="true",
                            timeMin=start.isoformat(), timeMax=end.isoformat()))
    data = accounts.api("google", "https://www.googleapis.com/calendar/v3/calendars/primary/events?" + params)
    lines = []
    for event in data.get("items") or []:
        when = event.get("start") or {}
        stamp = when.get("date") or datetime.fromisoformat(when["dateTime"].replace("Z", "+00:00")).astimezone(zone).strftime("%d/%m %H:%M")
        lines.append(stamp + " · " + (event.get("summary") or "(sin título)"))
    return "Tu calendario:\n" + "\n".join(lines) if lines else "No tienes eventos en ese periodo."


def weather(city):
    if not city:
        return "¿En qué ciudad? Puedes preguntar «¿Qué tiempo hace en Málaga?»."
    try:
        data = request_json("https://geocoding-api.open-meteo.com/v1/search?" + urlencode(
            {"name": city.split(",")[0].strip(), "count": 1, "language": "es"}))
        if not data.get("results"):
            return f"No encontré la ciudad «{city}»."
        place = data["results"][0]
        params = urlencode(dict(latitude=place["latitude"], longitude=place["longitude"],
                                current="temperature_2m,apparent_temperature,wind_speed_10m", timezone="auto"))
        cur = request_json("https://api.open-meteo.com/v1/forecast?" + params)["current"]
        return (f"{place['name']}: {round(cur['temperature_2m'])} °C, sensación de "
                f"{round(cur['apparent_temperature'])} °C y viento de {round(cur['wind_speed_10m'])} km/h.")
    except (ServiceError, KeyError):
        return "No pude consultar el tiempo ahora."


def day_briefing(accounts, today, zone):
    """Saludo al abrir Jarvis: música, correo, agenda, tareas y tiempo."""
    now = datetime.now(zone)
    saludo = "Buenos días" if 5 <= now.hour < 13 else "Buenas tardes" if 13 <= now.hour < 21 else "Buenas noches"
    parts = [f"{saludo}, señor."]
    if accounts.connected("spotify"):
        try:
            accounts.api("spotify", "https://api.spotify.com/v1/me/player/play", "PUT")
            parts.append("Pongo música mientras te cuento el día.")
        except AssistantError:
            pass  # sin dispositivo activo: se sigue sin música
    if accounts.connected("google"):
        try:
            correos = google_summary(accounts, "sin leer", today, zone, True)
            parts.append("No tienes correos sin leer." if correos.startswith("No hay")
                         else correos.replace("Tus correos:", "Correos sin leer:", 1))
        except AssistantError:
            pass
        try:
            agenda = google_summary(accounts, "hoy", today, zone, False)
            parts.append("Hoy no tienes eventos." if agenda.startswith("No tienes")
                         else agenda.replace("Tu calendario:", "Agenda de hoy:", 1))
        except AssistantError:
            pass
    parts.append(Organizer(accounts, today).plan())
    location = setting(accounts.db, "location")
    if location:
        parts.append(weather(location))
    return "\n".join(part for part in parts if part)


def teach(db, fact):
    if not fact:
        raise AssistantError("Dime qué quieres que recuerde.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        facts = setting(db, "memories", [])
        if fact not in facts:
            set_value(db, "memories", [*facts, fact])


def find_provider(registry, term):
    """Localiza una aplicación por su id o por su nombre, aunque el usuario no lo escriba igual."""
    needle = fold(term).strip(" ?!.,")
    if not needle:
        return None
    compact = needle.replace(" ", "")
    for provider, entry in registry.items():
        names = (fold(provider), fold(entry["name"]), fold(entry["name"]).replace(" ", ""))
        if needle in names or compact in names:
            return provider
    for provider, entry in registry.items():
        name = fold(entry["name"])
        if name and needle.endswith(name):
            return provider
    return None


def summarize_text(data):
    text = json.dumps(data, ensure_ascii=False, default=str)
    return text[:700] + ("…" if len(text) > 700 else "")


def summary_line(item):
    if isinstance(item, dict):
        for key in ("name", "title", "summary", "message", "description", "email"):
            if isinstance(item.get(key), (str, int, float, bool)):
                return f"{key}: {item[key]}"
        return summarize_text(item)
    return str(item)[:200]


def summarize(data):
    """Traduce la respuesta de una aplicación conectada a un resumen hablable."""
    if isinstance(data, list):
        lines = [summary_line(item) for item in data[:5]]
        return "\n".join(lines) if lines else "La aplicación no ha devuelto elementos."
    if isinstance(data, dict):
        preferred = ("name", "title", "message", "summary", "description", "email", "status")
        head = [f"{key}: {data[key]}" for key in preferred if isinstance(data.get(key), (str, int, float, bool))]
        if head:
            extra = [f"{key}: {value}" for key, value in list(data.items())[:12]
                     if key not in preferred and isinstance(value, (str, int, float, bool))]
            return "\n".join(head + extra[:4])
    return summarize_text(data)


def consult_app(accounts, provider, definition):
    return f"Respuesta de {definition['name']}:\n" + summarize(accounts.api(provider, definition["query"]))


def command(accounts, text, args, today, zone):
    db = accounts.db
    query = fold(text)
    if CREATOR_QUESTION.search(query):
        return {"answer": creator_answer()}
    if query in ("olvida nuestras conversaciones", "borra el historial", "borra mi historial", "olvida todo"):
        with db:
            db.execute("DELETE FROM turns")
            set_value(db, "history_epoch", setting(db, "history_epoch", 0) + 1)
            set_value(db, "task_focus", None)
            if query == "olvida todo":
                set_value(db, "memories", [])
        return {"answer": "He borrado el historial" + (" y los datos que me enseñaste." if query == "olvida todo" else "."), "private": True}
    if re.search(r"(?:de que|que) (?:hablamos|hemos hablado)|recuerdas nuestra (?:ultima )?conversacion|retoma (?:nuestra|la) conversacion", query):
        turns = history(db, 3)
        return {"answer": ("Esto es lo último que hablamos:\n" + "\n".join(f"Tú: {t['question']}\nJarvis: {t['answer'][:280]}" for t in turns)
                           if turns else "Todavía no tengo conversaciones guardadas."), "private": True}
    fact = re.match(r"^(?:recuerda|aprende) que\s+(.+)", text, re.I)
    if fact:
        teach(db, fact[1][:1000])
        return {"answer": "Lo recordaré: " + fact[1][:1000] + "."}
    if query in ("que recuerdas de mi", "que sabes de mi", "que te he pedido que recuerdes"):
        facts = setting(db, "memories", [])
        return {"answer": "Me pediste recordar:\n" + "\n".join(facts[-15:]) if facts else "Aún no me has dicho «recuerda que…»."}
    registry = providers(db)
    match = re.fullmatch(r"(?:conecta(?:r|me|te)?|vincula(?:r)?)\s+(?:(?:a|con)\s+)?(?:(?:mi|la) cuenta (?:de |con )?)?(.+)", query)
    if match:
        provider = find_provider(registry, match[1])
        if provider:
            return connection(accounts, provider, args, True)
    match = re.fullmatch(r"(?:desconecta(?:r|me|te)?|desvincula(?:r)?)\s+(?:(?:a|con\s+)?(?:mi |la )?cuenta (?:de |con )?)?(.+)", query)
    if match:
        provider = find_provider(registry, match[1])
        if provider:
            name = registry[provider]["name"]
            if accounts.connected(provider):
                accounts.disconnect(provider)
                return {"answer": f"He desconectado {name}."}
            return {"answer": f"{name} no estaba conectado."}
    match = re.fullmatch(r"(?:consulta(?:r)?|revisa(?:me)?|lee|mira(?:me)?|dime)\s+(.+)", query)
    if match:
        provider = find_provider(registry, match[1])
        if provider:
            if not registry[provider].get("query"):
                raise AssistantError(f"{registry[provider]['name']} está conectado, pero le falta la URL de consulta. "
                                     "Añádela en Ajustes → Otras aplicaciones.")
            return {"answer": consult_app(accounts, provider, registry[provider])}
    match = re.fullmatch(r"(?:abre|abra|abrir|lanza|lanzar|inicia|iniciar|entra (?:a|en))\s+(?:la (?:app|aplicacion) (?:de )?)?(?:el |la )?(.+)", query)
    if match:
        # «Abre Spotify y reproduce música»: se abre la app y se lanza la música en el mismo gesto.
        tail = re.fullmatch(r"spotify\s+y\s+(.+)", match[1])
        # Se añade «en spotify» (si aún no aparece) para que se lea como música y no como otra cosa.
        music = spotify_command(tail[1] if "spotify" in tail[1] else tail[1] + " en spotify") if tail else None
        if music is None:
            return open_app(accounts.directory, "spotify" if tail else match[1],
                            args.get("local") and args.get("desktop"))
        if not accounts.connected("spotify"):
            return connection(accounts, "spotify", args)
        try:
            return {"answer": control_spotify(accounts, *music)}
        except AssistantError as error:
            if "dispositivo activo" in str(error):
                return {"answer": "He abierto Spotify para que elija la reproducción. En cuanto arranque, dime «reproduce música».",
                        "action": {"type": "open", "url": "https://open.spotify.com/", "label": "Abrir Spotify", "navigate": True}}
            raise
    organizer = Organizer(accounts, today)
    if re.fullmatch(r"(?:organiza(?:me)?|planifica) (?:mi|el) dia(?: de hoy)?|(?:mi )?plan (?:de|para) hoy|que tengo hoy|que hago primero", query):
        plan = organizer.plan()
        if accounts.connected("google"):
            try:
                plan += "\n" + google_summary(accounts, "hoy", today, zone, False)
            except AssistantError as error:
                plan += "\nCalendario: " + str(error)
        return {"answer": plan}
    task = organizer.command(text)
    if task is not None:
        return {"answer": task, "task_ref": organizer.focus_id}
    music = spotify_command(text)
    if music:
        if not accounts.connected("spotify"):
            return connection(accounts, "spotify", args)
        try:
            return {"answer": control_spotify(accounts, *music)}
        except AssistantError as error:
            if "dispositivo activo" in str(error):
                return {"answer": str(error), "action": {"type": "open", "url": "https://open.spotify.com/",
                                                         "label": "Abrir Spotify"}}
            raise
    if re.fullmatch(r"(?:resumen del dia|dame el resumen|informe del dia|abre el dia|que hay hoy"
                    r"|buenos dias|buenas tardes|buenas noches)", query):
        return {"answer": day_briefing(accounts, today, zone), "private": True}
    if re.match(r"^quien(?:es)? (?:me )?(?:ha|han|hizo|escribi[oó]|escrito|mand[oó]|envi[oó]|escribe|escriben|contactado)\b", query):
        if re.search(r"\bwhatsapp\b|\bws\b", query):
            return {"answer": "No puedo leer WhatsApp: es una cuenta personal y no tiene API para mí. "
                              "Sí te leo el correo: dime «¿Quién me ha escrito?» y te digo quién te ha escrito."}
        if "telegram" in query:
            return {"answer": "Telegram tampoco deja leer tus chats personales desde un bot. "
                              "Sí te leo el correo: dime «¿Quién me ha escrito?» y te digo quién te ha escrito."}
        if not accounts.connected("google"):
            return connection(accounts, "google", args)
        try:
            correos = google_summary(accounts, "sin leer", today, zone, True)
        except AssistantError as error:
            return {"answer": str(error), "fallback": True}
        if correos.startswith("No hay"):
            return {"answer": "No tienes correos sin leer."}
        return {"answer": correos.replace("Tus correos:", "Te han escrito:", 1)}
    personal = re.match(r"^(?:lee(?:me)?|revisa|consulta|muestra(?:me)?|dime|que|cuales|tengo|hay|mis?|resumeme|agenda|calendario)\b", query)
    mail = re.search(r"\b(correos?|emails?|gmail)\b", query)
    own_calendar = re.search(r"\b(calendario|agenda)\b", query) or (
        re.search(r"\b(eventos?|citas?)\b", query) and re.search(r"\b(tengo|hay|mis?|proxim[oa]s?)\b", query))
    if personal and (mail or own_calendar) and not re.match(r"^que (?:es|son|significa)\b", query):
        if not accounts.connected("google"):
            return connection(accounts, "google", args)
        return {"answer": google_summary(accounts, text, today, zone, mail)}
    if re.search(r"\b(que tiempo hace|clima|temperatura|llueve|hace frio|hace calor)\b", query):
        city = re.search(r"\ben\s+(.+)$", text, re.I)
        return {"answer": weather(city[1] if city else setting(db, "location"))}
    if query in ("hola", "estas ahi"):
        return {"answer": "Aquí estoy. ¿Qué necesitas?"}
    if query in ("ayuda", "que puedes hacer"):
        return {"answer": "Puedo organizar tus tareas, consultar Gmail y Calendar, abrir aplicaciones y controlar Spotify. Prueba «Recuérdame llamar a Ana mañana», «Abre Drive» o «Pon música en Spotify»."}
    return None


def chat_events(accounts, args):
    original = str(args.get("text") or "").strip()[:4000]
    if not original:
        raise AssistantError("Escribe un mensaje.")
    text = original.strip(" ¿?¡!.")
    text = re.sub(r"^(?:(?:oye|hey|hola)[, ]+)?jarvis\b[\s,.:¿]*", "", text, flags=re.I)
    text = re.sub(r"^por favor[,\s]+|[,\s]+por favor$", "", text, flags=re.I).strip() or "hola"
    polite = re.fullmatch(r"(?:me\s+)?(?:puedes|podr[ií]as)\s+(\w+)(.*)", text, re.I)
    if polite and fold(polite[1]) in REQUEST_VERBS:
        text = REQUEST_VERBS[fold(polite[1])] + polite[2]
    zone = zone_for(args)
    today = datetime.now(zone).date()
    epoch = setting(accounts.db, "history_epoch", 0)
    answer, sources = "", {}
    try:
        result = command(accounts, text, args, today, zone)
        if result is None and CREATOR_QUESTION.search(fold(text)):
            # Nunca se delega al modelo: el creador siempre es el mismo nombre.
            result = {"answer": creator_answer()}
        if result is None:
            search = bool(re.search(r"\b(busca|investiga|internet|noticias|actualidad|precio actual|ultima hora)\b", fold(text)))
            for event in converse(accounts.db, original, setting(accounts.db, "memories", []), args.get("local"), search, today):
                if "delta" in event:
                    answer += event["delta"]
                    yield event
                for source in event.get("sources", []):
                    sources[source["url"]] = source
            result = {"answer": answer.strip(), "sources": list(sources.values())[:5]}
        if not result.pop("private", False):
            remember_turn(accounts.db, original, result["answer"], epoch, result.pop("task_ref", None))
    except AssistantError as error:
        result = {"answer": (answer.rstrip() + "\n" if answer else "") + str(error), "fallback": True}
    yield {"done": True, **result}


def run(directory, op, args):
    with closing(open_store(directory)) as db:
        accounts = Accounts(db, directory)
        registry = providers(db)
        if op == "chat":
            yield from chat_events(accounts, args)
            return
        if op == "status":
            models = model_names(args.get("local"))
            result = dict(cloud=not args.get("local"), creator=CREATOR, ai=models[0][0] if models else None,
                          model=models[0][1] if models else "sin IA", voice=voice(db), location=setting(db, "location"),
                          internet=bool(os.getenv("GEMINI_API_KEY") or os.getenv("TAVILY_API_KEY")),
                          memories=len(setting(db, "memories", [])), turns=db.execute("SELECT COUNT(*) FROM turns").fetchone()[0],
                          canConnect=not args.get("local") or bool(args.get("desktop")))
            for provider in ("google", "spotify"):
                result[provider] = accounts.connected(provider)
                result[provider + "Client"] = bool(client(db, directory, provider))
            # Google se gestiona con la voz; el resto de cuentas se muestra en Ajustes.
            result["providers"] = [{"id": key, "name": entry["name"], "connected": accounts.connected(key),
                                    "client": bool(client(db, directory, key))}
                                   for key, entry in registry.items() if key != "google"]
        elif op == "briefing":
            forecast = weather(setting(db, "location"))
            result = dict(weather=forecast, weatherError=forecast.startswith(("No ", "¿")), location=setting(db, "location"),
                          tasks=Organizer(accounts, date.today()).listing("hoy"), tasksConnected=accounts.connected("google"))
        elif op == "voice":
            with db:
                db.execute("BEGIN IMMEDIATE")
                current = voice(db)
                if "preset" in args:
                    if args["preset"] not in PRESETS:
                        raise AssistantError("Efecto de voz no válido.")
                    current["preset"] = args["preset"]
                if "intensity" in args:
                    try:
                        current["intensity"] = float(args["intensity"])
                    except (ValueError, TypeError):
                        raise AssistantError("Intensidad no válida.") from None
                    if not 0 <= current["intensity"] <= 2:
                        raise AssistantError("Intensidad fuera de rango (0 a 2).")
                if "preset" in args or "intensity" in args:
                    set_value(db, "voice", current)
            result = {**current, "presets": PRESETS}
        elif op == "teach":
            teach(db, str(args.get("fact") or "").strip()[:1000])
            result = {"ok": True}
        elif op == "location":
            with db:
                set_value(db, "location", str(args.get("location") or "").strip()[:120])
            result = {"ok": True, "location": setting(db, "location")}
        elif op in ("google_client", "spotify_client"):
            value = (args.get("web") or args.get("installed") or args) if op == "google_client" else args
            if not isinstance(value, dict) or not all(isinstance(value.get(k), str) and value[k].strip() for k in ("client_id", "client_secret")):
                raise AssistantError("El cliente OAuth debe tener Client ID y Client Secret.")
            with db:
                set_value(db, op, {k: value[k].strip() for k in ("client_id", "client_secret")})
            result = {"ok": True}
        elif op == "apps":
            if args.get("action") == "remove":
                result = remove_app(db, str(args.get("id") or ""))
            else:
                result = save_app(db, args)
        elif op in ("authorize", "callback", "disconnect"):
            provider = str(args.get("provider") or "")
            if provider not in registry:
                raise AssistantError("Esa aplicación no está configurada en Jarvis.", 404)
            if op == "authorize":
                result = accounts.authorize(provider, args["redirect"])
            elif op == "callback":
                result = accounts.callback(provider, args["redirect"], args["state"], args["browser_state"], args["code"])
            else:
                result = accounts.disconnect(provider)
        else:
            raise AssistantError("Orden no disponible.", 404)
        yield result


def serve_local(directory):
    output = threading.Lock()

    def handle(message):
        def emit(item):
            with output:
                print(json.dumps({"id": message["id"], "item": item}, ensure_ascii=False), flush=True)
        try:
            for item in run(directory, message["op"], message["args"]):
                emit(item)
        except AssistantError as error:
            emit({"error": str(error), "status": error.status})
        except (sqlite3.Error, OSError, ValueError):
            emit({"error": "No pude leer o guardar los datos de Jarvis. Revisa la carpeta de datos.", "status": 500})
        except Exception:
            emit({"error": "No pude completar la solicitud.", "status": 500})

    with ThreadPoolExecutor(max_workers=6) as pool:
        for line in sys.stdin:
            pool.submit(handle, json.loads(line))


if __name__ == "__main__":
    serve_local(sys.argv[1])
