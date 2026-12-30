"""The real request the SDK builds, sent to a local stand-in for the API."""
import json

import anthropic
import httpx2
import pytest

from app.ai import AI, AIError

GOOD = {"correct_meaning": True, "shows_meaning": False, "fits_situation": True, "grammatical": True, "natural": True,
        "main_issue": "", "explanation": "x", "model_sentence": "y"}


def fake(reply, status=200, stop="end_turn", raw=None):
    ai, sent = AI("test-key", "claude-opus-5-6"), []

    def handle(request):
        sent.append((request, json.loads(request.content)))
        if raw is not None:
            return httpx2.Response(200, text=raw, headers={"content-type": "text/html"})
        body = reply if status != 200 else {
            "id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": stop, "stop_sequence": None,
            "content": [{"type": "text", "text": json.dumps(reply)}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        return httpx2.Response(status, json=body)

    ai.client = anthropic.Anthropic(api_key="test-key", http_client=httpx2.Client(transport=httpx2.MockTransport(handle)))
    return ai, sent


WORD = {"id": 1, "term": "obdurate", "definition": "stubborn"}


def test_request_shape_and_strict_pass():
    ai, sent = fake(GOOD)
    assert ai.check_sentence(WORD, "s", "He was obdurate.").passed is False
    request, body = sent[0]
    assert body["output_config"]["effort"] == "medium" and body["output_config"]["format"]["type"] == "json_schema"
    assert body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in request.headers["anthropic-beta"]
    assert not {"temperature", "tool_choice", "thinking", "output_format"} & set(body)


@pytest.mark.parametrize("status, wait, text", [(400, True, "credit is low"), (401, True, "key was rejected"), (404, True, "not found"),
                                                (429, True, "busy"), (529, True, "529")])
def test_errors_are_explained(status, wait, text):
    ai, sent = fake({"type": "error", "error": {"type": "e", "message": "credit is low"}}, status=status)
    with pytest.raises(AIError, match=text) as error:
        ai.check_sentence(WORD, "s", "x")
    assert error.value.wait is wait and len(sent) == 1  # no silent retry while the user waits


@pytest.mark.parametrize("options", [{"stop": "refusal"}, {"stop": "schema_enforcement_failed"}, {"stop": "max_tokens"}, {"raw": "<html>"}])
def test_unusable_replies_become_ai_errors(options):
    ai, _ = fake(GOOD, **options)
    with pytest.raises(AIError):
        ai.check_sentence(WORD, "s", "x")
