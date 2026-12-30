import json
import sqlite3

import pytest

from app import exchange, labels
from app.db import SCHEMA, Store
from tests.test_exchange import entry, first, paste, tasks
from tests.test_web import add, rows


@pytest.mark.parametrize("text, known", [("Adj.", "adjective"), ("transitive verb", "verb"), ("phrasal verb (separable)", "phrasal verb"), ("noun, countable", "noun"),
                                         ("phr. v.", "phrasal verb"), ("noun and verb", "noun"), ("", ""), ("banana", "")])
def test_word_types(text, known):
    assert labels.word_type(text) == known


def test_themes():
    assert labels.themes(["Politics", "technology", "nonsense", "politics"]) == ["technical", "politics"]
    assert len(labels.themes(labels.THEMES)) == 3


def test_old_database_is_upgraded(tmp_path):
    path = tmp_path / "vocab.db"
    db = sqlite3.connect(path)
    old = "\n".join(line for line in SCHEMA.splitlines() if not line.strip().startswith(("themes", "purpose_")))
    db.executescript(old)
    db.executemany("INSERT INTO words (term, part_of_speech, definition, created_day) VALUES (?, ?, 'd', '2026-01-01')", [("a", "Adj."), ("b", "my own type")])
    db.commit()
    db.close()
    for _ in range(2):  # the second start changes nothing
        with Store(path).tx() as db:
            assert [(r["part_of_speech"], r["themes"], r["definition"]) for r in db.execute("SELECT * FROM words")] == [("adjective", "[]", "d"), ("my own type", "[]", "d")]


def test_a_new_entry_brings_its_labels(client):
    add(client, "put off", definition="")
    task = first(client)
    assert "phrasal verb" in exchange.prompt([task])
    paste(client, entry(task, examples=["They put off the vote."], part_of_speech="Phrasal Verb", themes=["politics", "Bananas"]), path="/ai/apply", accept=[task.id])
    word = rows(client, "SELECT * FROM words")[0]
    assert word["part_of_speech"] == "phrasal verb" and json.loads(word["themes"]) == ["politics"]
    assert not any(tasks(client).values())
    assert "put off" in client.get("/words?kind=phrasal verb&theme=politics").text
    assert "Nothing matches" in client.get("/words?theme=law").text and "Nothing matches" in client.get("/words?kind=noun").text
    assert 'href="/words?theme=politics"' in client.get("/words/1").text


def test_words_from_before_are_only_classified(client):
    add(client, "zeal", definition="")
    task = first(client)
    paste(client, entry(task, examples=["Zeal wins."], themes=[]), path="/ai/apply", accept=[task.id])
    assert not tasks(client)["word"]
    task = first(client, "label")
    assert set(task.data) == {"term", "meaning"} and "1</b> word to classify" in client.get("/ai").text
    good = {"id": task.id, "term": "zeal", "part_of_speech": "verb", "themes": ["people and feelings"]}
    for bad in ({"part_of_speech": "banana"}, {"themes": ["banana"]}, {"themes": []}, {"themes": "general"}, {"term": "zest"}, {"part_of_speech": None}):
        assert not exchange.read(json.dumps(good | bad), tasks(client)).good, bad
    assert "people and feelings" in paste(client, good).text
    paste(client, good, path="/ai/apply", accept=[task.id])
    word = rows(client, "SELECT * FROM words")[0]
    assert word["part_of_speech"] == "noun"  # already there, so it is kept
    assert json.loads(word["themes"]) == ["people and feelings"] and not tasks(client)["label"]


def test_edit_labels(client):
    add(client, "zeal", definition="energy")
    client.post("/words/1/edit", data={"term": "zeal", "definition": "energy", "part_of_speech": "noun", "themes": ["politics", "academic"]})
    page = client.get("/words/1/edit").text
    assert "<option selected>noun" in page and page.count("checked") == 2
    assert "zeal" in client.get("/words?theme=academic").text
