"""Output writers: text from the model never renders as Markdown (spec, Inputs and outputs)."""

from __future__ import annotations

from nuthatch.claims.schema import RejectedClaim, SkippedClaim
from nuthatch.pack.writers import RunInfo, RunResult, report_data, summary_markdown

INFO = RunInfo(
    run_id="20990101T000000Z-000000",
    tool="nuthatch 0.1.0",
    started_at="2099-01-01T00:00:00+00:00",
    checked_on="2099-01-01",
    notes_dir="notes",
    model="fake:fixtures",
    max_cost_usd=0.5,
    settings_digest="0" * 64,
    config_digest="1" * 64,
)
HOSTILE_TYPE = "severity\n## Injected heading\n"


def test_a_hostile_rejected_type_never_renders_as_markdown() -> None:
    rejected = RejectedClaim(note_path="a.md", type=HOSTILE_TYPE, reason="unknown_type", quote="x")
    result = RunResult(rejected=[rejected])
    summary = summary_markdown(INFO, result)
    # The newline in the type is escaped, so no line of the summary is the injected heading.
    assert not any(line.startswith("## Injected heading") for line in summary.splitlines())
    # Escaped, capped and inside a code span, like every other string from the model.
    assert "- `severity\\n## Injected heading\\n` / unknown_type: 1" in summary
    data = report_data(INFO, result)
    assert data["rejected"] == [
        {
            "note_path": "a.md",
            "lines": None,
            "quote": "x",
            "type": "severity\\n## Injected heading\\n",
            "reason": "unknown_type",
            "detail": "",
        }
    ]


def test_a_hostile_skipped_type_never_renders_as_markdown() -> None:
    skipped = SkippedClaim(note_path="a.md", section=0, type=HOSTILE_TYPE)
    summary = summary_markdown(INFO, RunResult(skipped=[skipped]))
    assert not any(line.startswith("## Injected heading") for line in summary.splitlines())
    assert "- `severity\\n## Injected heading\\n`: 1" in summary


def test_rejections_are_grouped_by_type_and_reason_with_every_row() -> None:
    result = RunResult(
        rejected=[
            RejectedClaim(
                note_path="a.md", lines=(2, 2), quote="first|quote", reason="quote_not_found"
            ),
            RejectedClaim(
                note_path="b.md", lines=(3, 3), quote="second need", reason="quote_not_found"
            ),
        ],
        skipped=[SkippedClaim(note_path="a.md", section=0, type="prose", lines=(4, 4))],
    )
    summary = summary_markdown(INFO, result)
    assert "- `unknown` / quote_not_found: 2" in summary
    assert "  - `a.md:2`: `first\\x7cquote`" in summary
    assert "  - `b.md:3`: `second need`" in summary
    assert "- `prose`: 1" in summary


def test_skipped_claims_are_counted_by_type_in_the_report() -> None:
    result = RunResult(
        skipped=[
            SkippedClaim(note_path="a.md", section=0, type="prose", lines=(4, 4)),
            SkippedClaim(note_path="a.md", section=1, type="prose", lines=(6, 6)),
            SkippedClaim(note_path="b.md", section=0, type="decision", lines=None),
        ]
    )
    data = report_data(INFO, result)
    counts = data["counts"]
    assert isinstance(counts, dict)
    assert counts["skipped"] == 3
    assert counts["skipped_by_type"] == {"decision": 1, "prose": 2}
    assert data["skipped"] == [
        {"note_path": "a.md", "section": 0, "type": "prose", "lines": [4, 4]},
        {"note_path": "a.md", "section": 1, "type": "prose", "lines": [6, 6]},
        {"note_path": "b.md", "section": 0, "type": "decision", "lines": None},
    ]
