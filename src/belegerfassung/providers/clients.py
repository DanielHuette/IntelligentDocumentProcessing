from __future__ import annotations

import base64
from decimal import Decimal
from typing import Any

from belegerfassung.corpus.files import DocumentInput
from belegerfassung.errors import ConfigError, ResponseFormatError
from belegerfassung.prompts import IMAGE_INSTRUCTION, stack_instruction, wrap_text
from belegerfassung.providers.base import CallResult, JsonTransport, Usage, parse_json_object

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
JPEG = "image/jpeg"
PDF = "application/pdf"


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def anthropic_content(document: DocumentInput) -> list[dict[str, Any]]:
    if document.pdf is not None:
        return [
            {
                "type": "document",
                "source": {"type": "base64", "media_type": PDF, "data": _base64(document.pdf)},
            },
            {"type": "text", "text": stack_instruction(document.page_count)},
        ]
    if document.jpeg is not None:
        return [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": JPEG, "data": _base64(document.jpeg)},
            },
            {"type": "text", "text": IMAGE_INSTRUCTION},
        ]
    return [{"type": "text", "text": wrap_text(document.text or "")}]


def openrouter_content(document: DocumentInput) -> list[dict[str, Any]]:
    if document.jpeg is not None:
        return [
            {
                "type": "image_url",
                "image_url": {"url": f"data:{JPEG};base64,{_base64(document.jpeg)}"},
            },
            {"type": "text", "text": IMAGE_INSTRUCTION},
        ]
    return [{"type": "text", "text": wrap_text(document.text or "")}]


class AnthropicClient:
    def __init__(self, transport: JsonTransport, api_key: str) -> None:
        self._transport = transport
        self._headers = {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION}

    def complete(
        self,
        model: str,
        system: str,
        document: DocumentInput,
        max_tokens: int,
        thinking: dict[str, str],
    ) -> CallResult:
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "thinking": thinking,
            "system": system,
            "messages": [{"role": "user", "content": anthropic_content(document)}],
        }
        data, latency = self._transport.post(ANTHROPIC_URL, self._headers, body)
        text = "".join(block.get("text", "") for block in data.get("content", []))
        usage = data.get("usage", {})
        return CallResult(
            parse_json_object(text),
            Usage(int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))),
            latency,
        )


class OpenRouterClient:
    def __init__(self, transport: JsonTransport, api_key: str) -> None:
        self._transport = transport
        self._headers = {"Authorization": f"Bearer {api_key}"}

    def remaining_usd(self) -> Decimal:
        data = self._transport.get(OPENROUTER_KEY_URL, self._headers).get("data") or {}
        remaining = data.get("limit_remaining")
        if remaining is None:
            raise ConfigError("the OpenRouter key has no spending limit; set one before measuring")
        return Decimal(str(remaining))

    def complete(
        self,
        model: str,
        system: str,
        document: DocumentInput,
        max_tokens: int,
        reasoning: dict[str, Any],
    ) -> CallResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": openrouter_content(document)},
            ],
            "max_tokens": max_tokens,
            "reasoning": reasoning,
            "response_format": {"type": "json_object"},
            "usage": {"include": True},
        }
        data, latency = self._transport.post(OPENROUTER_URL, self._headers, body)
        choices = data.get("choices") or []
        if not choices:
            raise ResponseFormatError(f"no choices in answer of {model}")
        text = choices[0].get("message", {}).get("content") or ""
        usage = data.get("usage") or {}
        return CallResult(
            parse_json_object(text),
            Usage(
                int(usage.get("prompt_tokens", 0)),
                int(usage.get("completion_tokens", 0)),
                None if usage.get("cost") is None else Decimal(str(usage["cost"])),
            ),
            latency,
        )
