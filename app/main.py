"""Web pages. Handlers are plain functions, so slow AI calls run in worker threads."""
import csv
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from starlette.exceptions import HTTPException as AnyHTTPException

from . import exchange, labels, study
from .ai import AI, AIError
from .background import Loop, run_due_jobs, send_telegram
from .config import Config
from .db import DEFAULTS, JSON_FIELDS, Store, get_setting, set_setting, word_dict
from .text import MARK, find_use, hide, mark, normalise, visible

HERE = Path(__file__).parent
MAX_TEXT = 8000
Text = Annotated[str, Form(max_length=MAX_TEXT)]
OPEN_PATHS = ("/login", "/static/", "/health")


def highlight(sentence: str) -> Markup:
    """Show [[marked]] words in bold."""
    return Markup(MARK.sub(lambda m: f"<strong>{m.group(1)}</strong>", str(escape(sentence))))


def lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def fingerprint(card: dict, word: dict) -> str:
    """What a question showed. If the entry changes while it is open, the answer cannot be graded fairly."""
    shown = [word["definition"], word["key_ideas"], word["track"], study.question(card, word)]
    return hashlib.sha256(json.dumps(shown).encode()).hexdigest()[:16]


def edit_values(word: dict) -> dict:
    """The text fields of the edit form, as shown."""
    names = ("term", "definition", "part_of_speech", "pronunciation", "hook", "source", "note", "tags")
    return {n: word[n] for n in names} | {n: "\n".join(word[n]) for n in JSON_FIELDS} | {"starred": "1" if word["starred"] else ""}


class LoginLimit:
    """After five wrong passwords, refuse new tries for a while, longer each time."""

    def __init__(self):
        self.lock, self.wrong, self.until = threading.Lock(), 0, 0.0

    def blocked(self) -> bool:
        with self.lock:
            return time.monotonic() < self.until

    def record(self, right: bool):
        with self.lock:
            self.wrong = 0 if right else self.wrong + 1
            if self.wrong >= 5:
                self.until = time.monotonic() + min(900, 15 * 2 ** (self.wrong - 5))


def go(url: str, message: str = "") -> RedirectResponse:
    if message:
        url += ("&" if "?" in url else "?") + "msg=" + quote(message)
    return RedirectResponse(url, status_code=303)


def create_app(config: Config | None = None, ai=None, background: bool = True) -> FastAPI:
    config = config or Config()
    store = Store(config.db_path)
    ai = ai or AI(config.api_key, config.model)
    with store.tx() as db:
        secret = get_setting(db, "secret").encode()
        if not ai.enabled:
            db.execute("UPDATE words SET ai_state = '', ai_message = '' WHERE ai_state IN ('pending', 'failed')")
    # The password is part of the token, so changing it signs every browser out.
    session = hmac.new(secret, b"session:" + config.password.encode(), hashlib.sha256).hexdigest()

    limit = LoginLimit()
    known_hosts = {"localhost", *(h.strip().lower() for h in config.allowed_hosts.split(",") if h.strip())}

    def host_ok(host: str) -> bool:
        """Without a password, answer only to names that no other website can point here (DNS rebinding)."""
        try:
            name = urlsplit("//" + host).hostname or ""
        except ValueError:
            return False
        if name in known_hosts:
            return True
        try:
            return bool(ipaddress.ip_address(name))
        except ValueError:
            return False

    def signed_in(request: Request) -> bool:
        return hmac.compare_digest(request.cookies.get("vocab", "").encode(), session.encode())

    def remember(request: Request, response: Response):
        response.set_cookie("vocab", session, max_age=90 * 86400, httponly=True, samesite="lax", secure=request.url.scheme == "https")

    @asynccontextmanager
    async def lifespan(_):
        loops = [Loop(lambda: run_due_jobs(store, config)), describer] if background else []
        for loop in loops:
            loop.start()
        yield
        for loop in loops:
            loop.close()

    app = FastAPI(title="Vocab", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["highlight"] = highlight
    app.state.store, app.state.config, app.state.ai = store, config, ai

    def page(request: Request, name: str, status: int = 200, **context):
        context |= {"msg": request.query_params.get("msg", "")[:300], "ai_on": ai.enabled, "locked": bool(config.password),
                    "telegram_on": bool(config.telegram_token and config.telegram_chat)}
        return templates.TemplateResponse(request, name, context, status_code=status)

    def word_or_404(db, word_id: int) -> dict:
        word = study.get_word(db, word_id)
        if not word:
            raise HTTPException(404, "That word is not in the catalogue.")
        return word

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return PlainTextResponse("Request from another site refused.", 403)
        if not config.password and not host_ok(request.headers.get("host", "")):
            return PlainTextResponse("This address is not allowed. Add it to ALLOWED_HOSTS in .env, or set APP_PASSWORD.", 403)
        private = config.password and not request.url.path.startswith(OPEN_PATHS)
        if private and not signed_in(request):
            if request.method == "GET":
                return RedirectResponse("/login", 303)
            return page(request, "error.html", 401, detail="You were signed out, so nothing was saved. Go back to copy your text, then sign in.")
        response = await call_next(request)
        if private and request.method == "GET":
            remember(request, response)  # daily use never runs out
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AnyHTTPException)  # the framework's own errors too, such as an unknown address
    def show_error(request: Request, error: AnyHTTPException):
        return page(request, "error.html", error.status_code, detail=error.detail)

    @app.exception_handler(RequestValidationError)
    def show_invalid(request: Request, error: RequestValidationError):
        problems = [f"{str(e['loc'][-1]).replace('_', ' ')}: {e['msg'].lower()}" for e in error.errors()]
        return page(request, "error.html", 422, detail="Please go back and check the form. " + "; ".join(problems)[:500] + ".")

    @app.get("/health")
    def health():
        with store.tx() as db:
            db.execute("SELECT 1 FROM words LIMIT 1")
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------ sign in

    @app.get("/login")
    def login_form(request: Request):
        return page(request, "login.html") if config.password else go("/")

    @app.post("/login")
    def login(request: Request, password: Annotated[str, Form(max_length=500)] = ""):
        if not config.password:
            return go("/")
        if limit.blocked():
            return page(request, "login.html", 429, error="Too many wrong passwords. Wait a little, then try again.")
        right = hmac.compare_digest(password.encode(), config.password.encode())
        limit.record(right)
        if not right:
            return page(request, "login.html", 401, error="That password is not right.")
        reply = go("/")
        remember(request, reply)
        return reply

    @app.post("/logout")
    def logout():
        reply = go("/login")
        reply.delete_cookie("vocab")
        return reply

    # ------------------------------------------------------------ home and progress

    @app.get("/")
    def home(request: Request):
        today = config.today()
        with store.tx() as db:
            tasks = exchange.collect(db)
            return page(request, "home.html", due=study.counts(db, today), writing=study.writing_due(db, today),
                        waiting=0 if ai.enabled else sum(map(len, tasks.values())),
                        unjudged=tasks["sentence"] if ai.enabled else [], spelling=spelling_questions(db),
                        looking=db.execute("SELECT COUNT(*) FROM words WHERE ai_state = 'pending'").fetchone()[0],
                        progress=study.progress(db, today), suggested=study.suggestions(db),
                        undefined=db.execute("SELECT COUNT(*) FROM words WHERE status = 'queued' AND definition = '' AND ai_state NOT IN ('pending', 'spelling')").fetchone()[0],
                        total=db.execute("SELECT COUNT(*) FROM words").fetchone()[0])

    def spelling_questions(db):
        return db.execute("SELECT id, term FROM words WHERE ai_state = 'spelling' ORDER BY id LIMIT 10").fetchall()

    # ------------------------------------------------------------ catalogue

    def describe(word_id: int) -> bool:
        """Fill in empty fields with AI. Never overwrites what the user wrote. False means: stop and try later."""
        with store.tx() as db:
            word = study.get_word(db, word_id)
        if not word:
            return True
        try:
            entry = ai.describe(word["term"], word["source"], word["definition"])
        except Exception as error:
            wait = isinstance(error, AIError) and error.wait
            if not isinstance(error, AIError):
                logging.getLogger("vocab").exception("describing a word failed")
            with store.tx() as db:
                db.execute("UPDATE words SET ai_state = ?, ai_message = ? WHERE id = ? AND ai_state = 'pending'",
                           ("pending" if wait else "failed", str(error) if isinstance(error, AIError) else "The lookup failed.", word_id))
            return not wait
        asked = word
        with store.tx() as db:
            word = study.get_word(db, word_id)
            if not word or any(word[k] != asked[k] for k in ("term", "source", "definition")):
                return True  # edited meanwhile: still pending, so it is looked up again
            fill_entry(db, word, entry.model_dump())
        return True

    def fill_entry(db, word: dict, entry: dict):
        """Store an AI entry in the empty fields only. A likely misspelling waits for the user instead."""
        suggestion = " ".join(entry["spelling_suggestion"].split())[:100]
        if exchange.misspelt(word, suggestion):
            db.execute("UPDATE words SET ai_state = 'spelling', ai_message = ? WHERE id = ?", (suggestion, word["id"]))
            return
        fields = ("definition", "key_ideas", "part_of_speech", "pronunciation", "examples", "synonyms", "forms", "collocations", "hook", "situations", "themes")
        found = {k: entry[k] for k in fields}
        exchange.refine(word["term"], found)
        # The model's own brackets are not trusted: the gap must match what will be accepted as the answer.
        found["examples"] = [mark(e, word["term"], found["forms"], trust=False) for e in found["examples"]]
        fill_gaps(db, word, found, ai_state="done", ai_message="")
        settle_purpose(db, word, entry)

    def settle_purpose(db, word: dict, entry: dict):
        """Recognise or Use, if the user left that to AI."""
        track = labels.purpose(entry["purpose"])
        if word["purpose_ai"] == "waiting" and track:
            study.set_track(db, config.today(), word, track)
            db.execute("UPDATE words SET purpose_ai = 'done', purpose_why = ? WHERE id = ?", (" ".join(entry["purpose_reason"].split())[:500], word["id"]))

    def fill_gaps(db, word: dict, found: dict, **also):
        changes = {k: json.dumps(v) if k in JSON_FIELDS else v for k, v in found.items() if not word[k]} | also
        db.execute(f"UPDATE words SET {', '.join(k + ' = ?' for k in changes)} WHERE id = ?", [*changes.values(), word["id"]])

    def describe_pending():
        """Look up waiting words one at a time. The queue is in the database, so a restart loses nothing."""
        while ai.enabled:
            with store.tx() as db:
                row = db.execute("SELECT id FROM words WHERE ai_state = 'pending' ORDER BY id LIMIT 1").fetchone()
            if not row or not describe(row["id"]):
                return

    describer = Loop(describe_pending)
    app.state.describe_pending = describe_pending

    def add_word(db, term: str, status: str, track: str, **fields) -> int:
        extra = {"ai_state": "pending" if ai.enabled else "", **fields}
        extra["examples"] = json.dumps([mark(e, term) for e in extra.get("examples", [])])
        names = ["term", "status", "track", "created_day", *extra]
        cursor = db.execute(f"INSERT INTO words ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                            [term, status, track, config.today().isoformat(), *extra.values()])
        return cursor.lastrowid

    def clean_term(term: str) -> str:
        term = " ".join(visible(term).split())
        if not normalise(term) or len(term) > 100:
            raise HTTPException(400, "A word or phrase needs between 1 and 100 characters.")
        return term

    def purpose(value: str) -> tuple[str, str, str]:
        # Until AI has decided, a word is studied as a Recognise word.
        choices = {"recognise": ("queued", "recognise", ""), "use": ("queued", "use", ""), "saved": ("saved", "recognise", ""), "ai": ("queued", "recognise", "waiting")}
        if value not in choices:
            raise HTTPException(400, "Unknown choice.")
        return choices[value]

    def same_term(db, term: str):
        return db.execute("SELECT id, definition FROM words WHERE term = ? COLLATE NOCASE", (term,)).fetchall()

    @app.get("/add")
    def add_form(request: Request):
        return page(request, "add.html", form={}, same=[])

    @app.post("/add")
    def add(request: Request, term: Text, definition: Text = "", source: Text = "", note: Text = "",
            tags: Text = "", goal: Text = "recognise", starred: Text = "", another_sense: Text = ""):
        term, (status, track, purpose_ai) = clean_term(term), purpose(goal)
        with store.tx() as db:
            same = same_term(db, term)
            if same and not another_sense:
                form = {"term": term, "definition": definition, "source": source, "note": note, "tags": tags, "goal": goal, "starred": starred}
                return page(request, "add.html", 409, form=form, same=same)
            word_id = add_word(db, term, status, track, definition=definition.strip(), source=mark(source, term),
                               note=note.strip(), tags=clean_tags(tags), starred=int(bool(starred)), purpose_ai=purpose_ai)
        describer.wake()
        return go(f"/words/{word_id}", f"“{term}” added.")

    @app.post("/add/many")
    def add_many(many: Annotated[str, Form(max_length=200_000)], goal: Text = "recognise", tags: Text = "", fill: Text = ""):
        status, track, purpose_ai = purpose(goal)
        added, skipped, seen = [], 0, set()
        with store.tx() as db:
            for line in lines(many):
                term, _, definition = (part.strip() for part in line.partition("|"))
                term = " ".join(term.split())
                if not normalise(term) or len(term) > 100 or normalise(term) in seen or same_term(db, term):
                    skipped += 1
                    continue
                seen.add(normalise(term))
                added.append(add_word(db, term, status, track, definition=definition, tags=clean_tags(tags), purpose_ai=purpose_ai,
                                      ai_state="pending" if ai.enabled and (fill or purpose_ai) else ""))
        describer.wake()
        message = f"{len(added)} added." + (f" {skipped} skipped (already in the catalogue, repeated or not valid)." if skipped else "")
        return go("/words", message)

    def clean_tags(text: str) -> str:
        return ", ".join(dict.fromkeys(t.strip().lower() for t in text.split(",") if t.strip()))

    @app.get("/words")
    def catalogue(request: Request, q: str = "", show: str = "", tag: str = "", kind: str = "", theme: str = "", start: int = 0):
        where, args = ["1"], []
        if q.strip():
            like = "%" + re.sub(r"([%_\\])", r"\\\1", q.strip()) + "%"
            where.append("(term LIKE ? ESCAPE '\\' OR definition LIKE ? ESCAPE '\\' OR note LIKE ? ESCAPE '\\' OR source LIKE ? ESCAPE '\\')")
            args += [like] * 4
        if tag:
            where.append("', ' || tags || ',' LIKE ? ESCAPE '\\'")
            args.append("%, " + re.sub(r"([%_\\])", r"\\\1", tag) + ",%")
        if kind:
            where.append("part_of_speech = ?")
            args.append(kind)
        if theme:
            where.append("themes LIKE ? ESCAPE '\\'")
            args.append('%"' + re.sub(r"([%_\\])", r"\\\1", theme) + '"%')
        filters = {"recognise": "track = 'recognise' AND status <> 'saved'", "use": "track = 'use' AND status <> 'saved'",
                   "saved": "status = 'saved'", "internalised": "internalised_day IS NOT NULL",
                   "todo": "(definition = '' OR ai_state IN ('spelling', 'failed'))", "starred": "starred = 1"}
        where.append(filters.get(show, "1"))
        size, start = 100, max(0, start)
        with store.tx() as db:
            condition = " AND ".join(where)
            total = db.execute(f"SELECT COUNT(*) FROM words WHERE {condition}", args).fetchone()[0]
            rows = db.execute(f"SELECT * FROM words WHERE {condition} ORDER BY id DESC LIMIT ? OFFSET ?", [*args, size, start]).fetchall()
            words = [word_dict(r) for r in rows]
            for word in words:
                word["stage"] = study.stage(db, word)
            tags = sorted({t for r in db.execute("SELECT DISTINCT tags FROM words WHERE tags <> ''") for t in r["tags"].split(", ")})
            kinds = [r[0] for r in db.execute("SELECT DISTINCT part_of_speech FROM words WHERE part_of_speech <> '' ORDER BY 1")]
            used = {t for r in db.execute("SELECT DISTINCT themes FROM words") for t in json.loads(r["themes"])}
        return page(request, "words.html", words=words, total=total, keep={"q": q, "show": show, "tag": tag, "kind": kind, "theme": theme},
                    tags=tags, kinds=kinds, themes=[t for t in labels.THEMES if t in used], start=start, size=size)

    @app.get("/words/{word_id}")
    def word_page(request: Request, word_id: int):
        return show_word(request, word_id)

    def show_word(request: Request, word_id: int, status: int = 200, use_text: str = "", use_error: str = ""):
        with store.tx() as db:
            word = word_or_404(db, word_id)
            return page(request, "word.html", status, use_text=use_text, use_error=use_error, word=word, stage=study.stage(db, word), checklist=study.checklist(db, word),
                        cards=study.cards_of(db, word_id),
                        sentences=db.execute("SELECT * FROM sentences WHERE word_id = ? ORDER BY id DESC", (word_id,)).fetchall(),
                        uses=db.execute("SELECT * FROM uses WHERE word_id = ? ORDER BY id DESC", (word_id,)).fetchall(),
                        history=db.execute("SELECT direction, COUNT(*) AS n, SUM(correct) AS ok FROM reviews WHERE word_id = ? AND phase = 'review' GROUP BY direction", (word_id,)).fetchall())

    @app.get("/words/{word_id}/edit")
    def edit_form(request: Request, word_id: int):
        with store.tx() as db:
            word = word_or_404(db, word_id)
            return page(request, "edit.html", word=word, base=json.dumps(edit_values(word)), types=labels.TYPES, themes=labels.THEMES)

    @app.post("/words/{word_id}/edit")
    def edit(word_id: int, term: Text, definition: Text = "", part_of_speech: Text = "", pronunciation: Text = "", key_ideas: Text = "",
             examples: Text = "", synonyms: Text = "", forms: Text = "", collocations: Text = "", situations: Text = "", hook: Text = "",
             source: Text = "", note: Text = "", tags: Text = "", starred: Text = "", themes: Annotated[list[str], Form()] = [], base: Annotated[str, Form(max_length=200_000)] = "{}"):
        sent = {"term": term, "definition": definition, "part_of_speech": part_of_speech, "pronunciation": pronunciation, "key_ideas": key_ideas,
                "examples": examples, "synonyms": synonyms, "forms": forms, "collocations": collocations, "situations": situations, "hook": hook,
                "source": source, "note": note, "tags": tags, "starred": starred, "themes": "\n".join(themes)}
        try:
            shown = dict(json.loads(base))
        except (ValueError, TypeError):
            shown = {}
        tidy = lambda text: str(text).replace("\r\n", "\n").strip()
        # Only what the user changed is saved, so results that arrived meanwhile are not wiped.
        changed = {k for k, v in sent.items() if k not in shown or tidy(v) != tidy(shown[k])}
        term, form_list = clean_term(term), lines(forms)
        values = {
            "term": term, "definition": definition.strip(), "part_of_speech": part_of_speech.strip(), "pronunciation": pronunciation.strip(),
            "key_ideas": json.dumps(lines(key_ideas)), "examples": json.dumps([mark(e, term, form_list) for e in lines(examples)]),
            "synonyms": json.dumps(lines(synonyms)), "forms": json.dumps(form_list), "collocations": json.dumps(lines(collocations)),
            "situations": json.dumps(lines(situations)), "hook": hook.strip(), "source": mark(source, term, form_list), "note": note.strip(),
            "tags": clean_tags(tags), "starred": int(bool(starred)), "themes": json.dumps(labels.themes(themes)),
        }
        values = {k: v for k, v in values.items() if k in changed}
        with store.tx() as db:
            word_or_404(db, word_id)
            if values:
                db.execute(f"UPDATE words SET {', '.join(k + ' = ?' for k in values)} WHERE id = ?", [*values.values(), word_id])
        return go(f"/words/{word_id}", "Saved.")

    @app.post("/words/{word_id}/describe")
    def describe_again(word_id: int):
        if not ai.enabled:
            return go("/ai")
        with store.tx() as db:
            word_or_404(db, word_id)
            db.execute("UPDATE words SET ai_state = 'pending', ai_message = '' WHERE id = ?", (word_id,))
        describer.wake()
        return go(f"/words/{word_id}")

    @app.post("/words/{word_id}/spelling")
    def spelling(word_id: int, accept: Text = ""):
        with store.tx() as db:
            word = word_or_404(db, word_id)
            if word["ai_state"] == "spelling":
                term = word["ai_message"] if accept else word["term"]
                db.execute("UPDATE words SET term = ?, spelling_ok = 1, ai_state = ?, ai_message = '' WHERE id = ?",
                           (term, "pending" if ai.enabled else "", word_id))
        describer.wake()
        return go(f"/words/{word_id}")

    @app.post("/words/describe-missing")
    def describe_missing():
        with store.tx() as db:
            n = db.execute("UPDATE words SET ai_state = 'pending', ai_message = '' WHERE (definition = '' OR ai_state = 'failed') AND ai_state NOT IN ('pending', 'spelling')").rowcount if ai.enabled else 0
        describer.wake()
        return go("/words?show=todo", f"Looking up {n} words.") if ai.enabled else go("/ai")

    @app.post("/words/{word_id}/track")
    def change_track(word_id: int, track: Text, back: Text = ""):
        if track not in ("recognise", "use"):
            raise HTTPException(400, "Unknown track.")
        with store.tx() as db:
            word = word_or_404(db, word_id)
            study.set_track(db, config.today(), word, track)
            db.execute("UPDATE words SET purpose_ai = '', purpose_why = '' WHERE id = ?", (word_id,))  # the user's choice stands
        return go("/" if back == "home" else f"/words/{word_id}", f"“{word['term']}” is now a {track.capitalize()} word.")

    @app.post("/words/{word_id}/purpose")
    def leave_purpose_to_ai(word_id: int):
        with store.tx() as db:
            word_or_404(db, word_id)
            db.execute("UPDATE words SET purpose_ai = 'waiting', purpose_why = '' WHERE id = ?", (word_id,))
            if ai.enabled:
                db.execute("UPDATE words SET ai_state = 'pending', ai_message = '' WHERE id = ? AND ai_state <> 'spelling'", (word_id,))
        describer.wake()
        return go(f"/words/{word_id}")

    @app.post("/ai/purposes")
    def leave_all_purposes_to_ai():
        """Words added before AI could decide. The preview still lets the user keep any of them as they are."""
        with store.tx() as db:
            n = db.execute("UPDATE words SET purpose_ai = 'waiting' WHERE purpose_ai = '' AND status <> 'saved'").rowcount
        return go("/ai", f"{n} {'word is' if n == 1 else 'words are'} in the queue for AI to decide.")

    @app.post("/words/{word_id}/status")
    def change_status(word_id: int, status: Text):
        if status not in ("saved", "queued"):
            raise HTTPException(400, "Unknown status.")
        with store.tx() as db:
            study.set_status(db, config.today(), word_or_404(db, word_id), status)
        return go(f"/words/{word_id}", "Reviews paused. All progress is kept." if status == "saved" else "Back in study.")

    @app.post("/words/{word_id}/star")
    def star(word_id: int):
        with store.tx() as db:
            word_or_404(db, word_id)
            db.execute("UPDATE words SET starred = 1 - starred WHERE id = ?", (word_id,))
        return go(f"/words/{word_id}")

    @app.post("/words/{word_id}/uses")
    def add_use(request: Request, word_id: int, text: Text):
        with store.tx() as db:
            word = word_or_404(db, word_id)
            if not find_use(text, word["term"], word["forms"]):
                study_error = f"“{word['term']}” was not found in that text. If you used an unusual form, add it under Edit, More fields, Other forms."
            else:
                study_error = ""
                study.log_use(db, config.today(), word_id, text.strip())
        if study_error:
            return show_word(request, word_id, 400, use_text=text, use_error=study_error)
        return go(f"/words/{word_id}", "Real use logged.")

    @app.post("/words/{word_id}/delete")
    def delete(word_id: int, confirm: Text = ""):
        with store.tx() as db:
            word = word_or_404(db, word_id)
            if normalise(confirm) != normalise(word["term"]):
                return go(f"/words/{word_id}/edit", "Not deleted: the word you typed does not match.")
            db.execute("DELETE FROM words WHERE id = ?", (word_id,))
        return go("/words", f"“{word['term']}” deleted.")

    # ------------------------------------------------------------ study

    @app.get("/study")
    def study_page(request: Request, skip: int = 0):
        today = config.today()
        with store.tx() as db:
            item, due = study.next_item(db, today, skip), study.counts(db, today)
            if not item:
                return page(request, "done.html", due=due, spelling=spelling_questions(db), writing=study.writing_due(db, today), extra=study.extra_words(db, today),
                            answered=db.execute("SELECT COUNT(*) FROM reviews WHERE day = ?", (today.isoformat(),)).fetchone()[0])
            if item[0] == "define":
                word = item[1]
                waiting = sorted(exchange.collect(db)["word"], key=lambda t: t.key != word["id"])[:exchange.LIMITS["word"]]
                return page(request, "define.html", word=word, prompt=exchange.prompt(waiting), batch=len(waiting))
            if item[0] == "new":
                return page(request, "new.html", word=item[1], due=due)
            if item[0] == "sentence":
                return page(request, "sentence.html", word=item[1], cue=hide(item[1]["definition"], item[1]["term"], item[1]["forms"]), situation=study.next_situation(db, item[1]), due=due, extra=False)
            _, card, word = item
            hint = "That fits, but it is not the word you are learning here. Try again." if request.query_params.get("synonym") else ""
            return page(request, "card.html", card=card, word=word, ask=study.question(card, word), shown=fingerprint(card, word), due=due, hint=hint,
                        check=exchange.recall_prompt(word) if card["direction"] == "meaning" else "", slot=exchange.ANSWER)

    @app.post("/study/define/{word_id}")
    def define(word_id: int, definition: Text = ""):
        with store.tx() as db:
            word_or_404(db, word_id)
            db.execute("UPDATE words SET definition = ? WHERE id = ? AND definition = ''", (definition.strip(), word_id))
        return go("/study")

    @app.post("/study/new/{word_id}")
    def introduce(word_id: int, action: Text = "learn"):
        with store.tx() as db:
            word = word_or_404(db, word_id)
            if action == "save":
                study.set_status(db, config.today(), word, "saved")
            elif study.new_allowance(db, config.today())[word["track"]] > 0:
                study.introduce(db, config.today(), word)
        return go("/study")

    @app.post("/study/card/{card_id}")
    def answer_card(request: Request, card_id: int, seen: Annotated[int, Form()], result: Text = "", typed: Text = "",
                    ideas: Annotated[int, Form()] = 0, response_ms: Annotated[int, Form()] = 0, shown: Text = ""):
        today = config.today()
        with store.tx() as db:
            row = db.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
            # A double click or an old tab must not answer the same question twice.
            if not row or row["seen"] != seen or row["due"] > today.isoformat():
                return go("/study")
            card, word = dict(row), word_or_404(db, row["word_id"])
            if shown != fingerprint(card, word):
                return go("/study", "That entry changed while you were answering, so nothing was counted.")
            ms = response_ms if 0 < response_ms < 600_000 else None
            now = config.now().isoformat(timespec="seconds")
            if card["direction"] == "produce":
                verdict = study.grade_produced(card, word, typed)
                if verdict == "synonym":
                    return go("/study?synonym=1")
                form = study.question(card, word)["form"]
                study.answer(db, today, now, card, verdict == "right", typed.strip(), ms)
                return page(request, "result.html", word=study.get_word(db, word["id"]), verdict=verdict, typed=typed.strip(), form=form,
                            due=study.counts(db, today))
            # On the Use track the meaning only counts if every key idea was there.
            needed = len(word["key_ideas"]) if word["track"] == "use" else 0
            study.answer(db, today, now, card, result == "right" and ideas >= needed, typed.strip(), ms)
        return go("/study")

    @app.post("/study/undo")
    def undo(last: Annotated[int, Form()] = 0):
        with store.tx() as db:
            done = study.undo(db, config.today(), last)
        return go("/study", "" if done or last else "There is no answer from today to take back.")

    # ------------------------------------------------------------ sentences

    @app.get("/study/extra")
    def extra_sentence(request: Request):
        """Optional extra practice on a quiet day."""
        with store.tx() as db:
            words = study.extra_words(db, config.today())[:8]
            if not words:
                return go("/study", "No Use words are ready for extra practice today.")
            done = db.execute("SELECT COUNT(*) FROM sentences").fetchone()[0]
            word = words[done % len(words)]
            return page(request, "sentence.html", word=word, cue=hide(word["definition"], word["term"], word["forms"]), situation=study.next_situation(db, word), due=study.counts(db, config.today()), extra=True)

    @app.post("/sentence/{word_id}")
    def submit_sentence(word_id: int, situation: Text, text: Text):
        text, today = text.strip(), config.today()
        with store.tx() as db:
            word = word_or_404(db, word_id)
        if not text:
            return go("/study", "Write a sentence first.")
        passed, judge, feedback = None, "self", {}
        if not find_use(text, word["term"], word["forms"]):
            passed, judge, feedback = False, "missing", {"main_issue": f"The word was “{word['term']}”, and it is not in your sentence."}
        # Saved before the AI is asked, so that nothing written is ever lost.
        with store.tx() as db:
            if study.repeats(db, word_id, text):
                passed, judge, feedback = False, "repeat", {"main_issue": "You have used this exact sentence before. A new situation needs a new one."}
            sentence_id = study.record_sentence(db, today, word, situation, text, passed, judge, feedback)
        if passed is None and ai.enabled:
            try:
                check = ai.check_sentence(word, situation, text)
                feedback = check.model_dump()
            except AIError as error:
                check, feedback = None, {"error": str(error)}
            with store.tx() as db:
                row = db.execute("SELECT passed FROM sentences WHERE id = ?", (sentence_id,)).fetchone()
                if row and row["passed"] is None:
                    db.execute("UPDATE sentences SET feedback = ? WHERE id = ?", (json.dumps(feedback), sentence_id))
                    if check:
                        study.judge_sentence(db, today, sentence_id, check.passed, "ai")
        return go(f"/sentence/result/{sentence_id}")

    def one_sentence(tasks: dict, sentence_id: int) -> dict:
        return {"sentence": [t for t in tasks["sentence"] if t.key == sentence_id]}

    def sentence_or_404(db, sentence_id: int) -> dict:
        row = db.execute("SELECT * FROM sentences WHERE id = ?", (sentence_id,)).fetchone()
        if not row:
            raise HTTPException(404, "That sentence was not found.")
        return dict(row) | {"feedback": json.loads(row["feedback"]), "rewrite_feedback": json.loads(row["rewrite_feedback"])}

    @app.get("/sentence/result/{sentence_id}")
    def sentence_result(request: Request, sentence_id: int):
        with store.tx() as db:
            sentence = sentence_or_404(db, sentence_id)
            tasks = one_sentence(exchange.collect(db), sentence_id)
            return page(request, "sentence_result.html", s=sentence, word=word_or_404(db, sentence["word_id"]),
                        prompt=exchange.prompt(tasks["sentence"]) if tasks["sentence"] else "")

    @app.post("/sentence/result/{sentence_id}/judge")
    def judge(sentence_id: int, checks: Annotated[list[str], Form()] = [], overrule: Text = ""):
        with store.tx() as db:
            sentence = sentence_or_404(db, sentence_id)
            if overrule in ("pass", "fail") and sentence["judge"] in ("ai", "overruled"):
                study.judge_sentence(db, config.today(), sentence_id, overrule == "pass", "overruled")
            elif overrule == "used" and sentence["judge"] == "missing":
                db.execute("UPDATE sentences SET passed = NULL, judge = 'self', feedback = '{}' WHERE id = ?", (sentence_id,))
            elif sentence["passed"] is None:
                study.judge_sentence(db, config.today(), sentence_id, {"meaning", "shows", "fits", "grammar", "natural"} <= set(checks), "self")
        return go(f"/sentence/result/{sentence_id}")

    @app.post("/sentence/result/{sentence_id}/rewrite")
    def rewrite(sentence_id: int, text: Text):
        with store.tx() as db:
            sentence = sentence_or_404(db, sentence_id)
            word = word_or_404(db, sentence["word_id"])
        if text.strip() and not sentence["rewrite"]:
            feedback = {}
            if ai.enabled:
                try:
                    feedback = ai.check_sentence(word, sentence["situation"], text.strip()).model_dump()
                except AIError as error:
                    feedback = {"error": str(error)}
            with store.tx() as db:
                db.execute("UPDATE sentences SET rewrite = ?, rewrite_feedback = ? WHERE id = ?", (text.strip(), json.dumps(feedback), sentence_id))
        return go(f"/sentence/result/{sentence_id}")

    # ------------------------------------------------------------ free writing

    @app.get("/write")
    def write_page(request: Request):
        with store.tx() as db:
            current = db.execute("SELECT * FROM writings WHERE state <> 'done' ORDER BY id DESC LIMIT 1").fetchone()
            past = db.execute("SELECT * FROM writings WHERE state = 'done' ORDER BY id DESC LIMIT 30").fetchall()
            return page(request, "write.html", current=current, past=past, ready=bool(study.writing_targets(db, config.today(), 1)))

    @app.post("/write/new")
    def new_writing(swap: Text = ""):
        """Set an essay question. swap replaces the open one, and keeps what was typed."""
        with store.tx() as db:
            current = db.execute("SELECT * FROM writings WHERE state <> 'done' ORDER BY id DESC LIMIT 1").fetchone()
            if current and not (swap and current["state"] == "open"):
                return go("/write")
            seen = {r["prompt"] for r in db.execute("SELECT prompt FROM writings")}
            targets = study.writing_targets(db, config.today())
            number = db.execute("SELECT COUNT(*) FROM writings").fetchone()[0]
        prompt = ""
        if ai.enabled and targets:
            try:
                prompt = ai.writing_prompt(targets)
                if study.found_in(prompt, targets):
                    prompt = ""  # it gave a word away
            except AIError:
                pass
        if not prompt:
            questions = study.ESSAY_QUESTIONS
            if current and current["prompt"] in questions:
                number = questions.index(current["prompt"]) + 1  # so that swapping walks through the list
            ordered = [questions[(number + i) % len(questions)] for i in range(len(questions))]
            prompt = next((q for q in ordered if q not in seen), ordered[0])
        with store.tx() as db:
            if current:
                db.execute("UPDATE writings SET prompt = ? WHERE id = ? AND state = 'open'", (prompt, current["id"]))
                return go("/write")
            if not db.execute("SELECT 1 FROM writings WHERE state <> 'done'").fetchone():
                db.execute("INSERT INTO writings (day, prompt) VALUES (?, ?)", (config.today().isoformat(), prompt))
        return go("/write")

    @app.post("/write/{writing_id}")
    def submit_writing(request: Request, writing_id: int, text: Text):
        text = text.strip()
        if not text:
            return go("/write", "Write something first.")
        with store.tx() as db:
            row = db.execute("SELECT * FROM writings WHERE id = ?", (writing_id,)).fetchone()
            if not row or row["state"] != "open":
                if row and row["text"] == text:
                    return go("/write")
                return page(request, "error.html", 409, detail="This piece was already finished somewhere else. Here is what you just wrote, so you can copy it.", kept=text)
            words = [w for w in study.found_in(text, study.use_words(db)) if not study.found_in(row["prompt"], [w])]
            missed = [w["id"] for w in study.writing_targets(db, config.today()) if w["id"] not in {f["id"] for f in words}]
            db.execute("UPDATE writings SET text = ?, state = 'checking' WHERE id = ?", (text, writing_id))
        verdicts, overall, problem = {}, "", ""
        if ai.enabled:
            try:
                check = ai.check_writing(row["prompt"], text, words)
                overall = check.overall
                verdicts = {u.id: u for u in check.uses}
            except AIError as error:
                problem = str(error)
            except Exception:
                logging.getLogger("vocab").exception("writing check failed")
                problem = "The check failed."
        found = []
        for word in words:
            verdict = verdicts.get(word["id"])
            found.append({"id": word["id"], "term": word["term"], "correct": bool(verdict and verdict.correct), "comment": verdict.comment if verdict else ""})
        feedback = {"found": found, "missed": missed, "overall": overall, "problem": problem}
        with store.tx() as db:
            db.execute("UPDATE writings SET state = 'done', day = ?, feedback = ? WHERE id = ?",
                       (config.today().isoformat(), json.dumps(feedback), writing_id))
        return go(f"/write/{writing_id}")

    @app.get("/write/{writing_id}")
    def writing_result(request: Request, writing_id: int):
        with store.tx() as db:
            row = db.execute("SELECT * FROM writings WHERE id = ? AND state = 'done'", (writing_id,)).fetchone()
            if not row:
                raise HTTPException(404, "That piece of writing was not found.")
            feedback = json.loads(row["feedback"])
            missed = [w for w in (study.get_word(db, i) for i in feedback["missed"]) if w]
            return page(request, "writing.html", w=row, feedback=feedback, missed=missed)

    @app.post("/write/{writing_id}/confirm")
    def confirm_uses(writing_id: int, words: Annotated[list[int], Form()] = []):
        with store.tx() as db:
            row = db.execute("SELECT * FROM writings WHERE id = ? AND state = 'done'", (writing_id,)).fetchone()
            feedback = json.loads(row["feedback"]) if row else {}
            if feedback and not feedback.get("confirmed"):
                for found in feedback["found"]:
                    word = study.get_word(db, found["id"])
                    if word and found["id"] in words:
                        study.log_use(db, config.today(), word["id"], sentence_with(row["text"], word), writing_id, row["day"])
                feedback["confirmed"] = [f["id"] for f in feedback["found"] if f["id"] in words]
                db.execute("UPDATE writings SET feedback = ? WHERE id = ?", (json.dumps(feedback), writing_id))
        return go(f"/write/{writing_id}")

    def sentence_with(text: str, word: dict) -> str:
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
            if find_use(sentence, word["term"], word["forms"]):
                return sentence.strip()
        return text[:300]

    # ------------------------------------------------------------ AI by hand: a prompt out, a checked reply in

    Pasted = Annotated[str, Form(max_length=exchange.MAX_REPLY)]

    @app.get("/ai")
    def ai_page(request: Request):
        with store.tx() as db:
            tasks = exchange.collect(db)
        return show_ai(request, tasks)

    def show_ai(request: Request, tasks: dict, status: int = 200, reply: str = "", outcome=None, back: str = ""):
        batch = exchange.next_batch(tasks)
        with store.tx() as db:
            spelling = spelling_questions(db)
            chosen = db.execute("SELECT COUNT(*) FROM words WHERE purpose_ai = '' AND status <> 'saved'").fetchone()[0]
        return page(request, "ai.html", status, spelling=spelling, chosen=chosen, unjudged=tasks["sentence"], waiting={k: len(v) for k, v in tasks.items()}, batch=len(batch), total=sum(map(len, tasks.values())),
                    prompt=exchange.prompt(batch) if batch else "", reply=reply, outcome=outcome, back=back)

    @app.get("/ai/PROMPT.md")
    def prompt_file():
        with store.tx() as db:
            batch = exchange.next_batch(exchange.collect(db))
        if not batch:
            raise HTTPException(404, "Nothing is waiting for AI right now.")
        return Response(exchange.prompt(batch), media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": "attachment; filename=PROMPT.md"})

    @app.post("/ai/check")
    def check_reply(request: Request, reply: Pasted = "", sentence: Annotated[int, Form()] = 0, back: Text = ""):
        """Show what would be saved. Writes nothing. sentence: asked from that sentence's own page. back: "study" returns there."""
        with store.tx() as db:
            tasks = exchange.collect(db)
        outcome = exchange.read(reply, one_sentence(tasks, sentence) if sentence else {"word": tasks["word"]} if back == "study" else tasks)
        if not outcome.good:
            return show_ai(request, tasks, 400, reply, outcome, back)
        return page(request, "ai_preview.html", outcome=outcome, reply=reply, sentence=sentence, back=back)

    @app.post("/ai/apply")
    def apply_reply(reply: Pasted = "", accept: Annotated[list[str], Form()] = [], sentence: Annotated[int, Form()] = 0, back: Text = ""):
        """Checked again from the start: the preview page is no proof of anything. All or nothing."""
        today, saved = config.today(), 0
        with store.tx() as db:
            for result in exchange.read(reply, exchange.collect(db)).good:
                task, found = result.task, result.reply.model_dump()
                if task.id not in accept:
                    continue
                if task.kind == "word":
                    fill_entry(db, task.row, found)
                elif task.kind == "label":
                    fill_gaps(db, task.row, {k: found[k] for k in ("part_of_speech", "themes")}, ai_message="")
                    settle_purpose(db, task.row, found)
                elif task.kind == "sentence":
                    db.execute("UPDATE sentences SET feedback = ? WHERE id = ?", (json.dumps(found), task.key))
                    study.judge_sentence(db, today, task.key, result.reply.passed, "ai")
                else:
                    feedback, uses = json.loads(task.row["feedback"]), {u["word_id"]: u for u in found["uses"]}
                    for word in feedback["found"]:
                        if use := uses.get(word["id"]):
                            word |= {"correct": use["correct"], "comment": use["comment"]}
                    feedback |= {"overall": found["overall"], "checked": True}
                    db.execute("UPDATE writings SET feedback = ? WHERE id = ?", (json.dumps(feedback), task.key))
                saved += 1
            left = sum(map(len, exchange.collect(db).values()))
        missed = len(set(accept)) - saved
        if sentence and saved:
            return go(f"/sentence/result/{sentence}")
        if back == "study" and saved:
            return go("/study")
        if not accept:
            return go("/ai", "Nothing was saved: no item was ticked.")
        return go("/ai", f"{saved} saved." + (f" {missed} not saved: changed meanwhile, or saved already." if missed else "") + (f" {left} still waiting." if left else ""))

    # ------------------------------------------------------------ settings and export

    @app.get("/settings")
    def settings_page(request: Request):
        with store.tx() as db:
            return page(request, "settings.html", s={k: get_setting(db, k) for k in DEFAULTS}, defaults=DEFAULTS, model=config.model, timezone=config.timezone)

    @app.post("/settings")
    def save_settings(recognise_gaps: Text, use_gaps: Text, internalised_gap: Text, new_recognise: Text, new_use: Text,
                      max_reviews: Text, max_sentences: Text, reminder_time: Text):
        def number(text, low, high, label):
            if not re.fullmatch(r"\d{1,5}", text.strip()) or not low <= int(text) <= high:
                raise HTTPException(400, f"{label} must be a whole number from {low} to {high}.")
            return int(text)

        def ladder(text, label):
            parts = [p for p in re.split(r"[,\s]+", text.strip()) if p]
            if not 3 <= len(parts) <= 30:
                raise HTTPException(400, f"{label} needs between 3 and 30 gaps.")
            return [number(p, 1, 3650, label) for p in parts]

        if ladder(use_gaps, "Use gaps")[-1] < study.LONG_GAP:
            raise HTTPException(400, f"The last Use gap must be at least {study.LONG_GAP} days, or no word could ever count as internalised.")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", reminder_time.strip()):
            raise HTTPException(400, "The reminder time must look like 19:00.")
        values = {
            "recognise_gaps": ladder(recognise_gaps, "Recognise gaps"), "use_gaps": ladder(use_gaps, "Use gaps"),
            "internalised_gap": number(internalised_gap, 1, 3650, "The internalised gap"),
            "new_recognise": number(new_recognise, 0, 500, "New Recognise words"), "new_use": number(new_use, 0, 100, "New Use words"),
            "max_reviews": number(max_reviews, 1, 5000, "The daily limit"),
            "max_sentences": number(max_sentences, 0, 100, "Sentences"), "reminder_time": reminder_time.strip(),
        }
        with store.tx() as db:
            for key, value in values.items():
                set_setting(db, key, value)
        return go("/settings", "Saved. New gaps apply from each word's next answer.")

    @app.post("/settings/test-reminder")
    def test_reminder():
        return go("/settings", send_telegram(config, "Your vocabulary reminders are working.") or "Test message sent.")

    @app.get("/export.csv")
    def export_csv():
        def safe(value):
            value = str(value if value is not None else "")
            return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value  # no formulas in spreadsheets

        out = io.StringIO()
        writer = csv.writer(out)
        columns = ["term", "definition", "part_of_speech", "pronunciation", "examples", "synonyms", "note", "source", "tags", "themes", "track", "created_day", "internalised_day"]
        writer.writerow([*columns, "stage"])
        with store.tx() as db:
            for row in db.execute("SELECT * FROM words ORDER BY id").fetchall():
                word = word_dict(row)
                cells = [" / ".join(word[c]) if c in JSON_FIELDS else word[c] for c in columns]
                writer.writerow([safe(MARK.sub(r"\1", str(c or ""))) for c in cells] + [study.stage(db, word)])
        return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=vocab.csv"})

    @app.get("/export.json")
    def export_json():
        with store.tx() as db:
            data = {t: [dict(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY id")] for t in ("words", "cards", "reviews", "sentences", "writings", "uses")}
            data["settings"] = {k: get_setting(db, k) for k in DEFAULTS}  # never the session secret
        return JSONResponse(data, headers={"Content-Disposition": "attachment; filename=vocab.json"})

    return app
