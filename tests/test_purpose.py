import json

import pytest

from app import exchange
from tests.test_exchange import entry, first, paste, tasks
from tests.test_web import add, learn, rows


def state(client):
    return rows(client, "SELECT track, purpose_ai, purpose_why FROM words WHERE id = 1")[0]


def test_ai_decides_for_a_new_word(client):
    assert 'value="ai" checked' in client.get("/add").text
    add(client, "mitigate", definition="", goal="ai")
    assert state(client) == {"track": "recognise", "purpose_ai": "waiting", "purpose_why": ""}
    task = first(client)
    text = exchange.prompt([task])
    assert '"decide_purpose": true' in text and "8881" in text
    reply = entry(task, examples=["Laws mitigate harm."], purpose="Use", purpose_reason="Precise and common in essays.")
    assert "Precise and common" in paste(client, reply).text
    paste(client, reply, path="/ai/apply", accept=[task.id])
    assert state(client) == {"track": "use", "purpose_ai": "done", "purpose_why": "Precise and common in essays."}
    assert "AI chose Use: Precise" in client.get("/words/1").text and not any(tasks(client).values())


@pytest.mark.parametrize("bad", ["", "both", "save"])
def test_no_clear_answer_is_asked_again(client, bad):
    add(client, "mitigate", definition="", goal="ai")
    task = first(client)
    paste(client, entry(task, examples=["Laws mitigate harm."], purpose=bad), path="/ai/apply", accept=[task.id])
    assert state(client)["purpose_ai"] == "waiting"
    task = first(client, "label")
    reply = {"id": task.id, "term": "mitigate", "part_of_speech": "verb", "themes": ["general"], "purpose": bad}
    assert "use” or “recognise" in exchange.read(json.dumps(reply), tasks(client)).bad[0][1]
    paste(client, reply | {"purpose": "recognise", "purpose_reason": "R"}, path="/ai/apply", accept=[task.id])
    assert state(client) == {"track": "recognise", "purpose_ai": "done", "purpose_why": "R"}


def test_a_choice_of_your_own_is_never_changed(client):
    add(client, "mitigate", definition="", goal="recognise")
    task = first(client)
    assert "decide_purpose" not in task.data
    paste(client, entry(task, examples=["Laws mitigate harm."], purpose="use"), path="/ai/apply", accept=[task.id])
    assert state(client)["track"] == "recognise"
    client.post("/words/1/purpose")
    old = first(client, "label")
    client.post("/words/1/track", data={"track": "recognise"})  # changed my mind: the old answer no longer applies
    paste(client, {"id": old.id, "term": "mitigate", "part_of_speech": "verb", "themes": ["general"], "purpose": "use"}, path="/ai/apply", accept=[old.id])
    assert state(client) == {"track": "recognise", "purpose_ai": "", "purpose_why": ""}


def test_words_already_being_studied(client):
    add(client, "obdurate", definition="stubborn", goal="use")
    learn(client)
    add(client, "kept", definition="x", goal="saved")
    assert "for 1 word you" in client.get("/ai").text
    assert "1 word is in the queue" in client.post("/ai/purposes").text
    cards = rows(client, "SELECT * FROM cards")
    task = first(client)
    paste(client, entry(task, examples=["An obdurate man."], purpose="recognise"), path="/ai/apply", accept=[task.id])
    assert state(client)["track"] == "recognise" and len(rows(client, "SELECT * FROM cards")) == len(cards)
    assert client.get("/study").status_code == 200


def test_list_goes_to_ai_as_well(client):
    client.post("/add/many", data={"many": "mitigate | make less severe\nlimbo", "goal": "ai"})
    assert {r["purpose_ai"] for r in rows(client, "SELECT purpose_ai FROM words")} == {"waiting"}
    assert "Learn it" in client.get("/study").text  # waiting for AI does not hold studying back


def test_with_an_api_key(ai_client):
    add(ai_client, "mitigate", definition="", goal="ai")
    ai_client.app.state.describe_pending()
    assert state(ai_client) == {"track": "use", "purpose_ai": "done", "purpose_why": "Useful in essays."}
    add(ai_client, "limbo", definition="", goal="recognise")
    ai_client.app.state.describe_pending()
    assert rows(ai_client, "SELECT track FROM words WHERE id = 2") == [{"track": "recognise"}]
