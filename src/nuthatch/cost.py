"""Cost cap for model calls (spec, Model and settings; V1 brief, deliverable 10).

Before every call the meter reserves an amount and refuses the call if spent plus reserved would
cross the cap. The reservation is what the call can cost at most: the prompt's input tokens plus
the maximum output tokens at the price ceiling that every request also sends as
``provider.max_price`` (or the most expensive call so far, should one ever cost more). Input tokens
are estimated generously (one token per three characters). After the call the reservation is
replaced by the cost OpenRouter reports, or by tokens times the ceiling when no cost comes back. A
request that was sent but never answered may still be billed, and an answer without usage doesn't
say what it cost: in both cases the reservation stays as the cost.

Calls run concurrently, so reservations of calls still in flight count as spent. Every call is
appended to the run's ledger (``calls.jsonl``) as soon as it returns, so a resumed run knows what
was already spent even when the interrupted step's results were lost. While a request waits for its
answer it is listed in ``open_calls.jsonl`` with its reservation. What Ctrl-C, a kill or a crash
leaves there may have been billed, so it goes into the ledger as spent (``count_open_calls``).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from nuthatch.config import Price

CHARS_PER_TOKEN_ESTIMATE = 3
OPEN_CALLS_FILE = "open_calls.jsonl"
"""Next to the ledger; exists only while requests wait for an answer."""


class CallRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    note_path: str
    section: int
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    cost_source: Literal["reported", "estimated", "assumed"]
    """``assumed``: no answer (timeout, lost connection, Ctrl-C) or one without usage, so the
    reservation counts as spent."""
    latency_s: float


class CostCapReachedError(RuntimeError):
    """The next call could cross the cost cap; nothing was sent."""


def tokens_cost(price: Price | None, input_tokens: int, output_tokens: int) -> float:
    if price is None:
        return 0.0
    return (input_tokens * price.input_per_mtok + output_tokens * price.output_per_mtok) / 1e6


class CostMeter:
    def __init__(
        self,
        cap_usd: float,
        price: Price | None,
        max_output_tokens: int,
        earlier_calls: Iterable[CallRecord] = (),
        ledger: Path | None = None,
    ) -> None:
        self.cap_usd = cap_usd
        self.ledger = ledger
        self.price = price
        self.max_output_tokens = max_output_tokens
        self.calls: list[CallRecord] = list(earlier_calls)
        self._pending = 0.0
        self._open: dict[tuple[str, int], CallRecord] = {}
        self._lock = asyncio.Lock()

    @property
    def spent(self) -> float:
        return sum(call.cost_usd for call in self.calls)

    @property
    def max_call(self) -> float:
        return max((call.cost_usd for call in self.calls), default=0.0)

    def call_ceiling(self, prompt_chars: int) -> float:
        input_tokens = math.ceil(prompt_chars / CHARS_PER_TOKEN_ESTIMATE)
        return tokens_cost(self.price, input_tokens, self.max_output_tokens)

    async def reserve(self, prompt_chars: int) -> float:
        """Reserve the cost of the next call or raise ``CostCapReachedError``."""
        async with self._lock:
            amount = max(self.max_call, self.call_ceiling(prompt_chars))
            if self.spent + self._pending + amount > self.cap_usd:
                msg = (
                    f"the next model call could cross the cost cap of {self.cap_usd:.2f} USD "
                    f"(spent {self.spent:.4f} USD)"
                )
                raise CostCapReachedError(msg)
            self._pending += amount
            return amount

    def settle(self, reserved: float, record: CallRecord | None) -> None:
        """Replace a reservation with the call's real cost (``None`` if nothing was charged)."""
        self._pending = max(0.0, self._pending - reserved)
        if record is not None:
            self.calls.append(record)
            if self.ledger is not None:
                _append(self.ledger, record)

    def sent(self, call: CallRecord) -> None:
        """A request goes out now; ``call`` is what it counts as if its answer never arrives."""
        if call.cost_usd > 0:  # a fake model bills nothing
            self._open[call.note_path, call.section] = call
            self._write_open_calls()

    def answered(self, call: CallRecord) -> None:
        """The request is settled, or its answer said that it isn't billed."""
        if self._open.pop((call.note_path, call.section), None) is not None:
            self._write_open_calls()

    def _write_open_calls(self) -> None:
        if self.ledger is None:
            return
        path = self.ledger.with_name(OPEN_CALLS_FILE)
        if not self._open:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        lines = [call.model_dump_json() + "\n" for call in self._open.values()]
        partial.write_text("".join(lines), encoding="utf-8")
        partial.replace(path)


def _append(ledger: Path, record: CallRecord) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(record.model_dump_json() + "\n")


def count_open_calls(ledger: Path) -> None:
    """Enter the requests an interrupted run left without an answer into its ledger, as spent."""
    open_calls = ledger.with_name(OPEN_CALLS_FILE)
    for call in read_ledger(open_calls):
        _append(ledger, call)
    open_calls.unlink(missing_ok=True)


def read_ledger(path: Path) -> list[CallRecord]:
    """Every call recorded in a run's ledger (``calls.jsonl``); unreadable lines are skipped."""
    if not path.is_file():
        return []
    calls: list[CallRecord] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            calls.append(CallRecord.model_validate_json(line))
        except ValueError:
            continue
    return calls
