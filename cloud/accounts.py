"""Almacenamiento privado y clientes OAuth compartidos por el PC y la nube."""

import base64
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class AssistantError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class ServiceError(Exception):
    def __init__(self, status, code=""):
        self.status = status
        self.code = code


PROVIDERS = {
    "google": {
        "name": "Google",
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "scope": " ".join("https://www.googleapis.com/auth/" + scope for scope in
                          ("gmail.readonly", "calendar.events.readonly", "tasks")),
        "auth": "body",
        "params": {"access_type": "offline", "prompt": "consent"},
    },
    "spotify": {
        "name": "Spotify",
        "authorize": "https://accounts.spotify.com/authorize",
        "token": "https://accounts.spotify.com/api/token",
        "scope": "user-modify-playback-state",
        "auth": "basic",
        "params": {},
    },
}

# Identificadores que no puede ocupar una aplicación añadida por el usuario.
RESERVED = {"google", "spotify", "callback", "oauth", "api"}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{1,31}")


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}


def custom_apps(db):
    apps = setting(db, "apps")
    return apps if isinstance(apps, dict) else {}


def providers(db):
    """Aplicaciones integradas más las añadidas por el usuario en Ajustes."""
    registry = dict(PROVIDERS)
    for key, app in custom_apps(db).items():
        if not isinstance(key, str) or not SLUG.fullmatch(key) or not isinstance(app, dict):
            continue
        if not all(isinstance(app.get(field), str) and app[field].strip()
                   for field in ("name", "authorize", "token")):
            continue
        extra = app.get("params")
        registry[key] = {
            "name": app["name"].strip()[:40],
            "authorize": app["authorize"].strip(),
            "token": app["token"].strip(),
            "scope": str(app.get("scope") or "").strip(),
            "auth": "basic" if app.get("auth") == "basic" else "body",
            "params": {str(k): str(v) for k, v in extra.items()} if isinstance(extra, dict) else {},
            "query": str(app.get("query") or "").strip(),
            "custom": True,
        }
    return registry


def callback_path(provider):
    """URI de retorno registrada en el proveedor, igual para el PC y la nube."""
    if provider == "google":
        return "/oauth/callback"
    if provider == "spotify":
        return "/oauth/spotify/callback"
    return "/oauth/" + provider + "/callback"


def slugify(name):
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text)).strip("-")[:32]


def valid_url(value):
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme == "https" and parsed.netloc:
        return True
    return parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")


def save_app(db, data):
    """Guarda el cliente OAuth de una aplicación nueva o edita el existente."""
    if not isinstance(data, dict):
        raise AssistantError("Faltan los datos de la aplicación.")
    name = str(data.get("name") or "").strip()[:40]
    if len(name) < 2:
        raise AssistantError("Ponle un nombre a la aplicación (mínimo 2 letras).")
    key = str(data.get("id") or slugify(name)).lower()
    if not SLUG.fullmatch(key):
        raise AssistantError("El identificador solo admite letras minúsculas, números y guiones.")
    if key in RESERVED:
        raise AssistantError("Ese identificador está reservado.")
    authorize, token = str(data.get("authorize") or "").strip(), str(data.get("token") or "").strip()
    for label, url in (("autorización", authorize), ("token", token)):
        if not valid_url(url):
            raise AssistantError(f"La URL de {label} debe empezar por https:// (en local se admite http://127.0.0.1).")
    client_id, secret = str(data.get("client_id") or "").strip(), str(data.get("client_secret") or "").strip()
    if not client_id or not secret:
        raise AssistantError("Faltan el Client ID o el Client Secret de la aplicación.")
    query = str(data.get("query") or "").strip()
    if query and not valid_url(query):
        raise AssistantError("La URL de consulta debe empezar por https://.")
    params = data.get("params")
    if isinstance(params, str) and params.strip():
        try:
            params = json.loads(params)
        except ValueError:
            raise AssistantError('Los parámetros extra deben ser un JSON como {"clave": "valor"}.') from None
    if params in (None, ""):
        params = {}
    if not isinstance(params, dict) or len(params) > 10 or not all(
            isinstance(k, str) and isinstance(v, (str, int, float, bool)) for k, v in params.items()):
        raise AssistantError('Los parámetros extra admiten como máximo 10 pares {"clave": "valor"}.')
    app = {"name": name, "authorize": authorize, "token": token,
           "scope": str(data.get("scope") or "").strip()[:2000],
           "client_id": client_id, "client_secret": secret,
           "auth": "basic" if data.get("auth") == "basic" else "body",
           "params": {k: str(v)[:300] for k, v in params.items()}, "query": query}
    with db:
        current = custom_apps(db)
        current[key] = app
        set_value(db, "apps", current)
    return {"id": key, "name": name}


def remove_app(db, key):
    if key not in custom_apps(db):
        raise AssistantError("Esa aplicación no está configurada.", 404)
    with db:
        current = custom_apps(db)
        current.pop(key, None)
        set_value(db, "apps", current)
        db.execute("DELETE FROM accounts WHERE provider=?", (key,))
        db.execute("DELETE FROM oauth_states WHERE provider=?", (key,))
    return {"ok": True}


def open_store(directory):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "assistant.sqlite3"
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS accounts (
                provider TEXT PRIMARY KEY, access TEXT, refresh TEXT, expires REAL
            );
            CREATE TABLE IF NOT EXISTS oauth_states (
                state TEXT PRIMARY KEY, provider TEXT, redirect TEXT, expires REAL, claimed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, question TEXT NOT NULL, answer TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, due TEXT,
                priority TEXT DEFAULT 'media', completed INTEGER NOT NULL DEFAULT 0,
                google_list TEXT, google_id TEXT, UNIQUE(google_list, google_id)
            );
        """)
        # Instalaciones que arrancaron con la primera versión del almacén ya tienen
        # oauth_states sin la columna claimed. No eliminar ni recrear datos.
        columns = {row["name"] for row in db.execute("PRAGMA table_info(oauth_states)")}
        if "claimed" not in columns:
            db.execute("ALTER TABLE oauth_states ADD COLUMN claimed INTEGER NOT NULL DEFAULT 0")
            db.commit()
        # Las dos ediciones anteriores escribían expires_at en unidades distintas.
        if not db.execute("SELECT 1 FROM settings WHERE key='memories'").fetchone():
            try:
                old = read_json(directory / "config.json")
            except ValueError:
                old = {}  # El archivo anterior se conserva para poder recuperarlo.
            if not isinstance(old, dict):
                old = {}
            memories = old.get("memories") or []
            if isinstance(memories, str):
                memories = [memories]
            old_voice = old.get("voice")
            with db:
                for key, value in (("memories", [m for m in memories if isinstance(m, str)] if isinstance(memories, list) else []),
                                   ("location", old.get("location") or ""),
                                   ("voice", old_voice if isinstance(old_voice, dict) else {})):
                    db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)",
                               (key, json.dumps(value)))
                token = old["google"] if isinstance(old.get("google"), dict) else {}
                try:
                    expires = float(token.get("expires_at") or 0)
                except (TypeError, ValueError):
                    expires = 0
                if expires > 10**11:
                    expires /= 1000
                if token.get("refresh_token"):
                    db.execute("INSERT OR IGNORE INTO accounts VALUES ('google',?,?,?)",
                               (token.get("access_token"), token["refresh_token"], expires))
        return db
    except Exception:
        db.close()
        raise


def setting(db, key, default=None):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_value(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))


def client(db, directory, provider):
    prefix = provider.upper().replace("-", "_")
    client_id = os.getenv(prefix + "_CLIENT_ID")
    secret = os.getenv(prefix + "_CLIENT_SECRET")
    if client_id and secret:
        return {"client_id": client_id, "client_secret": secret}
    if provider == "spotify":
        return setting(db, "spotify_client")
    if provider == "google":
        try:
            raw = (json.loads(os.environ["GOOGLE_CLIENT_JSON"]) if os.getenv("GOOGLE_CLIENT_JSON")
                   else setting(db, "google_client") or read_json(Path(directory) / "google-client.json"))
            raw = raw.get("web") or raw.get("installed") or raw
            if raw.get("client_id") and raw.get("client_secret"):
                return {"client_id": raw["client_id"], "client_secret": raw["client_secret"]}
        except (ValueError, AttributeError):
            return None
    app = custom_apps(db).get(provider)
    if isinstance(app, dict) and app.get("client_id") and app.get("client_secret"):
        return {"client_id": app["client_id"], "client_secret": app["client_secret"]}
    return None


def request_json(url, method="GET", body=None, headers=None, form=False):
    headers = dict(headers or {})
    payload = None
    if body is not None:
        if form:
            payload = urllib.parse.urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=12) as res:
            content = res.read()
            return json.loads(content) if content else {}
    except urllib.error.HTTPError as error:
        try:
            code = json.loads(error.read()).get("error")
        except (ValueError, AttributeError):
            code = ""
        raise ServiceError(error.code, code) from error
    except (OSError, ValueError) as error:
        raise ServiceError(503) from error


class Accounts:
    def __init__(self, db, directory):
        self.db = db
        self.directory = directory

    def registry(self):
        return providers(self.db)

    def definition(self, provider):
        entry = self.registry().get(provider)
        if not entry:
            raise AssistantError("Esa aplicación no está configurada en Jarvis.", 404)
        return entry

    def name(self, provider):
        return self.definition(provider)["name"]

    def connected(self, provider):
        return bool(self.db.execute("SELECT 1 FROM accounts WHERE provider=? AND refresh IS NOT NULL",
                                    (provider,)).fetchone())

    def credentials(self, provider):
        credentials = client(self.db, self.directory, provider)
        if not credentials:
            if provider == "google":
                hint = ("Configura GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET en el servidor, o coloca el JSON del "
                        "cliente en google-client.json dentro de la carpeta privada de Jarvis.")
            elif provider == "spotify":
                hint = "Guarda el Client ID y el Client Secret de tu aplicación de Spotify en Ajustes → Configurar Spotify."
            else:
                hint = f"Guarda el Client ID y el Client Secret de {self.name(provider)} en Ajustes → Otras aplicaciones."
            raise AssistantError(hint)
        return credentials

    def authorize(self, provider, redirect):
        definition = self.definition(provider)
        credentials = self.credentials(provider)
        state = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("DELETE FROM oauth_states WHERE expires<=?", (time.time(),))
            self.db.execute("INSERT INTO oauth_states(state,provider,redirect,expires) VALUES (?,?,?,?)",
                            (state, provider, redirect, time.time() + 600))
        params = dict(client_id=credentials["client_id"], redirect_uri=redirect, state=state,
                      response_type="code")
        if definition.get("scope"):
            params["scope"] = definition["scope"]
        params.update(definition.get("params") or {})
        return {"state": state, "url": definition["authorize"] + "?" + urllib.parse.urlencode(params)}

    def exchange(self, provider, form):
        definition = self.definition(provider)
        credentials = self.credentials(provider)
        headers = {}
        if definition.get("auth") == "basic":
            basic = (credentials["client_id"] + ":" + credentials["client_secret"]).encode()
            headers["Authorization"] = "Basic " + base64.b64encode(basic).decode("ascii")
        else:
            form.update(credentials)
        return request_json(definition["token"], "POST", form, headers, form=True)

    def callback(self, provider, redirect, state, browser_state, code):
        if not state or not browser_state or not secrets.compare_digest(state.encode(), browser_state.encode()):
            raise AssistantError("Autorización no válida. Inicia la conexión desde Jarvis.")
        with self.db:
            used = self.db.execute("UPDATE oauth_states SET claimed=1 WHERE state=? AND provider=? AND redirect=? AND claimed=0 AND expires>?",
                                   (state, provider, redirect, time.time())).rowcount
        if not used:
            raise AssistantError("El enlace ha caducado o ya se ha utilizado. Vuelve a conectar la cuenta.")
        if not code:
            raise AssistantError("No has autorizado la conexión. Puedes volver a Jarvis.")
        try:
            token = self.exchange(provider, {
                "grant_type": "authorization_code",
                "code": code, "redirect_uri": redirect,
            })
        except ServiceError as error:
            raise AssistantError("No se pudo autorizar la cuenta. Comprueba el cliente y la URI de redirección.") from error
        if not token.get("refresh_token") or not token.get("access_token"):
            raise AssistantError("El proveedor no concedió acceso duradero. Vuelve a autorizar la cuenta.")
        with self.db:
            if not self.db.execute("DELETE FROM oauth_states WHERE state=? AND claimed=1", (state,)).rowcount:
                raise AssistantError("La conexión se canceló. Vuelve a iniciarla desde Ajustes.")
            self.db.execute("INSERT OR REPLACE INTO accounts VALUES (?,?,?,?)",
                            (provider, token["access_token"], token["refresh_token"],
                             time.time() + token.get("expires_in", 3600)))
        return {"ok": True}

    def disconnect(self, provider):
        with self.db:
            self.db.execute("DELETE FROM accounts WHERE provider=?", (provider,))
            self.db.execute("DELETE FROM oauth_states WHERE provider=?", (provider,))
        return {"ok": True}

    def token(self, provider, rejected=None):
        name = self.name(provider)
        connect_hint = ("Di «Conecta Google» desde el PC con el cliente configurado."
                        if provider == "google" else f"Conecta {name} desde Ajustes.")

        def current():
            row = self.db.execute("SELECT * FROM accounts WHERE provider=?", (provider,)).fetchone()
            if not row:
                raise AssistantError(connect_hint)
            return row

        def usable(row):
            return row["access"] and row["access"] != rejected and row["expires"] > time.time() + 60

        row = current()
        if usable(row):
            return row["access"]
        # Solo un proceso renueva el token (Spotify puede rotar el refresh token).
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = current()
            if usable(row):
                return row["access"]
            try:
                token = self.exchange(provider, {"grant_type": "refresh_token", "refresh_token": row["refresh"]})
            except ServiceError as error:
                if error.code == "invalid_grant":
                    self.db.execute("DELETE FROM accounts WHERE provider=?", (provider,))
                    self.db.commit()
                    raise AssistantError(f"El permiso de {name} ha caducado. Vuelve a conectar la cuenta.") from error
                raise AssistantError(f"No pude renovar el acceso a {name}. Comprueba la conexión y las credenciales.") from error
            self.db.execute("UPDATE accounts SET access=?, refresh=?, expires=? WHERE provider=?",
                            (token["access_token"], token.get("refresh_token") or row["refresh"],
                             time.time() + token.get("expires_in", 3600), provider))
            return token["access_token"]

    def api(self, provider, url, method="GET", body=None):
        token = self.token(provider)
        try:
            try:
                return request_json(url, method, body, {"Authorization": "Bearer " + token})
            except ServiceError as error:
                if error.status != 401:
                    raise
            token = self.token(provider, rejected=token)
            return request_json(url, method, body, {"Authorization": "Bearer " + token})
        except ServiceError as error:
            name = self.name(provider)
            if provider == "spotify" and error.status == 404 and "/me/player/" in url:
                message = "No hay un dispositivo activo. Abre Spotify, reproduce algo en tu móvil u ordenador y vuelve a pedírmelo."
            elif provider == "spotify" and error.status == 403:
                message = "Spotify no permite esta acción. Comprueba que tienes Premium y acceso a la aplicación de Spotify."
            elif error.status in (401, 403):
                message = f"{name} ha denegado el permiso. Revisa las API habilitadas y vuelve a conectar tu cuenta."
            elif error.status == 429:
                message = f"{name} ha recibido demasiadas peticiones. Espera un momento."
            else:
                message = f"No pude confirmar la respuesta de {name}. Comprueba la conexión."
            raise AssistantError(message) from error
