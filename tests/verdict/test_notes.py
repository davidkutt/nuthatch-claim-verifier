"""Note verdicts (spec, Note verdicts; ADR 0003 decision 1; V1.1 brief, deliverable 3)."""

from __future__ import annotations

import pytest

from nuthatch.claims.extract import SectionError
from nuthatch.notes.loader import Note, NoteParseError, parse_note
from nuthatch.verdict.entry import PackEntry, Reason, Status
from nuthatch.verdict.notes import note_verdicts


def note(
    path: str = "a.md",
    *,
    status: str | None = "unverified",
    decision: str | None = None,
) -> Note:
    head = "---\n" + (f"status: {status}\n" if status else "")
    head += f"decision: {decision}\n" if decision else ""
    return parse_note(path, head + "---\n# A\nPackage quillmoss-sdk is fixed in 3.8.0.\n")


def row(
    status: Status,
    *,
    claim_id: str = "c-0001",
    note_path: str = "a.md",
    type: str = "version",
    reason: Reason | None = None,
) -> PackEntry:
    return PackEntry(
        claim_id=claim_id,
        status=status,
        reason=reason,
        note_path=note_path,
        lines=(2, 2),
        claim="quillmoss-sdk is fixed in 3.8.0.",
        type=type,
        checked_on="2099-02-01",
    )


def failed(note_path: str = "a.md") -> SectionError:
    return SectionError(note_path=note_path, section=1, message="model call failed: TimeoutError")


def test_decided_hard_facts_all_verified_are_a_verified_note() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[
            row("verified", claim_id="c-0001", type="version"),
            row("verified", claim_id="c-0002", type="severity"),
            row("unclear", claim_id="c-0003", type="prose", reason="not_checked"),
            row("unclear", claim_id="c-0004", type="product", reason="not_checked"),
        ],
    )
    assert verdict.verdict == "verified"
    assert verdict.reason is None
    assert verdict.blocking == ()
    assert verdict.hard_facts == 2  # prose and not_checked claims are not decided
    assert verdict.status_before == "unverified"
    assert verdict.counts == {"verified": 2, "contradicted": 0, "new_finding": 0, "unclear": 2}


def test_one_contradicted_claim_makes_the_note_not_verified() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[
            row("verified", claim_id="c-0001", type="version"),
            row("contradicted", claim_id="c-0002", type="severity"),
        ],
    )
    assert verdict.verdict == "not_verified"
    assert verdict.reason is None
    assert [(b.claim_id, b.status, b.reason) for b in verdict.blocking] == [
        ("c-0002", "contradicted", None)
    ]
    assert verdict.hard_facts == 2  # a contradicted hard fact is decided too


@pytest.mark.parametrize("reason", ["unreachable", "secondary_only", "ambiguous", "no_source"])
def test_an_unclear_claim_that_is_not_not_checked_makes_the_note_not_verified(
    reason: Reason,
) -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[
            row("verified", claim_id="c-0001", type="version"),
            row("unclear", claim_id="c-0002", type="severity", reason=reason),
        ],
    )
    assert verdict.verdict == "not_verified"
    assert [(b.claim_id, b.status, b.reason) for b in verdict.blocking] == [
        ("c-0002", "unclear", reason)
    ]
    assert verdict.hard_facts == 1


def test_only_prose_and_not_checked_claims_give_no_verdict() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[
            row("unclear", claim_id="c-0001", type="prose", reason="not_checked"),
            row("unclear", claim_id="c-0002", type="version", reason="not_checked"),
        ],
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "no_hard_fact")
    assert verdict.hard_facts == 0
    assert verdict.blocking == ()


def test_a_note_whose_only_hard_fact_is_not_checked_has_no_verdict() -> None:
    [verdict] = note_verdicts(
        [note()], entries=[row("unclear", claim_id="c-0001", reason="not_checked")]
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "no_hard_fact")
    assert verdict.hard_facts == 0
    assert verdict.counts["unclear"] == 1


def test_new_findings_never_block() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[
            row("verified", claim_id="c-0001", type="version"),
            row("new_finding", claim_id="c-0001-n1", type="version"),
            row("new_finding", claim_id="n-0001", type="advisory"),
        ],
    )
    assert (verdict.verdict, verdict.blocking) == ("verified", ())
    assert verdict.hard_facts == 1
    assert verdict.counts["new_finding"] == 2


def test_skipped_rejected_and_new_finding_claims_leave_no_decided_fact() -> None:
    # A skipped or rejected claim produces no entry at all; an n-NNNN finding is not a hard fact.
    [verdict] = note_verdicts(
        [note()], entries=[row("new_finding", claim_id="n-0001", type="advisory")]
    )
    assert (verdict.verdict, verdict.reason, verdict.hard_facts) == (
        "no_verdict",
        "no_hard_fact",
        0,
    )


def test_a_decision_note_gets_a_no_verdict_and_keeps_its_entries() -> None:
    [verdict] = note_verdicts(
        [note(decision="awaiting-david")],
        entries=[
            row("unclear", claim_id="c-0001", type="decision", reason="not_checked"),
            row("verified", claim_id="c-0002", type="version"),
        ],
        section_errors=[failed()],
        not_reached={"a.md": [2]},
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "decision_note")
    assert verdict.blocking == ()
    # Every entry stays in the counts; the verified version claim is still a decided hard fact.
    assert verdict.counts == {"verified": 1, "contradicted": 0, "new_finding": 0, "unclear": 1}
    assert verdict.hard_facts == 1


def test_a_parse_error_is_a_no_verdict_for_that_path() -> None:
    [verdict] = note_verdicts(
        [], parse_errors=[NoteParseError(path="broken.md", message="frontmatter never closed")]
    )
    assert verdict.note_path == "broken.md"
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "parse_error")
    assert verdict.status_before is None
    assert (verdict.hard_facts, verdict.blocking) == (0, ())
    assert verdict.counts == {"verified": 0, "contradicted": 0, "new_finding": 0, "unclear": 0}


def test_a_failed_section_beats_a_verified_note() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[row("verified", claim_id="c-0001")],
        section_errors=[failed()],
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "extraction_failed")


def test_a_failed_section_beats_a_contradiction() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[row("contradicted", claim_id="c-0001")],
        section_errors=[failed()],
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "extraction_failed")
    assert [b.claim_id for b in verdict.blocking] == ["c-0001"]  # the claim stays reported


def test_a_note_the_run_did_not_reach_is_a_no_verdict() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[row("verified", claim_id="c-0001")],
        not_reached={"a.md": [1, 2]},
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "not_reached")


def test_a_note_not_reached_beats_a_contradiction() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[row("contradicted", claim_id="c-0001")],
        not_reached={"a.md": [2]},
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "not_reached")
    assert [b.claim_id for b in verdict.blocking] == ["c-0001"]


def test_a_failed_section_beats_a_section_not_reached() -> None:
    [verdict] = note_verdicts(
        [note()],
        entries=[row("verified", claim_id="c-0001")],
        section_errors=[failed()],
        not_reached={"a.md": [2]},
    )
    assert (verdict.verdict, verdict.reason) == ("no_verdict", "extraction_failed")


def test_entries_come_in_note_order_with_their_status_before() -> None:
    verdicts = note_verdicts(
        [note("b.md", status=None), note("a.md", status="verified")],
        entries=[
            row("verified", claim_id="c-0002", note_path="a.md"),
            row("verified", claim_id="c-0001", note_path="b.md"),
            row("contradicted", claim_id="c-0003", note_path="elsewhere.md"),
        ],
        parse_errors=[NoteParseError(path="broken.md", message="not UTF-8 (byte 3)")],
    )
    assert [v.note_path for v in verdicts] == ["b.md", "a.md", "broken.md"]
    assert [v.status_before for v in verdicts] == [None, "verified", None]
    assert [v.verdict for v in verdicts] == ["verified", "verified", "no_verdict"]
    assert [v.counts["verified"] for v in verdicts] == [1, 1, 0]
