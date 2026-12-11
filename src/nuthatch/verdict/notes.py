"""Note verdicts (spec, Note verdicts; ADR 0003 decision 1; V1.1 brief, deliverable 3).

After ``collect`` every selected note gets one of three verdicts:

- ``verified``: at least one hard fact of the note was decided and every decided hard fact is
  ``verified``, and no claim of the note blocks. Decided means ``verified`` or ``contradicted``;
  an ``unclear`` claim is not decided, so a note whose hard facts all named no advisory has
  ``hard_facts`` 0.
- ``not_verified``: a claim is ``contradicted``, or ``unclear`` for a reason other than
  ``not_checked``. Only a fully checked note can be ``not_verified``.
- ``no_verdict``: the note failed to parse, waits for David's decision, had a failed section, was
  not reached before the run stopped, or has no decided hard fact. ``reason`` says which.

``no_verdict`` beats ``not_verified`` whenever a reason applies, with the reason precedence
``parse_error``, ``decision_note``, ``extraction_failed``, ``not_reached``, ``no_hard_fact``
(ADR 0004). The blocking claims stay in ``blocking`` either way, because ``report.json`` and
``summary.md`` report them as before.

Whatever its type, a claim blocks when it is ``contradicted`` or ``unclear`` for a reason other than
``not_checked``; ``new_finding`` entries never do. Prose, ``scope_payout`` and model-returned
``decision`` claims are skipped before the checks, and a decision note's own entries are
``unclear`` / ``not_checked``, so in V1.1 none of them blocks. A rejected or skipped claim never
reaches this module. This module is pure: it reads no clock and no
file. ``entries`` come in claim order and are grouped by note; a note nobody selected produces no
verdict, and a parse error produces one after the parsed notes, in the order it was reported.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from nuthatch.claims.extract import SectionError
from nuthatch.claims.schema import HARD_FACT_TYPES
from nuthatch.notes.loader import Note, NoteParseError
from nuthatch.verdict.entry import STATUSES, PackEntry, Reason, Status

Verdict = Literal["verified", "not_verified", "no_verdict"]
VERDICTS: tuple[Verdict, ...] = ("verified", "not_verified", "no_verdict")
VerdictReason = Literal[
    "parse_error", "decision_note", "extraction_failed", "not_reached", "no_hard_fact"
]
VERDICT_REASONS: tuple[VerdictReason, ...] = (
    "parse_error",
    "decision_note",
    "extraction_failed",
    "not_reached",
    "no_hard_fact",
)
"""The reason precedence: the first one that applies names why a note has no verdict."""
DECIDED: tuple[Status, ...] = ("verified", "contradicted")


class BlockingClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: str
    status: Status
    reason: Reason | None = None


class NoteVerdictEntry(BaseModel):
    """One line of ``verdicts.json``; the research workflow reads ``verdict`` first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    note_path: str
    verdict: Verdict
    status_before: str | None = None
    hard_facts: int = 0
    counts: dict[str, int] = Field(default_factory=dict[str, int])
    blocking: tuple[BlockingClaim, ...] = ()
    reason: VerdictReason | None = None


def _blocks(entry: PackEntry) -> bool:
    """Whether an entry stands against the note: ``not_checked`` and ``new_finding`` never do."""
    if entry.status == "contradicted":
        return True
    return entry.status == "unclear" and entry.reason != "not_checked"


def _decide(
    *,
    awaiting_decision: bool,
    failed: bool,
    not_reached: bool,
    blocking: Sequence[BlockingClaim],
    hard_facts: int,
) -> tuple[Verdict, VerdictReason | None]:
    if awaiting_decision:
        return "no_verdict", "decision_note"
    if failed:
        return "no_verdict", "extraction_failed"
    if not_reached:
        return "no_verdict", "not_reached"
    if blocking:
        return "not_verified", None
    if hard_facts == 0:
        return "no_verdict", "no_hard_fact"
    return "verified", None


def _verdict(
    note: Note,
    entries: Sequence[PackEntry],
    *,
    failed: bool,
    not_reached: bool,
) -> NoteVerdictEntry:
    by_status = Counter(entry.status for entry in entries)
    hard_facts = sum(
        1 for entry in entries if entry.type in HARD_FACT_TYPES and entry.status in DECIDED
    )
    blocking = tuple(
        BlockingClaim(claim_id=entry.claim_id, status=entry.status, reason=entry.reason)
        for entry in entries
        if _blocks(entry)
    )
    verdict, reason = _decide(
        awaiting_decision=note.awaiting_decision,
        failed=failed,
        not_reached=not_reached,
        blocking=blocking,
        hard_facts=hard_facts,
    )
    return NoteVerdictEntry(
        note_path=note.path,
        verdict=verdict,
        status_before=note.frontmatter.status,
        hard_facts=hard_facts,
        counts={status: by_status.get(status, 0) for status in STATUSES},
        blocking=blocking,
        reason=reason,
    )


def note_verdicts(
    notes: Sequence[Note],
    *,
    entries: Sequence[PackEntry] = (),
    parse_errors: Sequence[NoteParseError] = (),
    section_errors: Sequence[SectionError] = (),
    not_reached: Mapping[str, Sequence[int]] | None = None,
) -> tuple[NoteVerdictEntry, ...]:
    """One verdict per parsed note in note order, then one per parse error.

    ``not_reached`` maps a note path to its sections the run didn't reach (an empty sequence or a
    missing key means the note was fully reached).
    """
    by_note: dict[str, list[PackEntry]] = {}
    for entry in entries:
        by_note.setdefault(entry.note_path, []).append(entry)
    failed = {error.note_path for error in section_errors}
    unreached = {path for path, sections in (not_reached or {}).items() if sections}
    verdicts = [
        _verdict(
            note,
            by_note.get(note.path, []),
            failed=note.path in failed,
            not_reached=note.path in unreached,
        )
        for note in notes
    ]
    verdicts += [
        NoteVerdictEntry(
            note_path=error.path,
            verdict="no_verdict",
            counts=dict.fromkeys(STATUSES, 0),
            reason="parse_error",
        )
        for error in parse_errors
    ]
    return tuple(verdicts)
