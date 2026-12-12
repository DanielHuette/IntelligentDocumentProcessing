from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from belegerfassung.config import Settings
from belegerfassung.corpus.files import DocumentInput
from belegerfassung.domain import Classification, Extraction, GateResult, StackPart
from belegerfassung.errors import ProviderError, ResponseFormatError
from belegerfassung.parsing import (
    classification_from_payload,
    extraction_from_payload,
    stack_parts_from_payload,
)
from belegerfassung.prompts import stack_system_prompt, system_prompt
from belegerfassung.providers.base import CallResult, JsonTransport, Usage
from belegerfassung.providers.clients import AnthropicClient, OpenRouterClient
from belegerfassung.rules import (
    decide_stack,
    gate,
    needs_second_opinion,
    stack_needs_second_opinion,
)

ANTHROPIC = "Anthropic"
OPENROUTER = "OpenRouter"
HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
PRICES_CHECKED = "2026-12-11"
MILLION = Decimal(1_000_000)
MAX_OUTPUT_TOKENS = 1500
STACK_MAX_OUTPUT_TOKENS = 24000
STACK_SYSTEM = "sonnet"
OPENROUTER_MAX_TOKENS = 4000
THINKING_OFF: dict[str, dict[str, str]] = {
    HAIKU: {"type": "disabled"},
    SONNET: {"type": "between_tools"},
}
LOW_REASONING: dict[str, Any] = {"effort": "low", "exclude": True}


@dataclass(frozen=True, slots=True)
class Price:
    input: Decimal
    output: Decimal

    def cost(self, usage: Usage) -> Decimal:
        return (self.input * usage.input_tokens + self.output * usage.output_tokens) / MILLION


ANTHROPIC_PRICES: dict[str, Price] = {
    HAIKU: Price(Decimal("0.10"), Decimal("0.50")),
    SONNET: Price(Decimal("2"), Decimal("10")),
}


@dataclass(frozen=True, slots=True)
class SystemSpec:
    key: str
    label: str
    provider: str
    model: str


@dataclass(frozen=True, slots=True)
class Answer:
    classification: Classification
    extraction: Extraction
    latency_ms: float
    cost_usd: Decimal


SYSTEMS: tuple[SystemSpec, ...] = (
    SystemSpec("haiku", "Claude Haiku 5.5", ANTHROPIC, HAIKU),
    SystemSpec("sonnet", "Claude Sonnet 5.5", ANTHROPIC, SONNET),
    SystemSpec("gpt_luna", "GPT-5.6 Luna", OPENROUTER, "openai/gpt-5.6-luna"),
    SystemSpec("gpt_terra", "GPT-5.6 Terra", OPENROUTER, "openai/gpt-5.6-terra"),
    SystemSpec("gemini_flash", "Gemini 3.8 Flash", OPENROUTER, "google/gemini-3.8-flash"),
    SystemSpec("gemini_hydrogen", "Gemini 4 Hydrogen", OPENROUTER, "google/gemini-4-hydrogen"),
    SystemSpec("deepseek_flash", "DeepSeek V4.1 Flash", OPENROUTER, "deepseek/deepseek-v4.1-flash"),
    SystemSpec("mistral_small", "Mistral Small 2603", OPENROUTER, "mistralai/mistral-small-2603"),
    SystemSpec("gemma", "Gemma 4 31B", OPENROUTER, "google/gemma-4-31b-it"),
    SystemSpec("llama", "Llama 4 Maverick", OPENROUTER, "meta-llama/llama-4-maverick"),
    SystemSpec("qwen_max", "Qwen 4 Max", OPENROUTER, "qwen/qwen4-max"),
    SystemSpec("qwen_flash", "Qwen 3.8 Flash", OPENROUTER, "qwen/qwen3.8-flash"),
    SystemSpec("grok", "Grok 4.7", OPENROUTER, "x-ai/grok-4.7"),
    SystemSpec("kimi", "Kimi K3.1 Pro", OPENROUTER, "moonshotai/kimi-k3.1-pro"),
    SystemSpec("glm", "GLM 5.4", OPENROUTER, "z-ai/glm-5.4"),
    SystemSpec("minimax", "MiniMax M4", OPENROUTER, "minimax/minimax-m4"),
)
SYSTEMS_BY_KEY: dict[str, SystemSpec] = {spec.key: spec for spec in SYSTEMS}


class Clients:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._http = httpx.Client(timeout=settings.request_timeout_seconds)
        self._transport = JsonTransport(self._http, settings.max_attempts)
        self._anthropic: AnthropicClient | None = None
        self._openrouter: OpenRouterClient | None = None

    def close(self) -> None:
        self._http.close()

    def anthropic(self) -> AnthropicClient:
        if self._anthropic is None:
            key = self._settings.require("anthropic_api_key")
            self._anthropic = AnthropicClient(self._transport, key)
        return self._anthropic

    def openrouter(self) -> OpenRouterClient:
        if self._openrouter is None:
            key = self._settings.require("openrouter_api_key")
            self._openrouter = OpenRouterClient(self._transport, key)
        return self._openrouter


def _cost(spec: SystemSpec, result: CallResult) -> Decimal:
    if spec.provider == ANTHROPIC:
        return ANTHROPIC_PRICES[spec.model].cost(result.usage)
    if result.usage.billed_usd is None:
        raise ResponseFormatError(f"OpenRouter reported no cost for {spec.model}")
    return result.usage.billed_usd


def answer(spec: SystemSpec, clients: Clients, document: DocumentInput) -> Answer:
    if spec.provider == ANTHROPIC:
        result = clients.anthropic().complete(
            spec.model, system_prompt(), document, MAX_OUTPUT_TOKENS, THINKING_OFF[spec.model]
        )
    else:
        result = clients.openrouter().complete(
            spec.model, system_prompt(), document, OPENROUTER_MAX_TOKENS, LOW_REASONING
        )
    return Answer(
        classification_from_payload(result.payload),
        extraction_from_payload(result.payload),
        result.latency_ms,
        _cost(spec, result),
    )


@dataclass(frozen=True, slots=True)
class Decision:
    gate: GateResult
    answer: Answer
    latency_ms: float
    cost_usd: Decimal


def staged(first: Answer, second: Callable[[], Answer], booked: Collection[str]) -> Decision:
    first_gate = gate(first.classification, first.extraction, booked)
    if not needs_second_opinion(first_gate):
        return Decision(first_gate, first, first.latency_ms, first.cost_usd)
    escalated = second()
    return Decision(
        gate(escalated.classification, escalated.extraction, booked),
        escalated,
        first.latency_ms + escalated.latency_ms,
        first.cost_usd + escalated.cost_usd,
    )


@dataclass(frozen=True, slots=True)
class StackAnswer:
    parts: tuple[StackPart, ...]
    latency_ms: float
    cost_usd: Decimal


def call_stack(spec: SystemSpec, clients: Clients, stack: DocumentInput) -> CallResult:
    if spec.provider != ANTHROPIC:
        raise ProviderError(f"{spec.label} cannot read a PDF stack in this project")
    return clients.anthropic().complete(
        spec.model,
        stack_system_prompt(),
        stack,
        STACK_MAX_OUTPUT_TOKENS,
        THINKING_OFF[spec.model],
    )


def stack_answer(spec: SystemSpec, result: CallResult) -> StackAnswer:
    try:
        parts = stack_parts_from_payload(result.payload)
    except ResponseFormatError:
        parts = ()
    return StackAnswer(parts, result.latency_ms, ANTHROPIC_PRICES[spec.model].cost(result.usage))


@dataclass(frozen=True, slots=True)
class StackDecision:
    answer: StackAnswer
    results: tuple[GateResult, ...]
    escalated: bool
    latency_ms: float
    cost_usd: Decimal


def staged_stack(
    first: StackAnswer,
    second: Callable[[], StackAnswer],
    page_count: int,
    booked: Collection[str],
) -> StackDecision:
    if not stack_needs_second_opinion(first.parts, page_count):
        results = decide_stack(first.parts, page_count, booked)
        return StackDecision(first, results, False, first.latency_ms, first.cost_usd)
    escalated = second()
    return StackDecision(
        escalated,
        decide_stack(escalated.parts, page_count, booked),
        True,
        first.latency_ms + escalated.latency_ms,
        first.cost_usd + escalated.cost_usd,
    )
