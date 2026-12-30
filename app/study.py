"""The learning rules. Pure database logic: no web, no AI, and "today" is always passed in.

A card asks for one direction of one word: "meaning" (word -> meaning) or
"produce" (meaning -> word, only for words on the Use track).

    learn    first day: recall correctly twice in a row
    review   waiting for its due day; next_step is the gap it earns next
    relearn  missed: asked again until right, then back the next day
"""
import json
from datetime import date, timedelta

from .db import get_setting, word_dict
from .text import answer_key, find_use, gap_sentence, hide, is_close, normalise

LEARN_HITS = 2            # correct recalls on day one
STEPS_BACK = 2            # how far a miss sends a card down the ladder
RETRY_AFTER = 3           # other items shown before a word is asked again
UNLOCK_SENTENCE = 2       # later-day recalls before the first sentence
SENTENCE_GAPS = [5, 14, 180]  # days to the next sentence after the 1st, 2nd, 3rd... pass
LONG_GAP = 30             # days; what counts as a long-term recall
NEED_LONG = 3             # long-term recalls in a row, in each direction
NEED_SENTENCES = 3        # unaided passes, different situations and days
NEED_USES = 2             # unprompted uses on different days
TYPE_EVERY = 5            # recognise track: type the meaning every nth time

READY = "status = 'queued' AND definition <> '' AND ai_state <> 'spelling'"
# Chosen for study, but without a meaning yet. A word being looked up or respelt is left alone.
UNDEFINED = "status = 'queued' AND definition = '' AND ai_state NOT IN ('spelling', 'pending')"
# A second try on the same day comes after seeing the answer, so only the first one counts.
FIRST_TRIES = "SELECT MIN(id) FROM sentences GROUP BY word_id, day"

GENERIC_SITUATIONS = [
    "Something that really happened to you in the last few weeks.",
    "A person you know well, and one thing they do.",
    "A decision you had to make at work or in your studies.",
    "Something in the news, a book or a film that you have an opinion about.",
    "A message to a friend explaining why you changed your mind.",
    "A place you know, described to someone who has never been there.",
]
# Free writing is always a discursive essay: an open question with a case on each side.
ESSAY_QUESTIONS = [
    "Should voting be compulsory?",
    "Is remote work good for society as a whole?",
    "Should university education be free for everyone?",
    "Do social media companies have a duty to remove false information?",
    "Is economic growth compatible with protecting the environment?",
    "Should schools ban smartphones altogether?",
    "Is it ever right to break the law for a moral cause?",
    "Should cities restrict private cars in their centres?",
    "Does tourism do more good than harm to the places it reaches?",
    "Should governments tax unhealthy food?",
    "Is privacy worth giving up for greater safety?",
    "Do museums have an obligation to return objects taken from other countries?",
    "Should artificial intelligence be used to mark students' work?",
    "Is competition better than cooperation at bringing out the best in people?",
    "Should the retirement age rise as people live longer?",
    "Does wealth bring a duty to give?",
    "Is it better to preserve old buildings or to replace them with better ones?",
    "Should public funds support the arts?",
    "Has technology made us worse at talking to each other?",
    "Should wild animals ever be kept in captivity?",
    "Is a shorter working week realistic?",
    "Should news be free to read?",
    "Is tradition a good reason to keep doing something?",
    "Can boycotts by consumers really change how companies behave?",
]


def iso(day: date) -> str:
    return day.isoformat()


def plus(day: date, days: int) -> str:
    return iso(day + timedelta(days=days))


def get_word(db, word_id: int):
    row = db.execute("SELECT * FROM words WHERE id = ?", (word_id,)).fetchone()
    return word_dict(row) if row else None


def cards_of(db, word_id: int) -> dict:
    return {r["direction"]: dict(r) for r in db.execute("SELECT * FROM cards WHERE word_id = ?", (word_id,))}


def _tick(db) -> int:
    value = (get_setting(db, "tick") or 0) + 1
    db.execute("INSERT INTO settings VALUES ('tick', ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (json.dumps(value),))
    return value


def _save(db, card: dict):
    names = ["phase", "due", "next_step", "hits", "successes", "misses", "long_streak", "last_day", "last_tick", "seen"]
    db.execute(f"UPDATE cards SET {', '.join(n + ' = ?' for n in names)} WHERE id = ?", [card[n] for n in names] + [card["id"]])


# ---------------------------------------------------------------- the queue

# Cards that can be asked. Both directions of a word are never first asked on the same day.
ACTIVE = """
    FROM cards c JOIN words w ON w.id = c.word_id
    WHERE w.status = 'active' AND c.due <= :today AND (c.direction = 'meaning' OR w.track = 'use')
      AND (c.phase <> 'review' OR NOT EXISTS (
            SELECT 1 FROM reviews r WHERE r.word_id = c.word_id AND r.card_id <> c.id AND r.day = :today))
"""


SENTENCES = """
    FROM words w WHERE status = 'active' AND track = 'use' AND sentence_due <= :today
      AND NOT EXISTS (SELECT 1 FROM sentences s WHERE s.word_id = w.id AND (s.day = :today OR s.passed IS NULL))
"""


def reviews_done(db, today: date) -> int:
    return db.execute("SELECT COUNT(*) FROM reviews WHERE day = ? AND phase = 'review'", (iso(today),)).fetchone()[0]


def answered_today(db, today: date) -> int:
    return db.execute("SELECT (SELECT COUNT(*) FROM reviews WHERE day = :d) + (SELECT COUNT(*) FROM sentences WHERE day = :d)",
                      {"d": iso(today)}).fetchone()[0]


def sentence_room(db, today: date) -> int:
    done = db.execute("SELECT COUNT(*) FROM sentences WHERE day = ?", (iso(today),)).fetchone()[0]
    return max(0, get_setting(db, "max_sentences") - done)


def new_allowance(db, today: date) -> dict:
    """How many new words of each track may still be introduced today."""
    out = {}
    for track in ("use", "recognise"):
        used = db.execute("SELECT COUNT(*) FROM words WHERE introduced_day = ? AND track = ?", (iso(today), track)).fetchone()[0]
        out[track] = max(0, get_setting(db, f"new_{track}") - used)
    return out


def counts(db, today: date) -> dict:
    args = {"today": iso(today)}
    phases = dict(db.execute(f"SELECT c.phase, COUNT(*) {ACTIVE} GROUP BY c.phase", args).fetchall())
    # When both directions of a word are due, only one is asked today.
    review = db.execute(f"SELECT COUNT(DISTINCT c.word_id) {ACTIVE} AND c.phase = 'review'", args).fetchone()[0]
    room = max(0, get_setting(db, "max_reviews") - reviews_done(db, today))
    allowance = new_allowance(db, today)
    new = later = define = 0
    for track, left in allowance.items():
        ready, undefined = (db.execute(f"SELECT COUNT(*) FROM words WHERE {which} AND track = ?", (track,)).fetchone()[0] for which in (READY, UNDEFINED))
        new += min(ready, left)
        later += max(0, ready - left)
        define += min(undefined, max(0, left - ready))
    again = phases.get("learn", 0) + phases.get("relearn", 0)
    waiting = db.execute(f"SELECT COUNT(*) {SENTENCES}", args).fetchone()[0]
    sentences = min(waiting, sentence_room(db, today))
    full = review >= room  # today's limit leaves no space for new words
    return {"review": min(review, room), "held_back": max(0, review - room), "again": again,
            "new": 0 if full else new, "later": later, "define": 0 if full else define, "sentences": sentences, "done": answered_today(db, today),
            "last": db.execute("SELECT COALESCE(MAX(id), 0) FROM reviews WHERE day = ?", (iso(today),)).fetchone()[0],
            "total": min(review, room) + again + (0 if full else new) + sentences}


def next_item(db, today: date, skip: int = 0):
    """What to show now: ('card', card, word), ('new', word), ('sentence', word), ('define', word) or None.

    skip: leave out words without a meaning up to this id, because the learner passed over them.
    """
    args = {"today": iso(today)}
    tick = get_setting(db, "tick") or 0
    pending = db.execute(f"SELECT c.* {ACTIVE} AND c.phase <> 'review' ORDER BY c.last_tick, c.id", args).fetchall()
    if pending and tick - pending[0]["last_tick"] >= RETRY_AFTER:
        return _card_item(db, pending[0])
    if reviews_done(db, today) < get_setting(db, "max_reviews"):
        row = db.execute(f"SELECT c.* {ACTIVE} AND c.phase = 'review' ORDER BY w.track = 'use' DESC, c.next_step, c.due, c.id", args).fetchone()
        if row:
            return _card_item(db, row)
        for track, left in new_allowance(db, today).items():
            row = left and db.execute(
                f"SELECT * FROM words WHERE {READY} AND track = ? ORDER BY starred DESC, id", (track,)).fetchone()
            if row:
                return "new", word_dict(row)
    if pending:
        return _card_item(db, pending[0])
    row = sentence_room(db, today) and db.execute(f"SELECT * {SENTENCES} ORDER BY sentence_due, id", args).fetchone()
    if row:
        return "sentence", word_dict(row)
    if reviews_done(db, today) < get_setting(db, "max_reviews"):
        for track, left in new_allowance(db, today).items():
            row = left and db.execute(f"SELECT * FROM words WHERE {UNDEFINED} AND track = ? AND id > ? ORDER BY id", (track, skip)).fetchone()
            if row:
                return "define", word_dict(row)
    return None


def _card_item(db, row):
    return "card", dict(row), get_word(db, row["word_id"])


# ---------------------------------------------------------------- asking and answering

def question(card: dict, word: dict) -> dict:
    """Which example to show, rotating so that the cue keeps changing."""
    turn = card["seen"]
    gapped = [g for g in map(gap_sentence, word["examples"]) if g]
    if card["direction"] == "produce":
        cue, form = gapped[turn % len(gapped)] if gapped else ("", word["term"])
        return {"cue": hide(cue, word["term"], word["forms"]), "form": form, "definition": hide(word["definition"], word["term"], word["forms"])}
    examples = word["examples"]
    return {"example": examples[turn % len(examples)] if examples else "",
            "type_it": word["track"] == "use" or turn % TYPE_EVERY == TYPE_EVERY - 1}


def grade_produced(card: dict, word: dict, typed: str) -> str:
    """'right', 'wrong', 'close' (counts as a miss) or 'synonym' (ask again, no penalty)."""
    answer = answer_key(typed)
    if answer in {answer_key(word["term"]), answer_key(question(card, word)["form"])}:
        return "right"
    if answer and answer in {answer_key(s) for s in word["synonyms"]}:
        return "synonym"
    return "close" if is_close(typed, word["term"]) else "wrong"


def introduce(db, today: date, word: dict):
    if word["status"] == "active" or not word["definition"]:
        return
    db.execute("UPDATE words SET status = 'active', introduced_day = COALESCE(introduced_day, ?) WHERE id = ?", (iso(today), word["id"]))
    db.execute("INSERT OR IGNORE INTO cards (word_id, direction, phase, due, last_tick) VALUES (?, 'meaning', 'learn', ?, ?)",
               (word["id"], iso(today), _tick(db)))


def _open_produce(db, today: date, word_id: int):
    db.execute("INSERT OR IGNORE INTO cards (word_id, direction, phase, due, next_step) VALUES (?, 'produce', 'review', ?, 1)",
               (word_id, plus(today, 1)))


def answer(db, today: date, now: str, card: dict, correct: bool, typed: str = "", response_ms=None):
    """Record one answer and move the card along the ladder."""
    word = get_word(db, card["word_id"])
    before = dict(card)
    before["word"] = {k: word[k] for k in ("internalised_day", "sentence_due")}
    phase, gaps = card["phase"], get_setting(db, f"{word['track']}_gaps")
    elapsed = (today - date.fromisoformat(card["last_day"])).days if card["last_day"] else None

    if phase == "learn":
        card["hits"] = card["hits"] + 1 if correct else 0
        if card["hits"] >= LEARN_HITS:
            card.update(phase="review", due=plus(today, gaps[0]), next_step=1)
    elif phase == "relearn":
        if correct:
            card.update(phase="review", due=plus(today, gaps[0]))
    elif correct:
        gap = gaps[min(card["next_step"], len(gaps) - 1)]
        if word["internalised_day"] and word["track"] == "use":
            gap = max(gap, get_setting(db, "internalised_gap"))
        card["due"] = plus(today, gap)
        card["next_step"] = min(card["next_step"] + 1, len(gaps))
        card["successes"] += 1
        if elapsed is not None and elapsed >= LONG_GAP:
            card["long_streak"] += 1
    else:
        # next_step is one past the gap just failed.
        failed = min(card["next_step"], len(gaps)) - 1
        card.update(phase="relearn", due=iso(today), next_step=max(1, failed - STEPS_BACK),
                    misses=card["misses"] + 1, long_streak=0)
        db.execute("UPDATE words SET internalised_day = NULL WHERE id = ?", (word["id"],))

    card.update(last_day=iso(today), last_tick=_tick(db), seen=card["seen"] + 1)
    _save(db, card)
    db.execute(
        "INSERT INTO reviews (card_id, word_id, day, at, direction, phase, correct, typed, response_ms, elapsed_days, before)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (card["id"], word["id"], iso(today), now, card["direction"], phase, int(correct), typed, response_ms, elapsed, json.dumps(before)))
    if word["track"] == "use":
        _unlock(db, today, word["id"])
        refresh_internalised(db, today, word["id"])


def _unlock(db, today: date, word_id: int):
    """Open the harder exercises once the meaning has survived a night, then two."""
    meaning = cards_of(db, word_id).get("meaning")
    if meaning and meaning["successes"] >= 1:
        _open_produce(db, today, word_id)
    if meaning and meaning["successes"] >= UNLOCK_SENTENCE:
        db.execute("UPDATE words SET sentence_due = ? WHERE id = ? AND sentence_due IS NULL", (plus(today, 2), word_id))


def undo(db, today: date, review_id: int) -> bool:
    """Take back the latest answer, if it was given today. Naming it makes a double click harmless."""
    row = db.execute("SELECT * FROM reviews ORDER BY id DESC LIMIT 1").fetchone()
    if not row or row["day"] != iso(today) or row["id"] != review_id:
        return False
    before = json.loads(row["before"])
    db.execute("UPDATE words SET internalised_day = ? WHERE id = ?", (before["word"]["internalised_day"], row["word_id"]))
    if before["word"]["sentence_due"] is None:  # this answer opened the sentences, unless one was written since
        db.execute("UPDATE words SET sentence_due = NULL WHERE id = ? AND NOT EXISTS (SELECT 1 FROM sentences WHERE word_id = words.id)",
                   (row["word_id"],))
    db.execute("DELETE FROM reviews WHERE id = ?", (row["id"],))
    if row["direction"] == "meaning" and before["successes"] == 0:
        db.execute("DELETE FROM cards WHERE word_id = ? AND direction = 'produce' AND seen = 0", (row["word_id"],))
    _tick(db)  # makes a form from before the undo stale
    before["last_tick"] = -RETRY_AFTER  # ask it again straight away
    _save(db, before)
    refresh_internalised(db, today, row["word_id"])
    return True


# ---------------------------------------------------------------- tracks

def set_track(db, today: date, word: dict, track: str):
    if track == word["track"]:
        return
    db.execute("UPDATE words SET track = ?, internalised_day = NULL WHERE id = ?", (track, word["id"]))
    meaning = cards_of(db, word["id"]).get("meaning")
    if not meaning or meaning["phase"] == "learn":
        return
    old, new = get_setting(db, f"{word['track']}_gaps"), get_setting(db, f"{track}_gaps")
    if track == "recognise":
        # Carry on from the place on the longer ladder that matches the gap already earned.
        earned = old[min(meaning["next_step"], len(old)) - 1]
        meaning["next_step"] = max([1] + [i + 1 for i, gap in enumerate(new) if gap <= earned])
        _save(db, meaning)
        return
    meaning["next_step"] = min(meaning["next_step"], len(new))
    if meaning["phase"] == "review":
        meaning["due"] = min(meaning["due"], plus(today, new[meaning["next_step"] - 1]))
    _save(db, meaning)
    _unlock(db, today, word["id"])
    refresh_internalised(db, today, word["id"])


def set_status(db, today: date, word: dict, status: str):
    """'saved' pauses reviews and keeps all progress; 'queued' resumes them."""
    if status == "queued" and word["introduced_day"]:
        status = "active"
    db.execute("UPDATE words SET status = ? WHERE id = ?", (status, word["id"]))


# ---------------------------------------------------------------- sentences and real use

def next_situation(db, word: dict) -> str:
    """A situation not yet passed, so that passes really are in different contexts."""
    options = word["situations"] + GENERIC_SITUATIONS
    rows = db.execute("SELECT situation, passed FROM sentences WHERE word_id = ?", (word["id"],)).fetchall()
    passed = {r["situation"] for r in rows if r["passed"]}
    fresh = [s for s in options if s not in passed] or options
    return fresh[len(rows) % len(fresh)]


def record_sentence(db, today: date, word: dict, situation: str, text: str, passed, judge: str, feedback: dict) -> int:
    """passed is None while the learner still has to judge it."""
    cursor = db.execute(
        "INSERT INTO sentences (word_id, day, situation, text, judge, feedback) VALUES (?, ?, ?, ?, ?, ?)",
        (word["id"], iso(today), situation, text, judge, json.dumps(feedback)))
    if passed is not None:
        judge_sentence(db, today, cursor.lastrowid, passed, judge)
    return cursor.lastrowid


def judge_sentence(db, today: date, sentence_id: int, passed: bool, judge: str):
    db.execute("UPDATE sentences SET passed = ?, judge = ? WHERE id = ?", (int(passed), judge, sentence_id))
    word_id = db.execute("SELECT word_id FROM sentences WHERE id = ?", (sentence_id,)).fetchone()[0]
    if not db.execute(f"SELECT ? IN ({FIRST_TRIES})", (sentence_id,)).fetchone()[0]:
        return  # extra practice
    # Derived from history, so that changing a verdict never counts twice.
    done = db.execute("SELECT COUNT(DISTINCT day) FROM sentences WHERE word_id = ? AND passed = 1 AND id IN (" + FIRST_TRIES + ")", (word_id,)).fetchone()[0]
    gap = SENTENCE_GAPS[min(done, len(SENTENCE_GAPS)) - 1] if passed else 2
    db.execute("UPDATE words SET sentence_due = ? WHERE id = ?", (plus(today, gap), word_id))
    refresh_internalised(db, today, word_id)


def repeats(db, word_id: int, text: str) -> bool:
    """Whether the learner is reusing one of their own sentences for this word."""
    return normalise(text) in {normalise(r["text"]) for r in db.execute("SELECT text FROM sentences WHERE word_id = ?", (word_id,))}


def extra_words(db, today: date) -> list[dict]:
    """Practised Use words with no sentence yet today and none waiting to be judged."""
    written = {r["word_id"] for r in db.execute("SELECT word_id FROM sentences WHERE day = ? OR passed IS NULL", (iso(today),))}
    return [w for w in writing_targets(db, today, 30) if w["id"] not in written]


def use_words(db) -> list[dict]:
    """Words whose appearance in free writing is worth noticing."""
    return [word_dict(r) for r in db.execute("SELECT * FROM words WHERE status = 'active' AND track = 'use' ORDER BY id")]


def found_in(text: str, words: list[dict]) -> list[dict]:
    return [w for w in words if find_use(text, w["term"], w["forms"])]


def log_use(db, today: date, word_id: int, text: str, writing_id=None, day=None):
    """day is when the word was used, if that was not today."""
    db.execute("INSERT INTO uses (word_id, writing_id, day, text) VALUES (?, ?, ?, ?)", (word_id, writing_id, day or iso(today), text))
    refresh_internalised(db, today, word_id)


def writing_targets(db, today: date, limit: int = 4) -> list[dict]:
    """Practised Use words with the fewest real uses so far."""
    rows = db.execute("""
        SELECT w.* FROM words w JOIN cards c ON c.word_id = w.id AND c.direction = 'produce'
        WHERE w.status = 'active' AND w.track = 'use' AND c.successes >= 1
        ORDER BY (SELECT COUNT(*) FROM uses u WHERE u.word_id = w.id), c.last_day, w.id LIMIT ?""", (limit,))
    return [word_dict(r) for r in rows]


def writing_due(db, today: date) -> bool:
    if not writing_targets(db, today, 1):
        return False
    last = db.execute("SELECT MAX(day) FROM writings WHERE state = 'done'").fetchone()[0]
    return last is None or last <= plus(today, -7)


# ---------------------------------------------------------------- progress

def checklist(db, word: dict) -> list[dict]:
    """The four tests a Use word must pass to count as internalised."""
    cards = cards_of(db, word["id"])
    passes = db.execute("SELECT COUNT(DISTINCT day), COUNT(DISTINCT situation) FROM sentences WHERE word_id = ? AND passed = 1 AND id IN (" + FIRST_TRIES + ")",
                        (word["id"],)).fetchone()
    uses = db.execute("SELECT COUNT(DISTINCT day) FROM uses WHERE word_id = ?", (word["id"],)).fetchone()[0]
    rows = [
        ("Recall the meaning after 30+ days, in a row", cards.get("meaning", {}).get("long_streak", 0), NEED_LONG),
        ("Recall the word after 30+ days, in a row", cards.get("produce", {}).get("long_streak", 0), NEED_LONG),
        ("Good sentences, in different situations and on different days", min(passes), NEED_SENTENCES),
        ("Unprompted uses, on different days", uses, NEED_USES),
    ]
    return [{"label": label, "have": min(have, need), "need": need, "done": have >= need} for label, have, need in rows]


def refresh_internalised(db, today: date, word_id: int):
    word = get_word(db, word_id)
    done = word["track"] == "use" and all(item["done"] for item in checklist(db, word))
    if done and not word["internalised_day"]:
        db.execute("UPDATE words SET internalised_day = ? WHERE id = ?", (iso(today), word_id))
    elif not done and word["internalised_day"]:
        db.execute("UPDATE words SET internalised_day = NULL WHERE id = ?", (word_id,))


STAGES = ["Saved", "Queued", "Learning", "Known", "Can use", "Internalised"]


def stage(db, word: dict) -> str:
    if word["status"] != "active":
        return word["status"].capitalize()
    if word["internalised_day"]:
        return "Internalised"
    if word["track"] == "use":
        tests = checklist(db, word)
        produce = cards_of(db, word["id"]).get("produce")
        if tests[2]["done"] and produce and produce["successes"] >= 4 and produce["phase"] == "review":
            return "Can use"
    meaning = cards_of(db, word["id"]).get("meaning")
    known = meaning and meaning["phase"] == "review" and meaning["long_streak"] >= 1
    return "Known" if known else "Learning"


def suggestions(db, limit: int = 3) -> list[dict]:
    """Recognise words that look ready to move to Use: starred ones first."""
    rows = db.execute("""
        SELECT w.* FROM words w JOIN cards c ON c.word_id = w.id AND c.direction = 'meaning'
        WHERE w.status = 'active' AND w.track = 'recognise' AND c.phase = 'review' AND c.successes >= 3
          AND (w.starred = 1 OR (c.misses = 0 AND c.successes >= 5))
        ORDER BY w.starred DESC, c.successes DESC, w.id LIMIT ?""", (limit,))
    return [word_dict(r) for r in rows]


def progress(db, today: date) -> dict:
    stages = dict.fromkeys(STAGES, 0)
    for row in db.execute("SELECT * FROM words"):
        stages[stage(db, word_dict(row))] += 1
    since = plus(today, -29)
    practised = {r["day"] for r in db.execute("""SELECT day FROM reviews WHERE day >= :d UNION SELECT day FROM sentences WHERE day >= :d
                                                 UNION SELECT day FROM writings WHERE day >= :d AND state = 'done'""", {"d": since})}
    calendar = [{"day": today - timedelta(n), "on": iso(today - timedelta(n)) in practised} for n in range(29, -1, -1)]
    right = db.execute("""SELECT direction, COUNT(*) AS n, SUM(correct) AS ok FROM reviews
                          WHERE phase = 'review' AND day >= ? GROUP BY direction""", (since,)).fetchall()
    ahead = []
    for offset in range(1, 15):
        day = plus(today, offset)
        n = db.execute("""SELECT COUNT(*) FROM cards c JOIN words w ON w.id = c.word_id WHERE w.status = 'active' AND c.phase = 'review'
                          AND (c.direction = 'meaning' OR w.track = 'use') AND c.due = ?""", (day,)).fetchone()[0]
        ahead.append({"day": date.fromisoformat(day), "n": n})
    return {"stages": stages, "days": len(practised), "calendar": calendar, "recall": {r["direction"]: (r["ok"], r["n"]) for r in right}, "ahead": ahead}
