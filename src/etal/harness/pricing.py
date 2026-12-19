"""List prices of the models agents run on, to price token usage the same under any login.

Prices are US dollars per million tokens. A cache write is priced at the 5-minute rate unless the
harness says it was a 1-hour write.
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
}

# An unknown model is priced at the most expensive rates in the table, so that it never runs free.
FALLBACK = _prices(10, 50, 1.00)

_SUFFIX = re.compile(r"(\[[^\]]*\]|-\d{8}|@\d{8})$")  # "[1m]", date snapshots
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
    dollars = (
        input_tokens * prices.input
        + output_tokens * prices.output
        + cache_read_tokens * prices.cache_read
        + (cache_write_tokens - cache_write_1h_tokens) * prices.cache_write
        + cache_write_1h_tokens * prices.cache_write_1h
    )
    return dollars / 1_000_000
