import json
import math
import os
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_openai import ChatOpenAI

from nuthatch.claims.extract import NoteExtraction, RunControl, extract_note
from nuthatch.config import Price
from nuthatch.cost import (
    CostCapReachedError,
    CostMeter,
    count_open_calls,
    read_ledger,
    tokens_cost,
)
from nuthatch.llm import (
    MissingApiKeyError,
    ModelSpec,
    ModelSpecError,
    asks_for_openrouter,
    assert_zdr,
    openrouter_model,
    parse_model_spec,
    refuse_key_as_model_id,
    resolve_openrouter_id,
)
from nuthatch.notes.loader import parse_note

FAKE_KEY = "sk-or-v1-FAKE-LLM-TEST-not-a-real-key"
CEILING = Price(input_per_mtok=0.3, output_per_mtok=1.2)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("fake:fixtures", ModelSpec("fake:fixtures")),
        ("fake:invent", ModelSpec("fake:invent")),
        ("fake:inject", ModelSpec("fake:inject")),
        ("openrouter", ModelSpec("openrouter")),
        ("openrouter:vendor/model-x", ModelSpec("openrouter", "vendor/model-x")),
    ],
)
def test_model_specs(value: str, expected: ModelSpec) -> None:
    assert parse_model_spec(value) == expected


@pytest.mark.parametrize("value", ["fake", "fake:obedient", "openrouter:", "openai:gpt", ""])
def test_unknown_model_specs_are_refused(value: str) -> None:
    with pytest.raises(ModelSpecError):
        parse_model_spec(value)


def test_asks_for_openrouter_matches_what_a_gate_matches() -> None:
    assert asks_for_openrouter("openrouter")
    assert asks_for_openrouter("openrouter:x")
    assert not asks_for_openrouter("fake:fixtures")


def test_bare_openrouter_takes_the_variable_then_the_default() -> None:
    bare = ModelSpec("openrouter")
    assert resolve_openrouter_id(bare, {"NUTHATCH_OPENROUTER_MODEL": " v/m "}, "d/x") == (
        ModelSpec("openrouter", "v/m"),
        "NUTHATCH_OPENROUTER_MODEL",
    )
    assert resolve_openrouter_id(bare, {"NUTHATCH_OPENROUTER_MODEL": ""}, "d/x") == (
        ModelSpec("openrouter", "d/x"),
        "defaults.toml",
    )
    explicit = ModelSpec("openrouter", "a/b")
    assert (
        resolve_openrouter_id(explicit, {"NUTHATCH_OPENROUTER_MODEL": "v/m"}, "d/x")[0] == explicit
    )
    with pytest.raises(ModelSpecError) as raised:
        resolve_openrouter_id(bare, {"NUTHATCH_OPENROUTER_MODEL": "openrouter:v/m"}, "d/x")
    assert "openrouter:v/m" not in str(raised.value)


def test_a_model_id_that_looks_like_the_key_is_refused_without_echoing_it() -> None:
    with pytest.raises(ModelSpecError) as raised:
        refuse_key_as_model_id(
            ModelSpec("openrouter", f"vendor/{FAKE_KEY}"), {"OPENROUTER_API_KEY": FAKE_KEY}
        )
    assert FAKE_KEY not in str(raised.value)
    with pytest.raises(ModelSpecError):
        refuse_key_as_model_id(ModelSpec("openrouter", "sk-or-whatever"), {})
    refuse_key_as_model_id(ModelSpec("openrouter", "vendor/model"), {"OPENROUTER_API_KEY": "x"})


def test_missing_key_is_a_clear_error() -> None:
    with pytest.raises(MissingApiKeyError, match="OPENROUTER_API_KEY"):
        openrouter_model("vendor/model", max_price=CEILING)


def test_assert_zdr_refuses_models_without_it() -> None:
    model = openrouter_model("vendor/model", max_price=CEILING, api_key=FAKE_KEY)
    model.extra_body = {"provider": {"zdr": False}}
    with pytest.raises(RuntimeError, match="zdr"):
        assert_zdr(model)


def _completion(tool_args: dict[str, object]) -> dict[str, object]:
    return {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 0,
        "model": "vendor/model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "ExtractionResult",
                                "arguments": json.dumps(tool_args),
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {
            "prompt_tokens": 900,
            "completion_tokens": 100,
            "total_tokens": 1000,
            "cost": 0.00042,
        },
    }


async def test_openrouter_request_demands_zdr_and_forces_the_tool_call() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "openrouter.ai"
        seen.append(json.loads(request.content))
        claim = {
            "first_line": 2,
            "last_line": 2,
            "quote": "fixed in 3.8.0",
            "text": "Fixed in 3.8.0.",
            "type": "version",
            "value": {"fixed": "3.8.0"},
        }
        return httpx.Response(200, json=_completion({"claims": [claim]}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    model = openrouter_model(
        "vendor/model",
        max_price=CEILING,
        api_key=FAKE_KEY,
        http_async_client=client,
        max_output_tokens=1234,
        providers_ignore=["SomeProvider"],
    )
    assert isinstance(model, ChatOpenAI)
    note = parse_note("a.md", "# A\nThe SDK is fixed in 3.8.0.\n")
    meter = CostMeter(0.5, CEILING, 1234)
    result = await extract_note(
        note, model=model, model_name="openrouter:vendor/model", meter=meter, control=RunControl()
    )
    body = seen[0]
    assert body["provider"] == {
        "require_parameters": True,
        "max_price": {"prompt": 0.3, "completion": 1.2},
        "ignore": ["SomeProvider"],
        "zdr": True,
        "data_collection": "deny",
    }
    assert body["usage"] == {"include": True}
    assert body["max_completion_tokens"] == 1234
    assert body["tool_choice"] == {"type": "function", "function": {"name": "ExtractionResult"}}
    assert [c["quote"] for c in result.claims] == ["fixed in 3.8.0"]
    assert [(c.cost_usd, c.cost_source, c.input_tokens) for c in result.calls] == [
        (0.00042, "reported", 900)
    ]


@pytest.mark.parametrize(
    ("usage", "source"),
    [
        (None, "assumed"),
        ({}, "assumed"),
        ({"prompt_tokens": 900}, "assumed"),
        ({"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}, "assumed"),
        ({"prompt_tokens": 900, "cost": float("nan")}, "assumed"),
        ({"prompt_tokens": 900, "cost": -5.0}, "assumed"),
        ({"prompt_tokens": 900, "completion_tokens": 100, "cost": -5.0}, "estimated"),
        ({"prompt_tokens": 900, "completion_tokens": 100}, "estimated"),
        ({"prompt_tokens": 900, "completion_tokens": 100, "cost": 0}, "reported"),
    ],
)
async def test_an_answer_that_does_not_say_what_it_cost_counts_as_its_reservation(
    usage: dict[str, object] | None, source: str
) -> None:
    answer = {**_completion({"claims": []}), "usage": usage}
    if usage is None:
        del answer["usage"]
    model = openrouter_model(
        "vendor/model",
        max_price=CEILING,
        api_key=FAKE_KEY,
        http_async_client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, content=json.dumps(answer).encode())
            )
        ),
    )
    meter = CostMeter(0.5, CEILING, 4096)
    note = parse_note("a.md", "# A\nThe SDK is fixed in 3.8.0.\n")
    result = await extract_note(
        note, model=model, model_name="m", meter=meter, control=RunControl()
    )
    [call] = result.calls
    assert call.cost_source == source
    most = 4096 * CEILING.output_per_mtok / 1e6  # plus the input
    exact = {"reported": 0.0, "estimated": (900 * 0.3 + 100 * 1.2) / 1e6}
    assert call.cost_usd > most if source == "assumed" else call.cost_usd == exact[source]
    assert meter.spent == call.cost_usd


async def _extract(
    answer: httpx.Response | type[httpx.TransportError],
    monkeypatch: pytest.MonkeyPatch,
    ledger: Path | None = None,
) -> tuple[NoteExtraction, CostMeter, int]:
    """One section against an endpoint that always answers (or fails) the same way."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(answer, httpx.Response):
            return httpx.Response(answer.status_code, json={"error": {"message": "no"}})
        raise answer("no answer", request=request)

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", no_wait)
    model = openrouter_model(
        "vendor/model",
        max_price=CEILING,
        api_key=FAKE_KEY,
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    meter = CostMeter(0.5, CEILING, 4096, ledger=ledger)
    note = parse_note("a.md", "# A\nThe SDK is fixed in 3.8.0.\n")
    result = await extract_note(
        note, model=model, model_name="m", meter=meter, control=RunControl()
    )
    return result, meter, len(requests)


@pytest.mark.parametrize("lost", [httpx.ReadTimeout, httpx.RemoteProtocolError])
async def test_every_request_without_an_answer_counts_as_spent(
    lost: type[httpx.TransportError], monkeypatch: pytest.MonkeyPatch
) -> None:
    result, meter, requests = await _extract(lost, monkeypatch)
    assert requests == 2  # the call and its one retry, each with its own reservation
    assert [call.cost_source for call in result.calls] == ["assumed"] * requests
    assert all(call.cost_usd > 4096 * 1.2 / 1e6 for call in result.calls)
    assert meter.spent == pytest.approx(sum(call.cost_usd for call in result.calls))
    assert len(result.errors) == 1


async def test_a_lost_request_is_on_file_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ledger = tmp_path / "calls.jsonl"
    await _extract(httpx.ReadTimeout, monkeypatch, ledger=ledger)
    count_open_calls(ledger)  # what the end of an interrupted run does
    assert len(read_ledger(ledger)) == 2


async def test_a_request_that_was_never_sent_costs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    result, meter, _ = await _extract(httpx.ConnectError, monkeypatch)
    assert len(result.errors) == 1
    assert (result.calls, meter.spent) == ((), 0.0)


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_an_error_answer_is_repeated_at_no_cost(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, meter, requests = await _extract(httpx.Response(status), monkeypatch)
    assert requests == 3
    assert (result.calls, meter.spent) == ((), 0.0)
    [error] = result.errors
    assert str(status) in error.message
    assert ("price ceiling" in error.message) == (status == 503)


async def test_refused_calls_leave_the_whole_budget_to_the_next_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", no_wait)
    answers = [httpx.Response(429) for _ in range(5 * 3)]
    answers.append(httpx.Response(200, json=_completion({"claims": []})))
    model = openrouter_model(
        "vendor/model",
        max_price=CEILING,
        api_key=FAKE_KEY,
        http_async_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: answers.pop(0))
        ),
    )
    note = parse_note("a.md", "".join(f"## S{n}\n\nFixed in 3.8.{n}.\n\n" for n in range(6)))
    meter = CostMeter(0.008, CEILING, 4096)  # room for one call at a time, not for two
    result = await extract_note(
        note, model=model, model_name="m", meter=meter, control=RunControl()
    )
    assert (len(result.errors), len(result.calls)) == (5, 1)
    assert result.stop_reason is None
    assert answers == []


async def test_the_reservation_covers_everything_the_request_sends() -> None:
    sent: list[dict[str, Any]] = []

    def lost(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        raise httpx.ReadTimeout("no answer", request=request)

    model = openrouter_model(
        "vendor/model",
        max_price=CEILING,
        api_key=FAKE_KEY,
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(lost)),
    )
    note = parse_note("a.md", "# A\nThe SDK is fixed in 3.8.0.\n")
    result = await extract_note(
        note,
        model=model,
        model_name="m",
        meter=CostMeter(0.5, CEILING, 4096),
        control=RunControl(),
    )
    # The prompt and the tool's schema are both billed as input: one token per three characters.
    chars = sum(len(message["content"]) for message in sent[0]["messages"])
    chars += len(json.dumps(sent[0]["tools"][0]))
    expected = tokens_cost(CEILING, math.ceil(chars / 3), 4096)
    assert result.calls[0].cost_usd == pytest.approx(expected, abs=1e-9)


async def test_a_timeout_reported_by_the_api_counts_as_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, _, requests = await _extract(httpx.Response(504), monkeypatch)
    assert requests == 2
    assert [call.cost_source for call in result.calls] == ["assumed"] * 2


def _in(seconds: float) -> str:
    """An HTTP date that many seconds from now."""
    return format_datetime(datetime.now(UTC) + timedelta(seconds=seconds), usegmt=True)


async def _waits(
    monkeypatch: pytest.MonkeyPatch,
    refusals: list[httpx.Response],
    *,
    control: RunControl | None = None,
    meter: CostMeter | None = None,
    while_waiting: Callable[[], Awaitable[None]] | None = None,
) -> tuple[list[float], NoteExtraction, RunControl]:
    """The waits of one section that is refused with these responses, then answered."""
    answers = [*refusals, httpx.Response(200, json=_completion({"claims": []}))]
    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)
        if while_waiting is not None:
            await while_waiting()

    monkeypatch.setattr("asyncio.sleep", wait)
    monkeypatch.setattr("random.random", lambda: 0.5)
    model = openrouter_model(
        "vendor/model",
        max_price=CEILING,
        api_key=FAKE_KEY,
        http_async_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: answers.pop(0))
        ),
    )
    control = control or RunControl()
    note = parse_note("a.md", "# A\nThe SDK is fixed in 3.8.0.\n")
    result = await extract_note(
        note,
        model=model,
        model_name="m",
        meter=meter or CostMeter(0.5, CEILING, 4096),
        control=control,
    )
    return waits, result, control


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize(
    ("header", "wait"),
    [
        ("8", 8.5),
        ("60", 60.5),
        ("86400", 60.5),
        ("inf", 60.5),
        ("1", 1.5),  # never shorter than without the header
        ("0", 1.5),
        ("-30", 1.5),
        ("nan", 1.5),
        ("soon", 1.5),
        ("", 1.5),
        pytest.param(_in(-3600), 1.5, id="an hour ago"),
        pytest.param(_in(86400), 60.5, id="tomorrow"),
        ("Wed, 21 Oct 2099 07:28:00 -0000", 1.5),  # names no time zone
        (None, 1.5),
    ],
)
async def test_retry_after_sets_the_wait_up_to_a_limit(
    header: str | None, wait: float, status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = httpx.Response(status, headers={} if header is None else {"Retry-After": header})
    waits, result, _ = await _waits(monkeypatch, [refusal])
    assert waits == [wait]
    assert result.errors == ()


async def test_retry_after_can_be_a_date(monkeypatch: pytest.MonkeyPatch) -> None:
    waits, _, _ = await _waits(monkeypatch, [httpx.Response(429, headers={"Retry-After": _in(30)})])
    assert waits == [pytest.approx(30, abs=1.6)]


async def test_without_retry_after_the_waits_stay_short(monkeypatch: pytest.MonkeyPatch) -> None:
    waits, result, _ = await _waits(monkeypatch, [httpx.Response(429), httpx.Response(500)])
    assert waits == [1.5, 2.5]
    assert result.errors == ()


async def test_a_402_is_only_repeated_when_it_names_a_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    held = httpx.Response(402, headers={"Retry-After": "5"})
    waits, result, control = await _waits(monkeypatch, [held])
    assert (waits, result.errors, control.stop_reason) == ([5.5], (), None)
    waits, _, control = await _waits(monkeypatch, [httpx.Response(402)])
    assert (waits, control.stop_reason) == ([], "model_setup")


async def test_a_run_without_any_answer_stops_following_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusals = [httpx.Response(429, headers={"Retry-After": "60"})]
    shut_out = RunControl(last_answer=time.monotonic() - 301)
    waits, _, control = await _waits(monkeypatch, refusals, control=shut_out)
    assert waits == [1.5]
    waits, _, _ = await _waits(monkeypatch, refusals, control=control)  # it was answered again
    assert waits == [60.5]


async def test_the_reservation_is_held_while_waiting_and_then_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meter = CostMeter(0.008, CEILING, 4096)  # room for one call, not for two

    async def another_call() -> None:
        with pytest.raises(CostCapReachedError):
            await meter.reserve(1)

    refusals = [httpx.Response(429, headers={"Retry-After": "9"})] * 2
    waits, result, _ = await _waits(monkeypatch, refusals, meter=meter, while_waiting=another_call)
    assert (len(waits), len(result.calls)) == (2, 1)
    assert meter.spent == 0.00042
    assert await meter.reserve(1) > 0


async def test_ctrl_c_while_waiting_after_a_refusal_counts_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    files: list[list[str]] = []  # an assert inside the wait would look like a failed call

    async def look() -> None:
        files.append(os.listdir(tmp_path))

    meter = CostMeter(0.5, CEILING, 4096, ledger=tmp_path / "calls.jsonl")
    await _waits(monkeypatch, [httpx.Response(429)] * 2, meter=meter, while_waiting=look)
    assert files == [[], []]
    assert os.listdir(tmp_path) == ["calls.jsonl"]
