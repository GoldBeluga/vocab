"""The README and .env.example must say what the code does."""
import re
from pathlib import Path

from app import config, exchange, study
from app.db import DEFAULTS

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text()
EXAMPLE = set(re.findall(r"^([A-Z_]+)=", (ROOT / ".env.example").read_text(), re.M))


def test_numbers():
    def gaps(name):
        return ", ".join(map(str, DEFAULTS[name]))

    limits, d = exchange.LIMITS, DEFAULTS
    for text in (
        f"| {gaps('recognise_gaps')}, then every {d['recognise_gaps'][-1]} |",
        f"| {gaps('use_gaps')}, then every {d['use_gaps'][-1]}, or every {d['internalised_gap']} once internalised |",
        f"| New per day | {d['new_recognise']} | {d['new_use']} |",
        f"at most {d['max_reviews']} reviews", f"at most {d['max_sentences']} a day", f"gaps of {study.LONG_GAP} days",
        f"up to {limits['word']} words, {limits['sentence']} sentences and {limits['writing']} pieces",
    ):
        assert text in README, text


def test_settings():
    section = README.split("## Settings in `.env`")[1].split("###")[0]
    assert set(re.findall(r"`([A-Z]+(?:_[A-Z]+)*)`", section)) == EXAMPLE
    read = set(re.findall(r'_env\("([A-Z_]+)"', Path(config.__file__).read_text()))
    assert read - {"DATA_DIR"} == EXAMPLE - {"PORT"}  # the image sets one, Compose reads the other


def test_files():
    named = set(re.findall(r"`(\w+\.py)`", README.split("## Develop")[1]))
    assert named == {p.name for p in (ROOT / "app").glob("*.py")} - {"__init__.py"}
