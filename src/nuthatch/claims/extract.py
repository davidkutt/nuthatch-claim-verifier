"""Claim extraction: one structured-output call per note section, then the code checks.

The model gets the extraction schema as a forced tool call. Each claim in the reply is validated
on its own (``claims.check``), so one bad claim never costs the rest of its section. A claim of a
type the research flow leaves out (``scope_payout``, ``prose``, ``decision``) is dropped before the
checks and counted as skipped, never rejected. Notes marked ``decision: awaiting-david`` yield one
``decision`` claim per section without a model call.

A section whose answer holds no structured result is retried once. If the second answer fails too,
the section is an error that records the finish reason the API reported when it is a plain token
(``length``, ``content_filter``); provider text never reaches the report. A request without any
answer (timeout, lost connection) is also repeated once, and its reservation counts as spent.
A request turned away unbilled (rate limit, server error) is repeated up to twice, after the wait
OpenRouter asks for in ``Retry-After`` or a short one.

The cost cap is checked before every call. Once it is reached, or the model endpoint refuses the
run's settings (missing key, no credit, no endpoint with zero data retention), the remaining
sections of every note are skipped and listed as not reached.
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ConfigDict

from nuthatch.claims.check import check_claim
from nuthatch.claims.prompt import build_messages, prompt_chars
from nuthatch.claims.schema import (
    SKIPPED_TYPES,
    Claim,
    ExtractionResult,
    RejectedClaim,
    SkippedClaim,
    claim_from_dict,
)
from nuthatch.cost import (
    CHARS_PER_TOKEN_ESTIMATE,
    CallRecord,
    CostCapReachedError,
    CostMeter,
    tokens_cost,
)
from nuthatch.evidence.http import retry_after
from nuthatch.llm import EXTRACTION_TOOL
from nuthatch.notes.loader import Note, Section

StopReason = Literal["cost_cap", "model_setup"]

MAX_ATTEMPTS = 2
"""One call per section, plus one retry when no answer or no structured result comes back."""
UNBILLED_ATTEMPTS = 3
"""Requests for one call while OpenRouter answers with a rate limit or a server error."""
MAX_RETRY_AFTER_S = 60.0
"""The longest wait ``Retry-After`` gets. Not in ``defaults.toml``: a new setting there changes the
settings digest, and no interrupted run could be resumed."""
PATIENCE_S = 300.0
"""How long ``Retry-After`` is followed without a single answer, so a run with no way in ends."""
_FINISH_REASON = re.compile(r"[a-z_]+")
"""A finish reason worth reporting: ``length``, ``content_filter``; never provider text."""

_FATAL_STATUS = {
    401: "OpenRouter rejected the API key (401)",
    402: "OpenRouter reports insufficient credit (402)",
    403: "OpenRouter refused the request (403)",
    404: (
        "no OpenRouter endpoint satisfies the run's settings: zero data retention, forced tool "
        "calls, provider pins and the price ceiling ([model.prices] in src/nuthatch/defaults.toml) "
        "(404)"
    ),
}
_NO_PROVIDER = "no provider within the run's settings, price ceiling included, or all overloaded"
"""What a 503 means (OpenRouter's error docs); it can pass, so it doesn't end the run."""
_TIMEOUT_STATUS = frozenset({408, 504, 524})
_NOT_SENT = frozenset({"ConnectError", "ConnectTimeout"})
"""httpx (or httpx2) errors that mean the connection was never made."""
_TOOL_CHARS = len(json.dumps(convert_to_openai_tool(ExtractionResult)))
"""The tool's schema goes out with every prompt and is billed as input."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SectionError(_Strict):
    note_path: str
    section: int
    message: str


class NoteExtraction(_Strict):
    note_path: str
    claims: tuple[dict[str, object], ...] = ()
    """Checked claims as JSON-ready dicts, ``claim_id`` still empty."""
    rejected: tuple[RejectedClaim, ...] = ()
    skipped: tuple[SkippedClaim, ...] = ()
    calls: tuple[CallRecord, ...] = ()
    errors: tuple[SectionError, ...] = ()
    sections_not_reached: tuple[int, ...] = ()
    stop_reason: StopReason | None = None
    """Why sections were not reached: the cost cap or a model setup error."""
    stop_message: str = ""


@dataclass
class RunControl:
    """Shared between the notes of one run: why extraction stopped, if it did."""

    stop_reason: StopReason | None = None
    stop_message: str = ""
    last_answer: float = field(default_factory=time.monotonic)
    """When the model last answered (monotonic clock); the run's start before the first answer."""

    def stop(self, reason: StopReason, message: str) -> None:
        if self.stop_reason is None:
            self.stop_reason, self.stop_message = reason, message


def decision_claims(note: Note) -> list[Claim]:
    """One ``decision`` claim per section of a note that waits for David's decision."""
    claims: list[Claim] = []
    for section in note.sections:
        for number in range(section.first_line, section.last_line + 1):
            line = note.lines[number - 1].strip()
            if line:
                label = section.heading or line
                claims.append(
                    claim_from_dict(
                        {
                            "claim_id": "",
                            "note_path": note.path,
                            "lines": (number, number),
                            "quote": line,
                            "text": f"Awaiting David's decision: {label}",
                            "type": "decision",
                        }
                    )
                )
                break
    return claims


def _usage(reply: AIMessage) -> tuple[int, int, float | None]:
    usage = reply.usage_metadata or {}
    token_usage: object = reply.response_metadata.get("token_usage")
    cost: object = (
        cast("Mapping[str, object]", token_usage).get("cost")
        if isinstance(token_usage, Mapping)
        else None
    )
    # A negative or NaN cost would lower the total or switch the cap off: as good as no cost.
    usable = isinstance(cost, int | float) and not isinstance(cost, bool) and 0 <= cost < math.inf
    reported = float(cast("float", cost)) if usable else None
    return int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)), reported


def _raw_claims(reply: AIMessage | None) -> list[object] | None:
    if reply is None:
        return None
    for call in reply.tool_calls:
        if call["name"] == EXTRACTION_TOOL:
            claims: object = call["args"].get("claims", [])
            return cast("list[object]", claims) if isinstance(claims, list) else None
    return None


def _skipped(raw: object, note: Note, section: Section) -> SkippedClaim | None:
    """A claim of a type the research flow leaves out, or ``None`` to let the checks decide."""
    if not isinstance(raw, Mapping):
        return None
    data = cast("Mapping[str, object]", raw)
    claim_type = data.get("type")
    if claim_type not in SKIPPED_TYPES:
        return None  # an unknown type still goes through the checks and is rejected there
    first, last = data.get("first_line"), data.get("last_line")
    lines = (first, last) if isinstance(first, int) and isinstance(last, int) else None
    return SkippedClaim(
        note_path=note.path, section=section.index, type=str(claim_type), lines=lines
    )


def _no_structured_result(reply: AIMessage | None) -> str:
    """The section error for an answer without the tool call, with its finish reason if usable."""
    reason = reply.response_metadata.get("finish_reason") if reply is not None else None
    if isinstance(reason, str) and _FINISH_REASON.fullmatch(reason):
        return f"the model returned no structured result (finish reason: {reason})"
    return "the model returned no structured result"


def _retry_after_s(exc: BaseException) -> float:
    """The wait OpenRouter asks for in ``Retry-After``; 0 without the header or a usable value."""
    headers: object = getattr(getattr(exc, "response", None), "headers", None)
    if not isinstance(headers, Mapping):
        return 0.0
    value = cast("Mapping[str, str]", headers).get("retry-after")
    return retry_after(value, unreadable=0.0) or 0.0


def _is_unbilled(exc: BaseException) -> bool:
    """A rate limit or server error: OpenRouter doesn't bill it, one reservation covers retries.

    A 402 that names a wait is one too: other calls hold the credit for the moment.
    """
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int) or status in _TIMEOUT_STATUS:
        return False
    return status == 429 or status >= 500 or (status == 402 and _retry_after_s(exc) > 0)


def _was_sent(exc: BaseException | None) -> bool:
    """Whether the request may have reached OpenRouter; the clients wrap the httpx error."""
    while exc is not None:
        if type(exc).__name__ in _NOT_SENT:
            return False
        exc = exc.__cause__
    return True


async def _call(
    model: BaseChatModel,
    note: Note,
    section: Section,
    *,
    meter: CostMeter,
    unanswered: CallRecord,
    control: RunControl,
) -> AIMessage:
    """One answer; a request OpenRouter turned away unbilled is repeated after a wait.

    The wait is 1 second, then 2, or what ``Retry-After`` asks for if that is longer. A random part
    keeps the calls of a run from coming back all at once.
    """
    bound = model.bind_tools([ExtractionResult], tool_choice=EXTRACTION_TOOL)
    messages = build_messages(note, section)
    repeats = 0
    while True:
        meter.sent(unanswered)
        try:
            reply = await bound.ainvoke(messages)
        except Exception as exc:
            if not _is_unbilled(exc):
                raise
            meter.answered(unanswered)
            if repeats + 1 == UNBILLED_ATTEMPTS:
                raise
            wait = 2.0**repeats
            if time.monotonic() - control.last_answer < PATIENCE_S:
                wait = max(wait, min(_retry_after_s(exc), MAX_RETRY_AFTER_S))
        else:
            control.last_answer = time.monotonic()
            return reply
        await asyncio.sleep(wait + random.random())  # noqa: S311 - jitter, not a secret
        repeats += 1


@dataclass(frozen=True)
class _Attempt:
    """One model call for one section: its reply and record, or why there is no reply to use."""

    reply: AIMessage | None = None
    record: CallRecord | None = None
    error: SectionError | None = None
    lost: bool = False
    """The request got no usable answer (timeout, lost connection): worth one more call."""
    stopped: bool = False
    """The cost cap or a model setup error ended the run's extraction before this call."""


async def _call_once(
    note: Note,
    section: Section,
    *,
    model: BaseChatModel,
    model_name: str,
    meter: CostMeter,
    control: RunControl,
) -> _Attempt:
    chars = prompt_chars(build_messages(note, section)) + _TOOL_CHARS
    try:
        reserved = await meter.reserve(chars)
    except CostCapReachedError as exc:
        control.stop("cost_cap", str(exc))
        return _Attempt(stopped=True)
    unanswered = CallRecord(
        note_path=note.path,
        section=section.index,
        model=model_name,
        input_tokens=0,
        output_tokens=0,
        cost_usd=reserved,
        cost_source="assumed",
        latency_s=0.0,
    )
    started = time.perf_counter()
    try:
        reply = await _call(
            model, note, section, meter=meter, unanswered=unanswered, control=control
        )
    except Exception as exc:  # one failing call must not end the run
        status = getattr(exc, "status_code", None)
        lost = not isinstance(status, int) or status in _TIMEOUT_STATUS
        record = None
        if lost and _was_sent(exc):
            latency_s = round(time.perf_counter() - started, 4)
            record = unanswered.model_copy(update={"latency_s": latency_s})
        meter.settle(reserved, record)
        meter.answered(unanswered)
        if isinstance(status, int) and status in _FATAL_STATUS:
            control.stop("model_setup", _FATAL_STATUS[status])
            return _Attempt(stopped=True)
        where = f" ({status})" if isinstance(status, int) else ""
        if status == 503:
            where = f" (503: {_NO_PROVIDER})"
        return _Attempt(
            record=record,
            lost=lost,
            error=SectionError(
                note_path=note.path,
                section=section.index,
                message=f"model call failed: {type(exc).__name__}{where}",
            ),
        )
    input_tokens, output_tokens, reported = _usage(reply)
    if input_tokens <= 0:
        input_tokens = -(-chars // CHARS_PER_TOKEN_ESTIMATE)
    if reported is not None:
        cost, source = reported, "reported"
    elif output_tokens > 0:
        cost, source = tokens_cost(meter.price, input_tokens, output_tokens), "estimated"
    else:  # no usage: what the answer cost is unknown, so it cost what was reserved
        cost, source = reserved, "assumed"
    record = CallRecord(
        note_path=note.path,
        section=section.index,
        model=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost,
        cost_source=source,
        latency_s=round(time.perf_counter() - started, 4),
    )
    meter.settle(reserved, record)
    meter.answered(unanswered)
    return _Attempt(reply=reply, record=record)


async def extract_note(
    note: Note,
    *,
    model: BaseChatModel,
    model_name: str,
    meter: CostMeter,
    control: RunControl,
) -> NoteExtraction:
    if note.awaiting_decision:
        claims = [claim.model_dump(mode="json") for claim in decision_claims(note)]
        return NoteExtraction(note_path=note.path, claims=tuple(claims))
    claims: list[dict[str, object]] = []
    rejected: list[RejectedClaim] = []
    skipped: list[SkippedClaim] = []
    calls: list[CallRecord] = []
    errors: list[SectionError] = []
    not_reached: list[int] = []
    for section in note.sections:
        if control.stop_reason is not None:
            not_reached.append(section.index)
            continue
        attempt = _Attempt()
        for _attempt_number in range(MAX_ATTEMPTS):
            attempt = await _call_once(
                note, section, model=model, model_name=model_name, meter=meter, control=control
            )
            if attempt.record is not None:
                calls.append(attempt.record)
            if attempt.stopped or (attempt.error is not None and not attempt.lost):
                break
            if _raw_claims(attempt.reply) is not None:
                break
        if attempt.stopped:
            not_reached.append(section.index)
            continue
        if attempt.error is not None:
            errors.append(attempt.error)
            continue
        raw = _raw_claims(attempt.reply)
        if raw is None:
            errors.append(
                SectionError(
                    note_path=note.path,
                    section=section.index,
                    message=_no_structured_result(attempt.reply),
                )
            )
            continue
        for item in raw:
            left_out = _skipped(item, note, section)
            if left_out is not None:
                skipped.append(left_out)
                continue
            checked = check_claim(item, note)
            if isinstance(checked, RejectedClaim):
                rejected.append(checked)
            else:
                claims.append(checked.model_dump(mode="json"))
    return NoteExtraction(
        note_path=note.path,
        claims=tuple(claims),
        rejected=tuple(rejected),
        skipped=tuple(skipped),
        calls=tuple(calls),
        errors=tuple(errors),
        sections_not_reached=tuple(not_reached),
        stop_reason=control.stop_reason if not_reached else None,
        stop_message=control.stop_message if not_reached else "",
    )


def _sort_key(claim: Mapping[str, object], order: Mapping[str, int]) -> tuple[object, ...]:
    lines = cast("Sequence[int]", claim["lines"])
    return (
        order.get(str(claim["note_path"]), len(order)),
        lines[0],
        lines[1],
        str(claim["type"]),
        str(claim["quote"]),
        str(claim["text"]),
    )


def assign_claim_ids(
    extractions: Sequence[NoteExtraction], note_order: Sequence[str]
) -> list[Claim]:
    """Number all kept claims ``c-0001``... in note order, then by line; drop exact repeats."""
    order = {path: index for index, path in enumerate(note_order)}
    unique: dict[str, Mapping[str, object]] = {}
    for extraction in extractions:
        for claim in extraction.claims:
            key = repr(sorted((k, repr(v)) for k, v in claim.items() if k != "claim_id"))
            unique.setdefault(key, claim)
    ordered = sorted(unique.values(), key=lambda claim: _sort_key(claim, order))
    return [
        claim_from_dict({**claim, "claim_id": f"c-{index:04d}"})
        for index, claim in enumerate(ordered, start=1)
    ]
