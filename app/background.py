"""Background jobs: the daily reminder, the daily backup, and the loop that runs them."""
import logging
import threading

import httpx

from . import study
from .config import Config
from .db import Store, get_setting, set_setting

log = logging.getLogger("vocab.background")


def send_telegram(config: Config, text: str) -> str:
    """Send a message. Returns an error text, or an empty string on success."""
    if not (config.telegram_token and config.telegram_chat):
        return "Telegram is not set up."
    try:
        reply = httpx.post(f"https://api.telegram.org/bot{config.telegram_token}/sendMessage",
                           json={"chat_id": config.telegram_chat, "text": text}, timeout=20)
    except httpx.HTTPError as error:
        # The exception text can contain the URL, and so the token: name the type only.
        return f"Telegram could not be reached ({type(error).__name__})."
    if reply.status_code != 200:
        return f"Telegram refused the message ({reply.status_code}). Check the token and chat ID."
    return ""


def reminder_text(store: Store, config: Config) -> str:
    today = config.today()
    with store.tx() as db:
        due, writing = study.counts(db, today), study.writing_due(db, today)
    parts = []
    if recalls := due["review"] + due["again"]:
        parts.append(f"{recalls} to recall")
    if due["new"]:
        parts.append(f"{due['new']} new")
    if due["sentences"]:
        parts.append(f"{due['sentences']} to use in a sentence")
    if writing:
        parts.append("this week's free writing")
    return "Vocabulary today: " + ", ".join(parts) + "." if parts else ""


def run_due_jobs(store: Store, config: Config):
    now, today = config.now(), config.today()
    with store.tx() as db:
        backed_up = get_setting(db, "backup_day") == today.isoformat()
        remind = bool(config.telegram_token and config.telegram_chat) and get_setting(db, "reminder_day") != today.isoformat() \
            and now.strftime("%H:%M") >= get_setting(db, "reminder_time")
    if not backed_up:
        store.backup(today)
        with store.tx() as db:
            set_setting(db, "backup_day", today.isoformat())
    if remind:
        text = reminder_text(store, config)
        error = send_telegram(config, text) if text else ""
        if error:
            log.warning("reminder not sent, will retry: %s", error)
        else:
            with store.tx() as db:
                set_setting(db, "reminder_day", today.isoformat())


class Loop:
    """Run a job now, then every so often, or as soon as wake() is called."""

    def __init__(self, job, every: int = 60):
        self.job, self.every = job, every
        self.stopping, self.signal = False, threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stopping:
            self.signal.clear()
            try:
                self.job()
            except Exception:
                log.exception("background job failed")
            self.signal.wait(self.every)

    def start(self):
        self.thread.start()

    def wake(self):
        self.signal.set()

    def close(self):
        self.stopping = True
        self.signal.set()
        self.thread.join(timeout=3)
