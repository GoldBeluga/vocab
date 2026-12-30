import html
import json
import re

import pytest
from fastapi.testclient import TestClient

from app import background, study
from app.config import Config
from app.main import create_app


def rows(client, sql, *args):
    with client.app.state.store.tx() as db:
        return [dict(r) for r in db.execute(sql, args)]


def add(client, term="obdurate", **fields):
    return client.post("/add", data={"term": term, "definition": "stubborn", **fields})


def answer(client, page, **data):
    action = re.search(r'action="(/study/card/\d+)"', page.text)[1]
    hidden = {name: re.search(rf'name="{name}" value="(\w+)"', page.text)[1] for name in ("seen", "shown")}
    return client.post(action, data=hidden | data)


def learn(client, word_id=1):
    client.post(f"/study/new/{word_id}", data={"action": "learn"})
    answer(client, client.get("/study"), result="right", ideas=9)
    return answer(client, client.get("/study"), result="right", ideas=9)


def test_every_page_opens_empty_and_filled(client, config):
    pages = ["/", "/study", "/add", "/words", "/write", "/settings", "/study/extra", "/export.csv", "/export.json", "/health"]
    for path in pages:
        assert client.get(path).status_code == 200, path
    add(client, goal="use")
    learn(client)
    for path in [*pages, "/words/1", "/words/1/edit", "/words?q=obd&show=use"]:
        assert client.get(path).status_code == 200, path
    assert client.get("/words/99").status_code == 404


def test_whole_use_journey_without_ai(client, config):
    add(client, goal="use", source="He stayed obdurate.")
    learn(client)
    config.forward()
    answer(client, client.get("/study"), result="right")
    config.forward()
    page = client.get("/study")
    assert "Which word?" in page.text and "obdurate" not in page.text
    assert "check the spelling" in answer(client, page, typed="obdurat").text
    assert "Correct" in answer(client, client.get("/study"), typed="Obdurate").text
    for _ in range(4):  # the miss made both directions due together, so one waits a day
        config.forward()
        while 'id="answer"' in (page := client.get("/study")).text:
            answer(client, page, result="right", typed="obdurate")
    assert "Use the word that means" in page.text and "obdurate" not in page.text
    situation = re.search(r'name="situation" value="([^"]+)"', page.text)[1]
    result = client.post("/sentence/1", data={"situation": situation, "text": "My uncle is obdurate about maps."})
    assert "Tick only what you are sure of" in result.text
    url = result.url.path
    assert "Not yet" in client.post(url + "/judge", data={"checks": ["meaning"]}).text
    client.post(url + "/judge", data={"checks": ["meaning", "shows", "fits", "grammar", "natural"]})  # the first verdict stands
    assert rows(client, "SELECT passed FROM sentences") == [{"passed": 0}]


def test_double_click_counts_once(client):
    add(client)
    client.post("/study/new/1", data={"action": "learn"})
    page = client.get("/study")
    answer(client, page, result="right")
    answer(client, page, result="right")
    assert len(rows(client, "SELECT * FROM reviews")) == 1


def test_use_meaning_needs_every_key_idea(client, config):
    add(client, goal="use")
    client.post("/words/1/edit", data={"term": "obdurate", "definition": "stubborn", "key_ideas": "one\ntwo"})
    client.post("/study/new/1", data={"action": "learn"})
    answer(client, client.get("/study"), result="right", ideas=1)
    assert rows(client, "SELECT correct FROM reviews") == [{"correct": 0}]


def test_ai_fills_gaps_but_keeps_your_words(ai_client):
    add(ai_client, definition="my own words")
    add(ai_client, term="limbo", definition="")
    assert "Looking it up" in ai_client.get("/words/2").text
    ai_client.app.state.describe_pending()
    first, second = rows(ai_client, "SELECT * FROM words ORDER BY id")
    assert first["definition"] == "my own words" and json.loads(first["key_ideas"]) == ["idea"]
    assert second["definition"] == "AI meaning of limbo"
    assert json.loads(second["examples"]) == ["One [[limbo]] here.", "Two [[limbo]] there."]


def test_ai_failure_is_shown_and_can_be_retried(ai_client, ai):
    ai.fail = True
    add(ai_client, term="limbo", definition="")
    ai_client.app.state.describe_pending()
    assert "could not be reached" in ai_client.get("/words/1").text
    ai.fail = False
    ai_client.post("/words/describe-missing")
    ai_client.app.state.describe_pending()
    assert "AI meaning of limbo" in ai_client.get("/words/1").text


def test_ai_sentence_overrule_and_rewrite(ai_client, ai):
    add(ai_client, goal="use")
    learn(ai_client)
    ai.good = False
    page = ai_client.post("/sentence/1", data={"situation": "S1", "text": "An obdurate cake."})
    assert "Wrong sense" in page.text and "A model." not in page.text
    page = ai_client.post(page.url.path + "/rewrite", data={"text": "An obdurate man."})
    assert "Your rewrite" in page.text and "A model." in page.text
    assert rows(ai_client, "SELECT passed FROM sentences") == [{"passed": 0}]
    ai_client.post(page.url.path + "/judge", data={"overrule": "pass"})
    assert rows(ai_client, "SELECT passed, judge FROM sentences") == [{"passed": 1, "judge": "overruled"}]
    page = ai_client.post("/sentence/1", data={"situation": "S2", "text": "No such word."})
    assert "is not in your sentence" in page.text


def test_free_writing_counts_only_confirmed_unprompted_words(ai_client, ai):
    for term in ("obdurate", "limbo"):
        add(ai_client, term, goal="use")
    with ai_client.app.state.store.tx() as db:
        db.execute("UPDATE words SET status = 'active'")
        db.execute("INSERT INTO cards (word_id, direction, phase, due, successes) SELECT id, 'produce', 'review', '2030-01-01', 1 FROM words")
    assert "free writing is ready" in ai_client.get("/").text
    ai.prompt = "Describe someone obdurate."  # gives a word away, so it must not be used
    page = ai_client.post("/write/new")
    assert "obdurate" not in page.text
    page = ai_client.post("/write/1", data={"text": "He was obdurate. Then we left."})
    assert "Tick the ones used correctly" in page.text and "limbo" in page.text
    ai_client.post("/write/1/confirm", data={"words": ["1", "2"]})
    ai_client.post("/write/1/confirm", data={"words": ["1"]})
    assert rows(ai_client, "SELECT word_id, text FROM uses") == [{"word_id": 1, "text": "He was obdurate."}]
    assert "free writing is ready" not in ai_client.get("/").text


def test_duplicates_senses_and_lists(client):
    add(client)
    assert add(client, "Obdurate").status_code == 409
    assert add(client, another_sense="1").status_code == 200
    page = client.post("/add/many", data={"many": "limbo | uncertainty\nobdurate\nLIMBO\n\nzeal", "goal": "saved", "tags": "Books, books"})
    assert "2 added. 2 skipped" in page.text
    assert rows(client, "SELECT term, definition, status, tags FROM words WHERE id > 2") == [
        {"term": "limbo", "definition": "uncertainty", "status": "saved", "tags": "books"},
        {"term": "zeal", "definition": "", "status": "saved", "tags": "books"}]
    assert "1 word" in client.get("/words?tag=books&q=zea").text
    assert "Nothing matches" in client.get("/words?q=%25").text


def test_user_text_is_escaped(client):
    add(client, "<b>x</b>", source="see <script>alert(1)</script> [[<b>x</b>]]")
    page = client.get("/words/1")
    assert "<script>alert" not in page.text and "<b>x" not in page.text


def test_delete_needs_the_word_typed(client):
    add(client)
    client.post("/words/1/delete", data={"confirm": "no"})
    assert rows(client, "SELECT id FROM words")
    client.post("/words/1/delete", data={"confirm": "obdurate"})
    assert not rows(client, "SELECT id FROM words")


def test_settings_are_validated(client):
    good = {"recognise_gaps": "1, 2 3", "use_gaps": "1,2,30", "internalised_gap": "60", "new_recognise": "5", "new_use": "2",
            "max_reviews": "50", "max_sentences": "3", "reminder_time": "08:15"}
    assert "Saved" in client.post("/settings", data=good).text
    assert 'value="1, 2, 30"' in client.get("/settings").text
    for bad in ({"use_gaps": "1, x, 3"}, {"use_gaps": "1, 0, 30"}, {"use_gaps": "1, 2, 18"}, {"new_use": "-1"}, {"reminder_time": "25:00"}, {"new_use": "²"}):
        assert client.post("/settings", data=good | bad).status_code == 400, bad


def test_password_and_cross_site(config):
    config.password = "sésame"
    client = TestClient(create_app(config, background=False))
    assert client.get("/words").url.path == "/login"
    assert client.get("/health").status_code == 200
    assert client.post("/add", data={"term": "x"}).status_code == 401
    assert client.get("/words", headers={"Cookie": "vocab=\xe9".encode("latin-1")}).url.path == "/login"
    assert client.post("/login", data={"password": "no"}).status_code == 401
    assert client.post("/login", data={"password": "sésame"}).url.path == "/"
    assert client.get("/words").url.path == "/words"
    assert client.post("/add", data={"term": "x"}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/add", data={"term": "x"}, headers={"Origin": "http://testserver"}).status_code == 200


def test_reminder_once_a_day_and_backup(client, config, monkeypatch):
    sent = []
    monkeypatch.setattr(background, "send_telegram", lambda c, text: sent.append(text) or "")
    config.telegram_token = config.telegram_chat = "x"
    store = client.app.state.store
    background.run_due_jobs(store, config)
    assert not sent  # nothing is due
    add(client)
    config.forward()
    background.run_due_jobs(store, config)
    background.run_due_jobs(store, config)
    assert sent == ["Vocabulary today: 1 new."]
    for _ in range(20):
        config.forward()
        background.run_due_jobs(store, config)
    assert len(list((config.data_dir / "backups").iterdir())) == 14


def test_csv_has_no_formulas(client):
    add(client, "=1+1")
    assert "'=1+1" in client.get("/export.csv").text


def test_suggestions(client):
    add(client, starred="1")
    learn(client)
    with client.app.state.store.tx() as db:
        db.execute("UPDATE cards SET successes = 3")
        assert [w["term"] for w in study.suggestions(db)] == ["obdurate"]
    assert "Ready for writing?" in client.get("/").text


def test_edit_does_not_wipe_a_lookup_that_finished_meanwhile(ai_client):
    add(ai_client, term="limbo", definition="")
    base = html.unescape(re.search(r'name="base" value="([^"]*)"', ai_client.get("/words/1/edit").text)[1])
    ai_client.app.state.describe_pending()
    ai_client.post("/words/1/edit", data={"term": "limbo", "definition": "", "examples": "", "tags": "books", "base": base})
    word = rows(ai_client, "SELECT * FROM words")[0]
    assert (word["definition"], word["tags"]) == ("AI meaning of limbo", "books") and json.loads(word["examples"])
    base = html.unescape(re.search(r'name="base" value="([^"]*)"', ai_client.get("/words/1/edit").text)[1])
    ai_client.post("/words/1/edit", data=json.loads(base) | {"definition": "", "base": base})
    assert rows(ai_client, "SELECT definition FROM words") == [{"definition": ""}]  # clearing on purpose still works


def test_lookup_for_an_old_spelling_is_dropped(ai_client, ai):
    add(ai_client, term="affect", definition="")
    first = ai.describe

    def edited_meanwhile(term, source, definition):
        if term == "affect":
            ai_client.post("/words/1/edit", data={"term": "effect"})
        return first(term, source, definition)

    ai.describe = edited_meanwhile
    ai_client.app.state.describe_pending()
    assert rows(ai_client, "SELECT term, definition FROM words") == [{"term": "effect", "definition": "AI meaning of effect"}]


def test_outage_leaves_the_queue_waiting(ai_client, ai):
    ai_client.post("/add/many", data={"many": "a1\nb2\nc3", "fill": "1"})
    ai.fail = ai.wait = True
    ai_client.app.state.describe_pending()
    assert ai.calls == 1 and [r["ai_state"] for r in rows(ai_client, "SELECT ai_state FROM words")] == ["pending"] * 3
    ai.fail = False
    ai_client.app.state.describe_pending()
    assert {r["ai_state"] for r in rows(ai_client, "SELECT ai_state FROM words")} == {"done"}


def test_misspelt_word_waits_for_a_decision(ai_client, ai):
    ai.spelling = "accommodate"
    for _ in range(2):
        add(ai_client, term="accomodate", definition="", another_sense="1")
    ai_client.app.state.describe_pending()
    assert "Did you mean" in ai_client.get("/words/1").text
    assert "Learn it" not in ai_client.get("/study").text
    ai_client.post("/words/1/spelling", data={"accept": "1"})
    ai_client.post("/words/2/spelling", data={"accept": ""})
    ai_client.app.state.describe_pending()
    assert rows(ai_client, "SELECT term, ai_state FROM words") == [{"term": "accommodate", "ai_state": "done"}, {"term": "accomodate", "ai_state": "done"}]


def test_changed_entry_is_asked_again_not_marked_wrong(client):
    add(client, goal="use")
    client.post("/study/new/1", data={"action": "learn"})
    page = client.get("/study")
    client.post("/words/1/edit", data={"term": "obdurate", "definition": "stubborn", "key_ideas": "one"})
    assert "nothing was counted" in answer(client, page, result="right").text
    assert not rows(client, "SELECT * FROM reviews")


def test_same_sentence_does_not_pass_twice(ai_client):
    add(ai_client, goal="use")
    ai_client.post("/sentence/1", data={"situation": "S1", "text": "He was obdurate about it."})
    assert "exact sentence before" in ai_client.post("/sentence/1", data={"situation": "S2", "text": "he was obdurate about it"}).text


def test_unusual_form_can_be_claimed(client):
    add(client, term="forsake", goal="use")
    page = client.post("/sentence/1", data={"situation": "S1", "text": "He forsook her."})
    assert "Tick only what you are sure of" in client.post(page.url.path + "/judge", data={"overrule": "used"}).text


def test_your_text_survives_problems(client, ai_client):
    add(client)
    page = client.post("/words/1/uses", data={"text": "My long careful text."})
    assert page.status_code == 400 and "My long careful text." in page.text
    with client.app.state.store.tx() as db:
        db.execute("INSERT INTO writings (day, prompt, text, state) VALUES ('2026-01-01', 'p', 'old', 'done')")
    assert "A different text" in client.post("/write/1", data={"text": "A different text"}).text
    page = client.post("/words/1/edit", data={"term": "x", "note": "y" * 9000})
    assert page.status_code == 422 and "check the form" in page.text


def test_only_safe_hosts_without_a_password(client, config):
    assert client.get("/words", headers={"Host": "evil.example:8000"}).status_code == 403
    for host in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000", "192.168.1.5"):
        assert client.get("/words", headers={"Host": host}).status_code == 200, host


def test_open_network_needs_a_password(tmp_path):
    with pytest.raises(SystemExit):
        Config(data_dir=tmp_path, password="", bind_address="0.0.0.0")
    Config(data_dir=tmp_path, password="x", bind_address="0.0.0.0")


def test_wrong_passwords_are_slowed_down(config):
    config.password = "right"
    client = TestClient(create_app(config, background=False))
    codes = [client.post("/login", data={"password": "wrong"}).status_code for _ in range(7)]
    assert codes == [401] * 5 + [429] * 2
    assert client.post("/login", data={"password": "right"}).status_code == 429


def test_removing_the_key_releases_waiting_words(ai_client, config):
    add(ai_client, definition="")
    TestClient(create_app(config, background=False))
    assert rows(ai_client, "SELECT ai_state FROM words") == [{"ai_state": ""}]


def test_situation_counts_when_judging_yourself(client):
    add(client, goal="use", definition="stubborn")
    learn(client)
    client.post("/sentence/1", data={"situation": "S", "text": "My obdurate aunt refused every offer."})
    client.post("/sentence/result/1/judge", data={"checks": ["meaning", "shows", "grammar", "natural"]})
    assert rows(client, "SELECT passed FROM sentences") == [{"passed": 0}]


def test_json_export_has_settings_but_no_secret(client):
    data = client.get("/export.json").json()
    assert data["settings"]["new_use"] == 1 and "secret" not in str(data)


def test_essay_questions(client):
    client.post("/write/new")
    first = rows(client, "SELECT * FROM writings")[0]["prompt"]
    assert "discursive essay" in client.get("/write").text and first.endswith("?")
    seen = {first}
    for _ in range(5):
        client.post("/write/new", data={"swap": "1"})
        open_now = rows(client, "SELECT * FROM writings")
        assert len(open_now) == 1
        seen.add(open_now[0]["prompt"])
    assert len(seen) == 6
    client.post("/write/new")  # without swap, the open question stays
    assert rows(client, "SELECT prompt FROM writings")[0]["prompt"] == open_now[0]["prompt"]
    client.post("/write/1", data={"text": "On the one hand."})
    client.post("/write/new", data={"swap": "1"})
    assert rows(client, "SELECT text FROM writings WHERE id = 1") == [{"text": "On the one hand."}]


def test_studying_can_always_start(client):
    add(client, "limbo", definition="")
    add(client, "zeal", definition="")
    home = client.get("/").text
    assert "2 new words to start" in home and "Start studying" in home
    page = client.get("/study").text
    assert "limbo" in page and "Copy prompt for 2 words" in page
    skipped = client.get("/study?skip=1").text
    assert '/study/define/2"' in skipped
    assert "Done for today" in client.get("/study?skip=2").text
    page = client.post("/study/define/1", data={"definition": "a state between two others"}).text
    assert "Learn it" in page and "a state between" in page  # straight on to learning
    client.post("/study/define/1", data={"definition": "overwritten?"})
    assert rows(client, "SELECT definition FROM words WHERE id = 1") == [{"definition": "a state between two others"}]


def test_waiting_for_ai_does_not_hold_back_other_words(client):
    add(client, "limbo", definition="")
    add(client, "obdurate", definition="stubborn")
    assert "Learn it" in client.get("/study").text and "obdurate" in client.get("/study").text


def test_daily_limit_is_explained(client):
    for word in ("one", "two"):
        add(client, word, goal="use", definition="a number")
    learn(client)
    assert "1 new word waits for the coming days" in client.get("/").text
