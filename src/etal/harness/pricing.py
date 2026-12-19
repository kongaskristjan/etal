"""List prices of the models agents run on, to price token usage the same under any login.

Prices are US dollars per million tokens. A cache write is priced at the short-lived rate
(Anthropic's 5 minutes, OpenAI's default 30 minutes) unless the harness says it was a long-lived one
(Anthropic's 1 hour, OpenAI's 12 hours).

OpenAI prices: Standard tier of https://developers.openai.com/api/docs/pricing as of 2026-12-19,
for the models that Codex CLI rust-v0.179.0 lists (codex-rs/models-manager/models.json).
"""

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Prices:
    """Per-million-token list prices of one model."""

    input: float
    output: float
    cache_read: float
    cache_write: float
    cache_write_1h: float
    # Above `long_prompt_tokens` prompt tokens (input + cache) a request is billed at `long_prompt`.
    long_prompt_tokens: int | None = None
    long_prompt: "Prices | None" = None


def _prices(input: float, output: float, cache_read: float, **kwargs) -> Prices:
    return Prices(input, output, cache_read, input * 1.25, input * 2, **kwargs)


def _openai(input: float, output: float, cache_read: float) -> Prices:
    """Writes at 1.25x (30 minutes) and 2.5x (12 hours) input; a request over 272K prompt tokens
    is billed at twice the input and cache rates and 1.5 times the output rate."""

    def tier(input: float, output: float, cache_read: float, **kwargs) -> Prices:
        return Prices(input, output, cache_read, input * 1.25, input * 2.5, **kwargs)

    long_prompt = tier(input * 2, output * 1.5, cache_read * 2)
    return tier(input, output, cache_read, long_prompt_tokens=272_000, long_prompt=long_prompt)


PRICES: dict[str, Prices] = {
    "claude-fable-5-2": _prices(8, 40, 0.20),
    "claude-mythos-5-2": _prices(8, 40, 0.20),
    "claude-fable-5-1": _prices(10, 50, 0.25),
    "claude-mythos-5-1": _prices(10, 50, 0.25),
    "claude-fable-5": _prices(10, 50, 1.00),
    "claude-mythos-5": _prices(10, 50, 1.00),
    "claude-opus-5-5": _prices(4, 20, 0.20),
    "claude-opus-5": _prices(5, 25, 0.50),
    "claude-opus-4-8": _prices(5, 25, 0.50),
    "claude-opus-4-7": _prices(5, 25, 0.50),
    "claude-opus-4-6": _prices(5, 25, 0.50),
    "claude-sonnet-5-5": _prices(2, 10, 0.10),
    "claude-sonnet-5": _prices(2, 10, 0.20),
    "claude-sonnet-4-6": _prices(3, 15, 0.30),
    "claude-haiku-5-5": _prices(
        0.10, 0.50, 0.01, long_prompt_tokens=100_000, long_prompt=_prices(0.50, 2.50, 0.05)
    ),
    "claude-haiku-4-5": _prices(1, 5, 0.10),
    "gpt-6.3-astra": _openai(8, 40, 0.40),
    "gpt-6.2-astra": _openai(8, 40, 0.40),
    "gpt-6.2-sol": _openai(2, 10, 0.10),
    "gpt-6.1-sol": _openai(2, 10, 0.10),
    "gpt-6.1-terra": _openai(1, 5, 0.05),
    "gpt-6-astra": _openai(10, 50, 1.00),
    "gpt-6-sol": _openai(2, 10, 0.20),
    "gpt-6-luna": _openai(0.10, 0.50, 0.01),
    "gpt-5.6-sol": _openai(5, 30, 0.50),
    "gpt-5.6-terra": _openai(2, 12, 0.20),
    "gpt-5.6-luna": _openai(0.20, 1.20, 0.02),
    "gpt-5.5": _openai(5, 30, 0.50),
}

# An unknown model is priced at the most expensive rates in the table, so that it never runs free.
FALLBACK = _prices(10, 50, 1.00)

# "[1m]", date snapshots: "-20251001", "@20251001", "-2026-04-23"
_SUFFIX = re.compile(r"(\[[^\]]*\]|-\d{8}|@\d{8}|-\d{4}-\d{2}-\d{2})$")
_warned: set[str] = set()


def prices_for(model: str) -> Prices:
    """The prices of `model`, ignoring snapshot and context suffixes; `FALLBACK` if unknown."""
    name = model
    while (stripped := _SUFFIX.sub("", name)) != name:
        name = stripped
    if prices := PRICES.get(name):
        return prices
    if model not in _warned:
        _warned.add(model)
        logger.warning("no list price for model %r: priced at the fallback %s", model, FALLBACK)
    return FALLBACK


def request_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_write_1h_tokens: int = 0,
) -> float:
    """List-price cost in dollars of one model request. `cache_write_tokens` includes the 1-hour
    writes, which `cache_write_1h_tokens` singles out."""
    prices = prices_for(model)
    prompt = input_tokens + cache_read_tokens + cache_write_tokens
    if prices.long_prompt and prices.long_prompt_tokens and prompt > prices.long_prompt_tokens:
        prices = prices.long_prompt
    tokens = (input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)
    return _cost(prices, *tokens, cache_write_1h_tokens)


def summed_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """List-price cost in dollars of the tokens of many requests added up. Which of them were
    long enough for a long-prompt rate is unknown, so all are priced at the normal rates."""
    tokens = (input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)
    return _cost(prices_for(model), *tokens, 0)


def _cost(
    prices: Prices, input: int, output: int, cache_read: int, cache_write: int, cache_write_1h: int
) -> float:
    dollars = (
        input * prices.input
        + output * prices.output
        + cache_read * prices.cache_read
        + (cache_write - cache_write_1h) * prices.cache_write
        + cache_write_1h * prices.cache_write_1h
    )
    return dollars / 1_000_000
