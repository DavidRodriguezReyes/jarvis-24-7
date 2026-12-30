"""Órdenes de tareas en español, con una bandeja local y las listas de Google Tasks."""

import re
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

from .accounts import AssistantError, setting


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFD", text.lower())
                   if not unicodedata.combining(c))


WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
DAY = (r"pasado ma[ñn]ana|ma[ñn]ana|hoy|lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo"
       r"|(?:dentro de|en) \d{1,3} d[ií]as?|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{4})?")
TASKS = "https://tasks.googleapis.com/tasks/v1"
PRIORITY = r"(?:con\s+)?prioridad\s+(alta|media|baja)"
CREATE = (r"(?:recu[eé]rdame|(?:crea|a[ñn]ade|agrega|apunta|anota|guarda|pon)"
          r"\s+(?:una?\s+|la\s+|el\s+)?(?:tarea|recordatorio)(?:\s+(?:de|para|que diga))?)"
          r"(?:\s*:\s*|\s+|$)(.*)")


def day_value(text, today):
    name = fold(text)
    if name in ("hoy", "manana", "pasado manana"):
        return today + timedelta(days=("hoy", "manana", "pasado manana").index(name))
    for i, weekday in enumerate(WEEKDAYS):
        if name == fold(weekday):
            return today + timedelta(days=(i - today.weekday()) % 7 or 7)
    if re.match(r"(en|dentro de) ", name):
        return today + timedelta(days=int(re.search(r"\d+", name)[0]))
    try:
        if "/" in name:
            parts = name.split("/")
            if len(parts) == 2:
                parts.append(str(today.year))
            return datetime.strptime("/".join(parts), "%d/%m/%Y").date()
        return date.fromisoformat(name)
    except ValueError as error:
        raise AssistantError("Esa fecha no existe. Puedes decir «mañana» o usar día/mes/año.") from error


def details(text, today):
    if re.search(r"\ba (?:las?|mediod[ií]a|medianoche)\b|\b\d{1,2}:\d{2}\b", text, re.I):
        raise AssistantError("Puedo guardar una fecha de vencimiento, pero no avisar a una hora. ¿Para qué día anoto la tarea?")
    priority = None
    match = re.search(r"(?:,\s*|\s+)" + PRIORITY + r"\b", text, re.I)
    if match:
        priority = match[1].lower()
        text = (text[:match.start()] + text[match.end():]).strip()
    due = None
    match = re.search(r"(?:^|[\s,]+)(?:(?:para|al?)\s+)?(?:el\s+)?(" + DAY + r")$", text, re.I)
    if not match:
        # «Recuérdame mañana llamar a Ana» es habitual en el dictado.
        match = re.match(r"(?:el\s+)?(" + DAY + r")\s+", text, re.I)
    if match:
        due = day_value(match[1], today).isoformat()
        text = text[:match.start()] + text[match.end():]
    return text.strip(" ,:«»\""), due, priority


def google_pages(accounts, base, **params):
    while True:
        page = accounts.api("google", base + "?" + urlencode({**params, "maxResults": 100}))
        yield from page.get("items") or []
        token = page.get("nextPageToken")
        if not token:
            return
        params["pageToken"] = token


def list_url(list_id):
    return TASKS + "/lists/" + quote(list_id, safe="") + "/tasks"


def google_task(db, list_id, task):
    key = (list_id, task["id"])
    lookup = "SELECT id FROM tasks WHERE google_list=? AND google_id=?"
    row = db.execute(lookup, key).fetchone()
    if not row:
        with db:
            db.execute("INSERT INTO tasks(google_list,google_id) VALUES (?,?) ON CONFLICT DO NOTHING", key)
            row = db.execute(lookup, key).fetchone()
    notes = task.get("notes") or ""
    priority = re.search(r"^Prioridad: (alta|media|baja)$", notes, re.M | re.I)
    return dict(id=row[0], title=task.get("title") or "(sin título)", due=(task.get("due") or "")[:10],
                priority=priority[1].lower() if priority else "media", completed=task.get("status") == "completed",
                google_list=list_id, google_id=task["id"], notes=notes)


def task_line(task):
    due = task["due"] or "sin fecha"
    return f"#{task['id']} {task['title']} · {due} · prioridad {task['priority']}"


class Organizer:
    def __init__(self, accounts, today):
        self.accounts = accounts
        self.db = accounts.db
        self.today = today
        self.focus_id = None

    def tasks(self, completed=False):
        items = [dict(row) for row in self.db.execute(
            "SELECT * FROM tasks WHERE google_list IS NULL AND completed=?", (completed,))]
        notice = ""
        if self.accounts.connected("google"):
            try:
                for lst in google_pages(self.accounts, TASKS + "/users/@me/lists"):
                    for task in google_pages(self.accounts, list_url(lst["id"]),
                                             showCompleted=str(completed).lower(), showHidden=str(completed).lower()):
                        if (task.get("status") == "completed") == completed:
                            items.append(google_task(self.db, lst["id"], task))
            except AssistantError as error:
                notice = f"Lista parcial: {error}"
        return items, notice

    def listing(self, query):
        query = fold(query)
        items, notice = self.tasks(bool(re.search(r"completad|hech[ao]|terminad", query)))
        today = self.today.isoformat()
        if "vencid" in query or "atrasad" in query:
            items = [t for t in items if t["due"] and t["due"] < today]
        elif "semana" in query:
            end = (self.today + timedelta(days=6)).isoformat()
            items = [t for t in items if t["due"] and today <= t["due"] <= end]
        elif "sin fecha" in query:
            items = [t for t in items if not t["due"]]
        else:
            match = re.search(r"\b(" + DAY + r")\b", query)
            if match:
                day = day_value(match[1], self.today).isoformat()
                items = [t for t in items if t["due"] == day]
        priority = re.search(PRIORITY, query)
        if priority:
            items = [t for t in items if t["priority"] == priority[1]]
        items.sort(key=lambda t: (t["due"] or "9999", ("alta", "media", "baja").index(t["priority"]),
                                  fold(t["title"]), t["id"]))
        if "por prioridad" in query:
            items.sort(key=lambda t: ("alta", "media", "baja").index(t["priority"]))
        lines = ([f"{len(items)} {'tarea' if len(items) == 1 else 'tareas'}:",
                  *(task_line(t) for t in items[:25])] if items else ["No hay tareas con ese filtro."])
        if len(items) > 25:
            lines.append("Te muestro las primeras 25. Puedes filtrar por fecha o prioridad.")
        if notice:
            lines.append(notice)
        elif len(items) == 1 and not items[0]["completed"]:
            self.focus_id = items[0]["id"]
        return "\n".join(lines)

    def plan(self):
        items, notice = self.tasks()
        today = self.today.isoformat()
        groups = [("Vencidas", [t for t in items if t["due"] and t["due"] < today]),
                  ("Para hoy", [t for t in items if t["due"] == today]),
                  ("A continuación", [t for t in items if not t["due"] or t["due"] > today])]
        lines = []
        for label, tasks in groups:
            tasks.sort(key=lambda t: (("alta", "media", "baja").index(t["priority"]), t["due"] or "9999", t["id"]))
            if tasks:
                lines.append(label + ":\n" + "\n".join(map(task_line, tasks[:3])))
        if notice:
            lines.append(notice)
        return "\n".join(lines) or "No tienes tareas pendientes."

    def create(self, text):
        title, due, priority = details(text, self.today)
        if not title:
            return "¿Qué tarea quieres que anote?"
        if len(title) > 500:
            return "Usa un título de hasta 500 caracteres."
        if self.accounts.connected("google"):
            lists = google_pages(self.accounts, TASKS + "/users/@me/lists")
            lst = next(lists, None) or self.accounts.api("google", TASKS + "/users/@me/lists", "POST", {"title": "Jarvis"})
            body = {"title": title}
            if due:
                body["due"] = due + "T00:00:00.000Z"
            if priority:
                body["notes"] = "Prioridad: " + priority
            remote = self.accounts.api("google", list_url(lst["id"]), "POST", body)
            task = google_task(self.db, lst["id"], remote)
            where = "en Google Tasks"
        else:
            with self.db:
                ref = self.db.execute("INSERT INTO tasks(title,due,priority) VALUES (?,?,?)",
                                      (title, due, priority or "media")).lastrowid
            task = dict(id=ref, title=title, due=due, priority=priority or "media")
            where = "en Jarvis"
        self.focus_id = task["id"]
        return f"Anotada {where}: {task_line(task)}."

    def change(self, text, operation):
        title, due, priority = details(text, self.today)
        if operation == "move" and not due:
            return "¿A qué fecha la muevo? Por ejemplo: «Aplaza la tarea 3 al viernes»."
        if operation == "priority" and not priority:
            return "Indica prioridad alta, media o baja."
        title = re.sub(r"^(?:(?:la|el|mi)\s+)?(?:tarea|recordatorio)\s*", "", title, flags=re.I)
        title = re.sub(r"\s+como\s+(?:hech[ao]|completad[ao])$", "", title, flags=re.I).strip(" «»\"")
        if not title:
            return "Dime el nombre o número de la tarea."
        ref = re.fullmatch(r"(?:#|n[uú]mero\s*)?(\d+)", title, re.I)
        if ref:
            notice = ""
            row = self.db.execute("SELECT * FROM tasks WHERE id=? AND completed=0", (ref[1],)).fetchone()
            matches = []
            if row and not row["google_list"]:
                matches = [dict(row)]
            elif row and self.accounts.connected("google"):
                url = list_url(row["google_list"]) + "/" + quote(row["google_id"], safe="")
                remote = self.accounts.api("google", url)
                if remote.get("status") != "completed" and not remote.get("deleted"):
                    matches = [google_task(self.db, row["google_list"], remote)]
        else:
            items, notice = self.tasks()
            query = fold(title)
            matches = [t for t in items if fold(t["title"]) == query] or [t for t in items if query in fold(t["title"])]
        if notice and (not ref or not matches):
            return notice + " No he modificado ninguna tarea."
        if not matches:
            return "No encuentro esa tarea entre las pendientes. Puedes pedirme «lista mis tareas»."
        if len(matches) > 1:
            return "Hay varias coincidencias. Repite la orden con el número de la tarea:\n" + "\n".join(map(task_line, matches[:12]))
        task = matches[0]
        if operation == "complete":
            changes, message = {"status": "completed"}, "Completada"
        elif operation == "move":
            changes, message = {"due": due + "T00:00:00.000Z"}, "Reprogramada para " + due
        else:
            notes = re.sub(r"^Prioridad: (alta|media|baja)$", "", task.get("notes", ""), flags=re.M | re.I).rstrip()
            changes, message = {"notes": (notes + "\nPrioridad: " + priority).strip()}, "Prioridad " + priority
        if task["google_list"]:
            url = list_url(task["google_list"]) + "/" + quote(task["google_id"], safe="")
            self.accounts.api("google", url, "PATCH", changes)
        else:
            with self.db:
                changed = self.db.execute(
                    "UPDATE tasks SET completed=?, due=COALESCE(?,due), priority=COALESCE(?,priority) WHERE id=? AND completed=0",
                    (operation == "complete", due if operation == "move" else None,
                     priority if operation == "priority" else None, task["id"])).rowcount
                if not changed:
                    return "Esa tarea ya no está pendiente."
        self.focus_id = None if operation == "complete" else task["id"]
        return f"{message}: #{task['id']} {task['title']}."

    def command(self, text):
        follow = re.fullmatch(r"(apl[aá]zala|posponla|mu[eé]vela|reprogr[aá]mala|compl[eé]tala|m[aá]rcala como hecha)(?:\s+(.+))?", text, re.I)
        if follow:
            ref = setting(self.db, "task_focus")
            if not ref:
                return "¿A qué tarea te refieres? Dime el nombre o el número."
            operation = "complete" if fold(follow[1]) in ("completala", "marcala como hecha") else "move"
            return self.change(f"tarea {ref} {follow[2] or ''}".strip(), operation)
        for operation, pattern in (
            ("complete", r"(?:completa|termina|marca como (?:hecha|completada)|da por hecha)\s+(.+)"),
            ("complete", r"marca\s+(.+\s+como\s+(?:hecha|completada))"),
            ("move", r"(?:aplaza|posp[oó]n|pospone|reprograma|mueve)\s+(.+)"),
            ("priority", r"(?:cambia|pon|asigna)\s+(?:a\s+)?((?:la\s+)?tarea\s+.+?\s+(?:con\s+)?prioridad\s+\w+)"),
        ):
            match = re.fullmatch(pattern, text, re.I)
            if match:
                return self.change(match[1], operation)
        match = re.fullmatch(CREATE, text, re.I)
        if match:
            return self.create(match[1])
        query = fold(text)
        if re.match(r"^que (?:es|son|significa)\b", query):
            return None
        if (re.search(r"\b(tareas?|recordatorios?|pendientes)\b", query) and
                re.match(r"^(?:(?:que|cuales|cuantas|dime|lista|enumera|muestra|muestrame|ver|consulta|lee|organiza|tengo|hay)\b|(?:mis |las )?(?:tareas|recordatorios|pendientes)\b)", query)):
            return self.listing(text)
        if re.fullmatch(r"que (?:tengo (?:que hacer\s*)?|me queda\s*)(?:para )?(?:hoy|manana|esta semana)?", query):
            return self.listing(text)
        return None
