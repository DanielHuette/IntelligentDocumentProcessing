from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from belegerfassung.errors import ProviderError, ResponseFormatError, TransientProviderError

logger = logging.getLogger(__name__)

TRANSIENT_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504, 529})


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int
    output_tokens: int
    billed_usd: Decimal | None = None


@dataclass(frozen=True, slots=True)
class CallResult:
    payload: dict[str, Any]
    usage: Usage
    latency_ms: float


class JsonTransport:
    def __init__(self, client: httpx.Client, max_attempts: int) -> None:
        self._client = client
        self._post = retry(
            retry=retry_if_exception_type(TransientProviderError),
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential_jitter(multiplier=2, max=40),
            reraise=True,
        )(self._post_once)

    def post(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[Any, float]:
        return self._post(url, headers, body)

    def get(self, url: str, headers: dict[str, str]) -> Any:
        try:
            response = self._client.get(url, headers=headers)
        except httpx.TransportError as error:
            raise ProviderError(f"network error calling {url}: {error}") from error
        if response.is_error:
            raise ProviderError(f"status {response.status_code} from {url}: {response.text[:300]}")
        return response.json()

    def _post_once(
        self, url: str, headers: dict[str, str], body: dict[str, Any]
    ) -> tuple[Any, float]:
        started = time.perf_counter()
        try:
            response = self._client.post(url, headers=headers, json=body)
        except httpx.TimeoutException as error:
            raise TransientProviderError(f"timeout calling {url}") from error
        except httpx.TransportError as error:
            raise TransientProviderError(f"network error calling {url}: {error}") from error
        latency_ms = (time.perf_counter() - started) * 1000
        if response.status_code in TRANSIENT_STATUS:
            logger.warning("transient status %s from %s", response.status_code, url)
            raise TransientProviderError(f"status {response.status_code} from {url}")
        if response.is_error:
            raise ProviderError(f"status {response.status_code} from {url}: {response.text[:300]}")
        try:
            return response.json(), latency_ms
        except json.JSONDecodeError as error:
            raise ResponseFormatError(f"non-JSON body from {url}") from error


def parse_json_object(text: str) -> dict[str, Any]:
    start = text.find("{")
    if start < 0:
        raise ResponseFormatError(f"no JSON object in model output: {text[:120]!r}")
    decoder = json.JSONDecoder()
    while start >= 0:
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(value, dict):
            return value
        start = text.find("{", start + 1)
    raise ResponseFormatError(f"invalid JSON object in model output: {text[:120]!r}")
