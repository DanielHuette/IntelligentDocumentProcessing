from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
import respx

from belegerfassung.corpus.files import DocumentInput
from belegerfassung.errors import (
    ConfigError,
    ProviderError,
    ResponseFormatError,
    TransientProviderError,
)
from belegerfassung.providers.base import JsonTransport, parse_json_object
from belegerfassung.providers.clients import (
    ANTHROPIC_URL,
    OPENROUTER_KEY_URL,
    OPENROUTER_URL,
    AnthropicClient,
    OpenRouterClient,
)

OFF = {"type": "disabled"}
TEXT = DocumentInput(text="Rechnung 1")
IMAGE = DocumentInput(jpeg=b"\xff\xd8\xff")


@pytest.fixture
def transport() -> JsonTransport:
    transport = JsonTransport(httpx.Client(timeout=5), max_attempts=2)
    transport._post.retry.wait = lambda _state: 0
    return transport


def _anthropic_reply(text: str = '{"gross": 1}') -> dict[str, object]:
    return {
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


@pytest.mark.parametrize(
    "text",
    ['{"a": 1}', '```json\n{"a": 1}\n```', 'Here you go: {"a": 1} done', '{bad} {"a": 1}'],
)
def test_parse_json_object_tolerates_wrapping(text: str) -> None:
    assert parse_json_object(text) == {"a": 1}


@pytest.mark.parametrize("text", ["no json", '{"a": 1', "[1, 2]"])
def test_parse_json_object_rejects_garbage(text: str) -> None:
    with pytest.raises(ResponseFormatError):
        parse_json_object(text)


@respx.mock
def test_anthropic_client_sends_text_and_reads_usage(transport: JsonTransport) -> None:
    route = respx.post(ANTHROPIC_URL).respond(json=_anthropic_reply())
    result = AnthropicClient(transport, "key").complete("haiku", "system", TEXT, 100, OFF)
    body = json.loads(route.calls.last.request.content)
    assert body["thinking"] == OFF
    assert body["messages"][0]["content"] == [
        {"type": "text", "text": "<document>\nRechnung 1\n</document>"}
    ]
    assert route.calls.last.request.headers["x-api-key"] == "key"
    assert result.payload == {"gross": 1}
    assert (result.usage.input_tokens, result.usage.output_tokens) == (10, 5)
    assert result.usage.billed_usd is None


@respx.mock
def test_anthropic_client_sends_scans_as_image(transport: JsonTransport) -> None:
    route = respx.post(ANTHROPIC_URL).respond(json=_anthropic_reply())
    AnthropicClient(transport, "key").complete("haiku", "system", IMAGE, 100, OFF)
    image = json.loads(route.calls.last.request.content)["messages"][0]["content"][0]
    assert image["type"] == "image"
    assert image["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "/9j/"}


@respx.mock
def test_openrouter_client_reports_billed_cost(transport: JsonTransport) -> None:
    route = respx.post(OPENROUTER_URL).respond(
        json={
            "choices": [{"message": {"content": '{"gross": 2}'}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 7, "cost": 0.000123},
        }
    )
    result = OpenRouterClient(transport, "key").complete("m", "s", IMAGE, 50, {"effort": "low"})
    body = json.loads(route.calls.last.request.content)
    assert body["usage"] == {"include": True}
    assert body["reasoning"] == {"effort": "low"}
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][1]["content"][0]["image_url"]["url"] == "data:image/jpeg;base64,/9j/"
    assert result.payload == {"gross": 2}
    assert result.usage.billed_usd == Decimal("0.000123")


@respx.mock
def test_openrouter_client_without_cost_leaves_it_empty(transport: JsonTransport) -> None:
    respx.post(OPENROUTER_URL).respond(
        json={"choices": [{"message": {"content": "{}"}}], "usage": {}}
    )
    result = OpenRouterClient(transport, "key").complete("m", "s", TEXT, 50, {})
    assert result.usage.billed_usd is None


@respx.mock
def test_openrouter_client_requires_choices(transport: JsonTransport) -> None:
    respx.post(OPENROUTER_URL).respond(json={"choices": []})
    with pytest.raises(ResponseFormatError, match="no choices"):
        OpenRouterClient(transport, "key").complete("m", "s", TEXT, 50, {})


@respx.mock
def test_transient_errors_are_retried(transport: JsonTransport) -> None:
    route = respx.post(ANTHROPIC_URL).mock(
        side_effect=[httpx.Response(529), httpx.Response(200, json=_anthropic_reply("{}"))]
    )
    AnthropicClient(transport, "key").complete("m", "s", TEXT, 10, OFF)
    assert route.call_count == 2


@respx.mock
def test_transient_errors_give_up_after_last_attempt(transport: JsonTransport) -> None:
    respx.post(ANTHROPIC_URL).respond(status_code=429)
    with pytest.raises(TransientProviderError):
        AnthropicClient(transport, "key").complete("m", "s", TEXT, 10, OFF)


@respx.mock
def test_permanent_errors_are_not_retried(transport: JsonTransport) -> None:
    route = respx.post(OPENROUTER_URL).respond(status_code=402, text="insufficient credits")
    with pytest.raises(ProviderError, match="402"):
        OpenRouterClient(transport, "key").complete("m", "s", TEXT, 10, {})
    assert route.call_count == 1


@respx.mock
def test_timeouts_are_transient(transport: JsonTransport) -> None:
    respx.post(ANTHROPIC_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(TransientProviderError, match="timeout"):
        AnthropicClient(transport, "key").complete("m", "s", TEXT, 10, OFF)


@respx.mock
def test_openrouter_reports_money_left_on_the_key(transport: JsonTransport) -> None:
    respx.get(OPENROUTER_KEY_URL).respond(json={"data": {"limit": 10, "limit_remaining": 9.25}})
    assert OpenRouterClient(transport, "key").remaining_usd() == Decimal("9.25")


@respx.mock
def test_openrouter_key_without_limit_is_refused(transport: JsonTransport) -> None:
    respx.get(OPENROUTER_KEY_URL).respond(json={"data": {"limit": None, "limit_remaining": None}})
    with pytest.raises(ConfigError, match="no spending limit"):
        OpenRouterClient(transport, "key").remaining_usd()


@respx.mock
def test_openrouter_key_errors_are_reported(transport: JsonTransport) -> None:
    respx.get(OPENROUTER_KEY_URL).respond(status_code=401, text="no auth")
    with pytest.raises(ProviderError, match="401"):
        OpenRouterClient(transport, "key").remaining_usd()
