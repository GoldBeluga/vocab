import pytest

from app.text import find_use, gap_sentence, hide, is_close, mark, normalise


@pytest.mark.parametrize("text, term, extra, found", [
    ("They vacillated for weeks.", "vacillate", [], "vacillated"),
    ("She took umbrage at that.", "take umbrage", ["took umbrage"], "took umbrage"),
    ("He is taking umbrage.", "take umbrage", [], "taking umbrage"),
    ("A category error.", "cat", [], None),
    ("Fluently spoken", "fluent", [], "Fluently"),
    ("the café’s owner", "café", [], "café’s"),
    ("We were\n in   limbo", "in limbo", [], "in   limbo"),
    ("C++ is fine", "C++", [], "C++"),
    ("Tom stopped.", "stop", [], "stopped"),
    ("He vetoes it", "veto", [], "vetoes"), ("She panicked", "panic", [], "panicked"), ("belying it", "belie", [], "belying"),
    ("well equipped", "equip", [], "equipped"), ("I am biding my time", "bide one's time", [], "biding my time"),
    ("Put the big meeting off", "put off", [], "Put the big meeting off"), ("I put it there. We set off", "put off", [], None),
    ("offs and ups", "put off", [], None),
])
def test_find_use(text, term, extra, found):
    hit = find_use(text, term, extra)
    assert (hit.group() if hit else None) == found


def test_mark_and_gap():
    marked = mark("He was obdurate.", "obdurate")
    assert marked == "He was [[obdurate]]."
    assert mark(marked, "obdurate") == marked
    assert gap_sentence(marked) == ("He was _____.", "obdurate")
    assert gap_sentence("No word here.") is None
    assert mark("She [[took umbrage at]] it.", "take umbrage", ["took umbrage"], trust=False) == "She [[took umbrage]] at it."
    assert hide("[[Zeal]], or zealous zeal", "zeal") == "_____, or zealous _____"


@pytest.mark.parametrize("a, b, close", [
    ("obdurate", "obdurate", False), ("obdurat", "obdurate", True), ("obdruate", "obdurate", True), ("obdurete", "obdurate", True),
    ("obduurate", "obdurate", True), ("stubborn", "obdurate", False), ("", "a", True), ("bodurtae", "obdurate", False),
])
def test_is_close(a, b, close):
    assert is_close(a, b) is close


def test_normalise():
    assert normalise("  Don’t   Panic. ") == "don't panic"


def test_placeholders_are_interchangeable_in_answers():
    from app.text import answer_key
    assert answer_key("Take somebody for granted") == answer_key("take sb for granted") != answer_key("take sth for granted")
