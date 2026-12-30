from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import AIError, Entry, SentenceCheck, WordUse, WritingCheck
from app.config import Config
from app.db import Store
from app.main import create_app


class FakeConfig(Config):
    """A config whose clock the test controls."""
    day = date(2026, 1, 1)

    def now(self):
        return datetime(self.day.year, self.day.month, self.day.day, 20, tzinfo=timezone.utc)

    def forward(self, days=1):
        self.day += timedelta(days=days)


class FakeAI:
    enabled, model = True, "fake"

    def __init__(self):
        self.good, self.fail, self.wait, self.spelling, self.calls = True, False, False, "", 0
        self.prompt = "Describe a quarrel."

    def _check(self):
        if self.fail:
            raise AIError("The Claude API could not be reached.", wait=self.wait)

    def describe(self, term, source, definition):
        self.calls += 1
        self._check()
        return Entry(spelling_suggestion=self.spelling, definition=f"AI meaning of {term}", key_ideas=["idea"], part_of_speech="noun", themes=["general"], purpose="use", purpose_reason="Useful in essays.", pronunciation="/x/",
                     examples=[f"One {term} here.", f"Two [[{term}]] there."], synonyms=["similar"], forms=[term], collocations=[], hook="", situations=["S1", "S2"])

    def check_sentence(self, word, situation, sentence):
        self._check()
        return SentenceCheck(correct_meaning=self.good, shows_meaning=True, fits_situation=True, grammatical=True, natural=True, main_issue="" if self.good else "Wrong sense",
                             explanation="Because.", model_sentence="A model.")

    def writing_prompt(self, words):
        self._check()
        return self.prompt

    def check_writing(self, prompt, text, words):
        self._check()
        return WritingCheck(uses=[WordUse(id=w["id"], correct=True, comment="Fine.") for w in words], overall="Clear.")


@pytest.fixture
def config(tmp_path: Path):
    return FakeConfig(data_dir=tmp_path, timezone="UTC", password="", api_key="", telegram_token="", telegram_chat="", allowed_hosts="testserver")


@pytest.fixture
def store(config):
    return Store(config.db_path)


@pytest.fixture
def client(config):
    return TestClient(create_app(config, background=False))


@pytest.fixture
def ai():
    return FakeAI()


@pytest.fixture
def ai_client(config, ai):
    return TestClient(create_app(config, ai=ai, background=False))
