"""Regresiones sin cuentas ni red: python -m unittest cloud.test_assistant"""

import io
import json
import os
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from cloud import conversation
from cloud.accounts import Accounts, AssistantError, ServiceError, open_store, setting
from cloud.assistant import run
from cloud.organizer import Organizer


class AssistantTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        env = patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "google-id", "GOOGLE_CLIENT_SECRET": "google-test",
                                      "SPOTIFY_CLIENT_ID": "spotify-id", "SPOTIFY_CLIENT_SECRET": "spotify-test"})
        env.start()
        self.addCleanup(env.stop)

    def chat(self, text):
        return list(run(self.directory, "chat", {"text": text}))[-1]

    def test_persistent_memory_and_creator(self):
        Path(self.directory, "config.json").write_text(json.dumps({"memories": ["Habla español."]}), encoding="utf-8-sig")
        for question in ("Jarvis, ¿quién te creó?", "¿Quién es el creador de Jarvis?", "¿Quién es su creador?",
                         "¿Quién te creó a ti?", "¿Tu creador quién es?", "¿Quién hizo a Jarvis?",
                         "Dime, ¿quién es tu creador exactamente?"):
            self.assertIn("David Rodríguez Reyes", self.chat(question)["answer"])
        self.chat("Recuerda que mi proyecto se llama Brújula")
        for _ in range(13):
            self.chat("Hola")
        with closing(open_store(self.directory)) as db:
            self.assertIn("Habla español.", setting(db, "memories"))
            self.assertTrue(any("Brújula" in m["content"] for m in conversation.recent_messages(db, "¿Cómo se llama mi proyecto?")))
        self.assertIn("Hola", self.chat("¿De qué hablamos la última vez?")["answer"])
        self.chat("Borra el historial")
        self.assertIn("Todavía no", self.chat("¿De qué hablamos la última vez?")["answer"])
        self.assertIn("Brújula", self.chat("¿Qué recuerdas de mí?")["answer"])

    def test_local_task_lifecycle_and_ambiguous_names(self):
        with closing(open_store(self.directory)) as db:
            org = Organizer(Accounts(db, self.directory), date(2026, 12, 31))
            self.assertIn("2027-01-01", org.command("Recuérdame llamar a Ana mañana con prioridad alta"))
            org.command("Añade una tarea llamar a Ana hoy")
            self.assertIn("varias coincidencias", org.command("Completa llamar a Ana"))
            self.assertIn("#1", org.command("Mis tareas de mañana"))
            self.assertIn("2027-01-02", org.command("Aplaza la tarea 2 pasado mañana"))
            self.assertIn("Prioridad baja", org.command("Pon la tarea 1 con prioridad baja"))
            self.assertIn("Completada", org.command("Completa la tarea 1"))
            self.assertNotIn("#1", org.command("Mis tareas pendientes"))
            self.assertIn("#1", org.command("Mis tareas completadas"))
            with self.assertRaisesRegex(AssistantError, "no avisar"):
                org.command("Recuérdame llamar a Ana a las cuatro")
            with self.assertRaisesRegex(AssistantError, "fecha no existe"):
                org.command("Recuérdame llamar el 31/02/2027")

    def test_google_tasks_across_pages_and_stable_references(self):
        with closing(open_store(self.directory)) as db:
            accounts = Accounts(db, self.directory)
            org = Organizer(accounts, date(2026, 12, 31))
            org.command("Crea una tarea local hoy")
            remote = {"id": "123", "title": "Preparar reunión", "due": "2027-01-01T00:00:00.000Z",
                      "status": "needsAction", "notes": "Notas previas\nPrioridad: alta"}
            with patch.object(accounts, "connected", return_value=True), patch.object(accounts, "api") as api:
                api.side_effect = [{"items": [{"id": "l1"}], "nextPageToken": "otras"},
                                   {"items": []}, {"items": [{"id": "l2"}]}, {"items": [remote]}]
                tasks = org.command("Mis tareas")
                self.assertIn("#1 local", tasks)
                self.assertIn("#2 Preparar reunión", tasks)
                self.assertIn("pageToken=otras", api.call_args_list[2].args[1])
                api.side_effect = [remote, {}]
                org.command("Cambia la tarea 2 con prioridad baja")
                self.assertEqual(api.call_args.args[2:], ("PATCH", {"notes": "Notas previas\nPrioridad: baja"}))
                api.side_effect = [{"items": [{"id": "l2"}]}, remote]
                org.command("Recuérdame preparar reunión mañana")
                self.assertEqual(api.call_args.args[2:], ("POST", {"title": "preparar reunión", "due": remote["due"]}))

    def test_follow_up_only_when_one_task_is_in_focus(self):
        self.chat("¿Puedes crear una tarea llamar a Ana?")
        self.assertIn("Reprogramada", self.chat("Aplázala al viernes")["answer"])
        self.assertIn("Completada", self.chat("Márcala como hecha")["answer"])
        self.assertIn("qué tarea", self.chat("Aplázala a mañana")["answer"])

    def test_spotify_oauth_refresh_and_playback(self):
        with closing(open_store(self.directory)) as db:
            accounts = Accounts(db, self.directory)
            redirect = "http://127.0.0.1:8787/oauth/spotify/callback"
            auth = accounts.authorize("spotify", redirect)
            state = auth["state"]
            token = {"access_token": "old", "refresh_token": "first", "expires_in": 0}
            with patch("cloud.accounts.request_json", return_value=token) as api:
                accounts.callback("spotify", redirect, state, state, "code")
                self.assertTrue(api.call_args.args[3]["Authorization"].startswith("Basic "))
                with self.assertRaises(AssistantError):
                    accounts.callback("spotify", redirect, state, state, "code")
                api.return_value = {"access_token": "new", "refresh_token": "second", "expires_in": 3600}
                self.assertEqual(accounts.token("spotify"), "new")
                self.assertEqual(api.call_args.args[2]["refresh_token"], "first")
            track = {"name": "Ejemplo", "uri": "spotify:track:example", "artists": [{"name": "Grupo"}]}
            with patch("cloud.accounts.request_json", side_effect=[{"tracks": {"items": [track]}}, {}]) as api:
                self.assertIn("Reproduciendo «Ejemplo»", self.chat("Pon Ejemplo en Spotify")["answer"])
                self.assertEqual(api.call_args.args[1:3], ("PUT", {"uris": [track["uri"]]}))
            with patch("cloud.accounts.request_json", side_effect=[{"tracks": {"items": [track]}}, {}]):
                self.assertIn("Reproduciendo «Ejemplo»", self.chat("Reproduce Bohemian Rhapsody")["answer"])
            with patch("cloud.accounts.request_json", side_effect=ServiceError(404)):
                self.assertIn("dispositivo activo", self.chat("Reanuda Spotify")["answer"])
            # «Abre Spotify y reproduce…»: abre la app y lanza la música en la misma orden.
            with patch("cloud.accounts.request_json", side_effect=[{"tracks": {"items": [track]}}, {}]) as api:
                self.assertIn("Reproduciendo «Ejemplo»", self.chat("Abre Spotify y reproduce Ejemplo")["answer"])
                self.assertEqual(api.call_args.args[1:3], ("PUT", {"uris": [track["uri"]]}))
            with patch("cloud.accounts.request_json", side_effect=ServiceError(404)):
                reply = self.chat("Abre la aplicación de Spotify y reproduzca música")
                self.assertEqual(reply["action"]["url"], "https://open.spotify.com/")
            self.assertEqual(self.chat("Abre Spotify")["action"]["url"], "https://open.spotify.com/")
            accounts.disconnect("spotify")
            self.assertEqual(self.chat("Pausa la música")["action"]["type"], "connect")

    def test_custom_app_connection_and_voice_commands(self):
        app = {"name": "GitHub", "authorize": "https://github.com/login/oauth/authorize",
               "token": "https://github.com/login/oauth/access_token", "scope": "read:user",
               "client_id": "gh-id", "client_secret": "gh-secret", "auth": "basic",
               "query": "https://api.github.com/user"}
        saved = list(run(self.directory, "apps", app))[-1]
        self.assertEqual(saved["id"], "github")
        status = list(run(self.directory, "status", {"local": True}))[-1]
        entry = next(item for item in status["providers"] if item["id"] == "github")
        self.assertEqual((entry["name"], entry["connected"], entry["client"]), ("GitHub", False, True))
        self.assertNotIn("google", [item["id"] for item in status["providers"]])
        auth = list(run(self.directory, "authorize",
                        {"provider": "github", "redirect": "http://127.0.0.1:8787/oauth/github/callback"}))[-1]
        params = parse_qs(urlparse(auth["url"]).query)
        self.assertEqual(params["client_id"], ["gh-id"])
        self.assertEqual(params["redirect_uri"], ["http://127.0.0.1:8787/oauth/github/callback"])
        self.assertEqual(self.chat("Conecta GitHub")["action"]["url"], "/api/github/connect")
        with self.assertRaisesRegex(AssistantError, "https"):
            list(run(self.directory, "apps", {**app, "name": "Mala", "authorize": "ftp://ejemplo"}))
        with self.assertRaisesRegex(AssistantError, "reservado"):
            list(run(self.directory, "apps", {**app, "name": "Google"}))
        with closing(open_store(self.directory)) as db:
            db.execute("INSERT INTO accounts VALUES ('github','token','refresh',0)")
            db.commit()
        status = list(run(self.directory, "status", {"local": True}))[-1]
        self.assertTrue(next(item for item in status["providers"] if item["id"] == "github")["connected"])
        with patch.object(Accounts, "api", return_value={"login": "david", "name": "David"}):
            self.assertIn("login: david", self.chat("Consulta GitHub")["answer"])
        self.assertIn("desconectado", self.chat("Desconecta GitHub")["answer"])
        status = list(run(self.directory, "status", {"local": True}))[-1]
        self.assertFalse(next(item for item in status["providers"] if item["id"] == "github")["connected"])
        self.assertTrue(list(run(self.directory, "apps", {"action": "remove", "id": "github"}))[-1]["ok"])
        status = list(run(self.directory, "status", {"local": True}))[-1]
        self.assertNotIn("github", [item["id"] for item in status["providers"]])

    def test_greeting_and_who_wrote(self):
        reply = self.chat("Buenos días")["answer"]
        self.assertTrue(any(word in reply for word in ("Buenos días", "Buenas tardes", "Buenas noches")))
        self.assertIn("señor", reply)
        self.assertIn("tareas", reply)  # plan del día
        with closing(open_store(self.directory)) as db:
            self.assertFalse(any("Buenos" in row["question"] for row in conversation.history(db, 5)))
        self.assertEqual(self.chat("Hola")["answer"], "Aquí estoy. ¿Qué necesitas?")
        self.assertIn("Autoriza tu cuenta de Google", self.chat("¿Quién me ha escrito?")["answer"])
        self.assertIn("No puedo leer WhatsApp", self.chat("¿Quién me ha escrito en el ws?")["answer"])

    def test_stream_and_context_for_each_model(self):
        cases = {
            "ollama": b'{"message":{"content":"Hola."},"done":false}\n{"done":true}\n',
            "openai": b'data: {"choices":[{"delta":{"content":"Hola."}}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
            "gemini": b'data: {"candidates":[{"content":{"parts":[{"text":"Hola."}]},"finishReason":"STOP"}]}\n\n',
        }
        for provider, data in cases.items():
            with self.subTest(provider=provider), patch.dict(os.environ, {"OPENAI_API_KEY": "test", "GEMINI_API_KEY": "test"}), \
                    patch("urllib.request.urlopen", return_value=io.BytesIO(data)):
                events = list(conversation.model_stream(provider, "model", conversation.SYSTEM,
                                                        [{"role": "user", "content": "Saluda"}], False))
                self.assertEqual(events, [{"delta": "Hola."}])
        self.chat("Recuerda que mi gato se llama Nilo")
        with patch("cloud.conversation.model_names", return_value=[("ollama", "mock")]), \
                patch("cloud.conversation.model_stream", return_value=iter([{"delta": "Tu gato "}, {"delta": "se llama Nilo."}])) as model:
            events = list(run(self.directory, "chat", {"text": "¿Cómo se llama mi gato?"}))
            self.assertEqual(events[-1]["answer"], "Tu gato se llama Nilo.")
            self.assertIn("David Rodríguez Reyes", model.call_args.args[2])
            self.assertTrue(any("Nilo" in m["content"] for m in model.call_args.args[3][:-1]))

    def test_cloud_pin_google_and_stream(self):
        with patch.dict(os.environ, {"JARVIS_DATA_DIR": self.directory, "JARVIS_PIN": "123987", "JARVIS_SECRET": "test-only"}):
            from cloud import server
        with patch.object(server, "DATA_DIR", Path(self.directory)):
            browser = server.app.test_client()
            self.assertEqual(browser.post("/api/chat/stream", json={"text": "Hola"}).status_code, 401)
            self.assertEqual(browser.post("/api/login", json={"pin": "123987"}).status_code, 200)
            auth = browser.get("/api/google/connect")
            params = parse_qs(urlparse(auth.location).query)
            route = "/oauth/callback?state=" + params["state"][0] + "&code=test"
            with patch("cloud.accounts.request_json", return_value={"access_token": "sample", "refresh_token": "sample-refresh"}):
                self.assertEqual(browser.get(route).status_code, 302)
                self.assertEqual(browser.get(route).status_code, 400)
            status = browser.get("/api/status").get_json()
            self.assertTrue(status["google"])
            self.assertNotIn("sample", json.dumps(status))
            saved = browser.post("/api/apps", json={"name": "GitHub", "authorize": "https://github.com/login/oauth/authorize",
                                                    "token": "https://github.com/login/oauth/access_token",
                                                    "client_id": "id", "client_secret": "secret"}).get_json()
            self.assertEqual(saved["id"], "github")
            self.assertIn("github", [item["id"] for item in browser.get("/api/status").get_json()["providers"]])
            self.assertTrue(browser.post("/api/apps", json={"action": "remove", "id": "github"}).get_json()["ok"])
            self.assertTrue(browser.post("/api/google/disconnect", json={}).get_json()["ok"])
            events = browser.post("/api/chat/stream", json={"text": "Quién es tu creador"}).data.splitlines()
            self.assertIn("David Rodríguez Reyes", json.loads(events[-1])["answer"])


if __name__ == "__main__":
    unittest.main()
