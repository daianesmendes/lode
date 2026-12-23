import json

import httpx
import pytest

from lode.site import llm as llm_module
from lode.site.llm import Endpoint
from lode.site.translate import translate, translate_all

CHAIN = [Endpoint("https://llm.test", "k", "m")]


@pytest.fixture(autouse=True)
def no_resting_models():
    llm_module._resting.clear()
    yield
    llm_module._resting.clear()


def api(reply, calls=None):
    """Fake LLM: `reply` turns the list of {"id", "text"} into the items answered."""

    def handler(request):
        sent = json.loads(json.loads(request.content)["messages"][1]["content"])
        if calls is not None:
            calls.append([x["text"] for x in sent])
        content = json.dumps({"items": reply(sent)})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return httpx.Client(transport=httpx.MockTransport(handler))


def pt(sent):
    return [{"id": x["id"], "portuguese": f"pt {x['text']}"} for x in sent]


def test_translations_are_matched_by_id_not_by_order():
    client = api(lambda sent: list(reversed(pt(sent))))
    assert translate(client, CHAIN, ["a", "b"]) == {"a": "pt a", "b": "pt b"}


def test_unknown_ids_and_empty_answers_are_dropped():
    client = api(lambda _: [{"id": 0, "portuguese": " "}, {"id": 9, "portuguese": "x"}])
    assert translate(client, CHAIN, ["a"]) == {}


def test_only_missing_texts_are_asked_again(tmp_path):
    cache, calls = tmp_path / "pt.json", []
    translate_all(api(pt, calls), CHAIN, ["a", "a", "b"], cache)
    assert translate_all(api(pt, calls), CHAIN, ["a", "b", "c"], cache)["c"] == "pt c"
    assert calls == [["a", "b"], ["c"]]


def test_a_refusal_keeps_what_was_already_translated(tmp_path):
    cache = tmp_path / "pt.json"
    translate_all(api(pt), CHAIN, ["a"], cache)
    down = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(429)))
    assert translate_all(down, CHAIN, ["a", "b"], cache) == {"a": "pt a"}
