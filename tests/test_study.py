import json
from datetime import date, timedelta

import pytest

from app import study
from app.db import DEFAULTS, set_setting

START = date(2026, 1, 1)


@pytest.fixture
def db(store):
    with store.tx() as connection:
        yield connection


def add(db, term="obdurate", track="recognise", **fields):
    values = {"term": term, "track": track, "definition": "stubborn", "created_day": START.isoformat(), **fields}
    return db.execute(f"INSERT INTO words ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", list(values.values())).lastrowid


def card(db, word_id, direction="meaning"):
    return study.cards_of(db, word_id).get(direction)


def reply(db, day, word_id, correct=True, direction="meaning"):
    study.answer(db, day, "now", card(db, word_id, direction), correct)
    return card(db, word_id, direction)


def learn(db, word_id, day=START):
    study.introduce(db, day, study.get_word(db, word_id))
    reply(db, day, word_id)
    return reply(db, day, word_id)


def walk(db, word_id, day, times, direction="meaning"):
    """Answer correctly on each due day. Returns the gaps earned."""
    gaps = []
    for _ in range(times):
        c = reply(db, day, word_id, True, direction)
        due = date.fromisoformat(c["due"])
        gaps.append((due - day).days)
        day = due
    return gaps, day


def test_recognise_ladder_is_the_agreed_one(db):
    word = add(db)
    first = learn(db, word)
    assert first["due"] == "2026-01-02"
    gaps, _ = walk(db, word, date(2026, 1, 2), 13)
    assert [1] + gaps == [1, 3, 7, 12, 18, 30, 60, 60, 60, 120, 180, 365, 365, 365]


def test_use_ladder_stays_monthly_until_internalised(db):
    word = add(db, track="use")
    learn(db, word)
    gaps, _ = walk(db, word, date(2026, 1, 2), 9)
    assert [1] + gaps == [1, 2, 4, 7, 12, 18, 30, 30, 30, 30]


def test_first_day_needs_two_in_a_row(db):
    word = add(db)
    study.introduce(db, START, study.get_word(db, word))
    reply(db, START, word)
    reply(db, START, word, False)
    assert reply(db, START, word)["phase"] == "learn"
    assert reply(db, START, word)["phase"] == "review"


def test_miss_at_30_days_resumes_two_steps_back(db):
    word = add(db)
    learn(db, word)
    _, day = walk(db, word, date(2026, 1, 2), 5)  # now waiting on the 30-day gap
    missed = reply(db, day, word, False)
    assert (missed["phase"], missed["due"]) == ("relearn", day.isoformat())
    reply(db, day, word, False)  # missing again in the same session costs nothing more
    assert reply(db, day, word)["due"] == (day + timedelta(1)).isoformat()
    assert walk(db, word, day + timedelta(1), 3)[0] == [12, 18, 30]


def test_early_miss_never_drops_below_the_ladder(db):
    word = add(db)
    learn(db, word)
    day = date(2026, 1, 2)
    reply(db, day, word, False)
    reply(db, day, word)
    assert walk(db, word, day + timedelta(1), 2)[0] == [3, 7]


def test_miss_far_beyond_the_end_of_the_ladder(db):
    word = add(db, track="use")
    learn(db, word)
    _, day = walk(db, word, date(2026, 1, 2), 15)
    reply(db, day, word, False)
    reply(db, day, word)
    assert walk(db, word, day + timedelta(1), 3)[0] == [12, 18, 30]


def test_produce_opens_later_and_never_on_the_same_day(db):
    word = add(db, track="use")
    learn(db, word)
    assert card(db, word, "produce") is None
    day = date(2026, 1, 2)
    reply(db, day, word)
    assert card(db, word, "produce")["due"] == "2026-01-03"
    db.execute("UPDATE cards SET due = ? WHERE direction = 'produce'", (day.isoformat(),))
    assert study.next_item(db, day) is None and study.counts(db, day)["total"] == 0
    assert study.next_item(db, day + timedelta(1))[0] == "card"


def test_queue_spaces_out_the_two_first_recalls(db):
    set_setting(db, "new_recognise", 4)
    for term in "abcdef":
        add(db, term)
    shown = []
    while item := study.next_item(db, START):
        if item[0] == "new":
            study.introduce(db, START, item[1])
            shown.append("new " + item[1]["term"])
        else:
            study.answer(db, START, "now", item[1], True)
            shown.append(item[2]["term"])
        assert len(shown) < 50
    assert [s for s in shown if s.startswith("new")] == ["new a", "new b", "new c", "new d"]
    assert len(shown) == 12
    places = [i for i, s in enumerate(shown) if s.endswith("a")]
    assert all(later - earlier > study.RETRY_AFTER for earlier, later in zip(places, places[1:]))


def test_counts_match_what_is_shown(db):
    for i in range(30):
        add(db, f"r{i}")
    for i in range(3):
        add(db, f"u{i}", track="use")
    add(db, "nodef", definition="")
    set_setting(db, "max_reviews", 6)
    day = START
    for n in range(40):
        for _ in range(300):
            due, item = study.counts(db, day), study.next_item(db, day)
            assert bool(due["total"]) == bool(item), (day, due, item)
            if not item:
                break
            if item[0] == "new":
                study.introduce(db, day, item[1])
            elif item[0] == "card":
                study.answer(db, day, "now", item[1], hash((n, item[1]["id"], item[1]["seen"])) % 5 > 0)
            else:
                study.record_sentence(db, day, item[1], study.next_situation(db, item[1]), "x", True, "self", {})
        else:
            pytest.fail("session never ended")
        assert study.reviews_done(db, day) <= 6
        day += timedelta(1)


def test_daily_new_limits_by_track(db):
    for i in range(12):
        add(db, f"r{i}")
    for i in range(3):
        add(db, f"u{i}", track="use")
    assert study.counts(db, START)["new"] == 11
    for _ in range(11):
        study.introduce(db, START, next(study.word_dict(r) for r in db.execute(
            "SELECT * FROM words WHERE status = 'queued' AND track = ?", ("use" if study.new_allowance(db, START)["use"] else "recognise",))))
    assert study.counts(db, START)["new"] == 0
    assert study.counts(db, START + timedelta(1))["new"] == 2 + 1  # 2 Recognise words are left, and 1 of the 2 Use words


def test_undo_restores_everything(db):
    word = add(db, track="use")
    learn(db, word)
    day = date(2026, 1, 2)
    before = card(db, word)
    reply(db, day, word)
    assert card(db, word, "produce")
    last = study.counts(db, day)["last"]
    assert study.undo(db, day, last)
    assert not study.undo(db, day, last)  # a double click takes back one answer
    after = card(db, word)
    assert {k: v for k, v in after.items() if k != "last_tick"} == {k: v for k, v in before.items() if k != "last_tick"}
    assert card(db, word, "produce") is None
    assert not study.undo(db, day, study.counts(db, day)["last"])  # yesterday's answers are final


def test_moving_to_use_pulls_the_date_in_and_opens_the_hard_parts(db):
    word = add(db)
    learn(db, word)
    _, day = walk(db, word, date(2026, 1, 2), 8)  # waiting 60 days
    today = day - timedelta(59)
    study.set_track(db, today, study.get_word(db, word), "use")
    assert card(db, word)["due"] == (today + timedelta(30)).isoformat()
    assert card(db, word, "produce")["due"] == (today + timedelta(1)).isoformat()
    assert study.get_word(db, word)["sentence_due"] == (today + timedelta(2)).isoformat()


def test_pausing_keeps_progress(db):
    word = add(db)
    learn(db, word)
    study.set_status(db, START, study.get_word(db, word), "saved")
    assert study.next_item(db, date(2026, 6, 1)) is None
    study.set_status(db, START, study.get_word(db, word), "queued")
    assert study.next_item(db, date(2026, 6, 1))[0] == "card"


def test_producing_is_strict(db):
    word = add(db, track="use", term="take umbrage", synonyms=json.dumps(["take offence"]),
               examples=json.dumps(["She [[took umbrage]] at it."]))
    learn(db, word)
    reply(db, date(2026, 1, 2), word)
    c, w = card(db, word, "produce"), study.get_word(db, word)
    grade = lambda typed: study.grade_produced(c, w, typed)
    assert [grade(t) for t in ("took umbrage", "Take  umbrage ", "took umbrag", "take umbrge", "take offence", "", "sulk")] == \
        ["right", "right", "wrong", "close", "synonym", "wrong", "wrong"]


def internalise(db, word, today=date(2027, 1, 1)):
    db.execute("UPDATE cards SET long_streak = 3 WHERE word_id = ?", (word,))
    for i in range(3):
        w = study.get_word(db, word)
        study.record_sentence(db, today + timedelta(i), w, study.next_situation(db, w), "x", True, "ai", {})
    study.log_use(db, today, word, "x")
    study.log_use(db, today, word, "x again the same day")
    assert not study.get_word(db, word)["internalised_day"]
    study.log_use(db, today + timedelta(5), word, "y")


def test_internalised_needs_everything_and_a_miss_takes_it_back(db):
    word = add(db, track="use")
    learn(db, word)
    reply(db, date(2026, 1, 2), word)
    internalise(db, word)
    assert study.stage(db, study.get_word(db, word)) == "Internalised"
    day = date(2027, 2, 1)
    db.execute("UPDATE cards SET next_step = 9")
    c = reply(db, day, word)
    assert c["due"] == (day + timedelta(DEFAULTS["internalised_gap"])).isoformat()
    reply(db, date(2027, 4, 2), word, False)
    assert study.stage(db, study.get_word(db, word)) != "Internalised"
    assert study.undo(db, date(2027, 4, 2), study.counts(db, date(2027, 4, 2))["last"])
    assert study.stage(db, study.get_word(db, word)) == "Internalised"


def test_same_situation_or_day_does_not_count_twice(db):
    word = add(db, track="use")
    learn(db, word)
    w = study.get_word(db, word)
    for day in (START, START, START + timedelta(1)):
        study.record_sentence(db, day, w, "same", "x", True, "ai", {})
    assert study.checklist(db, w)[2]["have"] == 1


def test_overruling_a_sentence_is_not_counted_twice(db):
    word = add(db, track="use")
    learn(db, word)
    w = study.get_word(db, word)
    sentence = study.record_sentence(db, START, w, "a", "x", False, "ai", {})
    assert study.get_word(db, word)["sentence_due"] == "2026-01-03"
    study.judge_sentence(db, START, sentence, True, "overruled")
    assert study.get_word(db, word)["sentence_due"] == "2026-01-06"
    study.judge_sentence(db, START, sentence, False, "overruled")
    assert study.checklist(db, w)[2]["have"] == 0


def test_earliest_internalised_day(db):
    """The figure given in the README."""
    word, day = add(db, track="use"), START
    while not study.get_word(db, word)["internalised_day"]:
        while item := study.next_item(db, day):
            if item[0] == "new":
                study.introduce(db, day, item[1])
            elif item[0] == "card":
                study.answer(db, day, "now", item[1], True)
            else:
                study.record_sentence(db, day, item[1], study.next_situation(db, item[1]), "x", True, "ai", {})
        if (day - START).days in (30, 60):
            study.log_use(db, day, word, "x")
        day += timedelta(1)
        assert (day - START).days < 400
    assert (day - START).days - 1 == 135


def test_moving_to_recognise_keeps_its_place(db):
    word = add(db, track="use")
    learn(db, word)
    _, day = walk(db, word, date(2026, 1, 2), 11)
    study.set_track(db, day, study.get_word(db, word), "recognise")
    assert walk(db, word, day, 2)[0] == [60, 60]


def test_moving_while_paused_still_opens_use_practice(db):
    word = add(db)
    learn(db, word)
    _, day = walk(db, word, date(2026, 1, 2), 9)
    today = day - timedelta(100)
    study.set_status(db, today, study.get_word(db, word), "saved")
    study.set_track(db, today, study.get_word(db, word), "use")
    study.set_status(db, today, study.get_word(db, word), "queued")
    assert card(db, word)["due"] == (today + timedelta(30)).isoformat()
    assert card(db, word, "produce") and study.get_word(db, word)["sentence_due"]


def test_second_sentence_on_a_day_is_only_practice(db):
    word = add(db, track="use")
    learn(db, word)
    w = study.get_word(db, word)
    study.record_sentence(db, START, w, "a", "x", False, "ai", {})
    study.record_sentence(db, START, w, "b", "y", True, "ai", {})
    assert study.checklist(db, w)[2]["have"] == 0
    assert study.get_word(db, word)["sentence_due"] == "2026-01-03"


def test_undo_keeps_a_sentence_written_since(db):
    word = add(db, track="use")
    learn(db, word)
    _, day = walk(db, word, date(2026, 1, 2), 1)
    reply(db, day, word)
    study.record_sentence(db, day, study.get_word(db, word), "a", "x", True, "ai", {})
    due = study.get_word(db, word)["sentence_due"]
    study.undo(db, day, study.counts(db, day)["last"])
    assert study.get_word(db, word)["sentence_due"] == due


def test_a_question_never_shows_its_answer(db):
    word = add(db, track="use", definition="If you are obdurate, you are stubborn.",
               examples=json.dumps(["An [[obdurate]] man met an obdurate judge."]))
    learn(db, word)
    reply(db, date(2026, 1, 2), word)
    asked = study.question(card(db, word, "produce"), study.get_word(db, word))
    assert "obdurate" not in asked["cue"] + asked["definition"]
