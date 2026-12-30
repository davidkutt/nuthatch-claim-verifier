import asyncio
from pathlib import Path

import pytest

from nuthatch.config import Price, load_config
from nuthatch.cost import (
    CallRecord,
    CostCapReachedError,
    CostMeter,
    count_open_calls,
    read_ledger,
    tokens_cost,
)

PRICE = Price(input_per_mtok=0.30, output_per_mtok=1.20)


def record(cost: float) -> CallRecord:
    return CallRecord(
        note_path="a.md",
        section=0,
        model="m",
        input_tokens=1,
        output_tokens=1,
        cost_usd=cost,
        cost_source="reported",
        latency_s=0.0,
    )


def test_call_ceiling_is_input_plus_max_output_at_the_price_ceiling() -> None:
    meter = CostMeter(0.5, PRICE, 4096)
    # 3000 characters -> 1000 input tokens; 4096 output tokens.
    assert meter.call_ceiling(3000) == pytest.approx((1000 * 0.30 + 4096 * 1.20) / 1e6)
    assert tokens_cost(None, 10, 10) == 0.0


async def test_later_calls_reserve_the_most_expensive_call_so_far() -> None:
    meter = CostMeter(0.5, PRICE, 4096, earlier_calls=[record(0.1), record(0.2)])
    assert meter.spent == pytest.approx(0.3)
    reserved = await meter.reserve(10)
    assert reserved == pytest.approx(0.2)  # 0.3 + 0.2 = 0.5 is still under the cap
    with pytest.raises(CostCapReachedError):
        await meter.reserve(10)  # in-flight reservations count as spent
    meter.settle(reserved, record(0.05))
    with pytest.raises(CostCapReachedError):
        await meter.reserve(10)  # 0.35 + 0.2 > 0.5


async def test_concurrent_reservations_cannot_overshoot() -> None:
    meter = CostMeter(1.0, PRICE, 4096, earlier_calls=[record(0.3)])
    results = await asyncio.gather(*(meter.reserve(1) for _ in range(5)), return_exceptions=True)
    granted = [r for r in results if isinstance(r, float)]
    assert len(granted) == 2  # 0.3 spent + 2 x 0.3 reserved <= 1.0; a third would cross it


async def test_calls_at_the_price_ceiling_after_cheap_ones_stay_under_the_cap() -> None:
    config = load_config().model
    price = config.prices[config.default]
    chars = 9000
    worst = tokens_cost(price, chars // 3, config.max_output_tokens)
    for cheap_calls in range(225, 251):  # 0.45 to 0.50 USD spent on cheap calls
        meter = CostMeter(
            0.5, price, config.max_output_tokens, earlier_calls=[record(0.002)] * cheap_calls
        )
        reserved = await asyncio.gather(
            *(meter.reserve(chars) for _ in range(config.concurrency)), return_exceptions=True
        )
        for amount in reserved:
            if isinstance(amount, float):
                meter.settle(amount, record(worst))
        assert meter.spent <= 0.5 + 1e-9


def test_a_request_is_on_file_from_before_it_goes_out_until_it_is_settled(tmp_path: Path) -> None:
    ledger = tmp_path / "run" / "calls.jsonl"
    open_calls = ledger.with_name("open_calls.jsonl")
    meter = CostMeter(0.5, PRICE, 4096, ledger=ledger)
    first, second = record(0.01), record(0.02).model_copy(update={"section": 1})
    meter.sent(first)
    meter.sent(second)
    assert read_ledger(open_calls) == [first, second]
    meter.answered(first)
    assert read_ledger(open_calls) == [second]
    count_open_calls(ledger)
    assert read_ledger(ledger) == [second]
    assert not open_calls.exists()
    count_open_calls(ledger)  # nothing left to count twice
    assert read_ledger(ledger) == [second]


def test_a_model_that_bills_nothing_leaves_nothing_on_file(tmp_path: Path) -> None:
    meter = CostMeter(0.5, PRICE, 4096, ledger=tmp_path / "calls.jsonl")
    meter.sent(record(0.0))
    assert list(tmp_path.iterdir()) == []
