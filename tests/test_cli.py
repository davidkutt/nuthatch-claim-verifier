"""End-to-end runs of ``nuthatch run`` on the synthetic fixtures (V1 brief, acceptance checks)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from gitnotes import GitNotes, git
from golden import DEFAULT_EXPECTED, compare, find_run
from langchain_core.messages import BaseMessage

from nuthatch import cli
from nuthatch.claims.prompt import unescape_attr
from nuthatch.claims.schema import SKIPPED_TYPES
from nuthatch.config import Price, load_config
from nuthatch.cost import read_ledger
from nuthatch.evidence.http import GuardedTransport, ResponseStore
from nuthatch.llm import FixtureChatModel, ModelSpec
from nuthatch.pack.writers import RunInfo, RunResult, write_run_record

ROOT = Path(__file__).resolve().parents[1]
NOTES = ROOT / "fixtures" / "notes"
SOURCES = ROOT / "fixtures" / "http"
SELF_TEST_CALLS = 13
"""Model calls a full self-test makes: one per section of the notes that need extraction."""
OPENROUTER_KEY = "sk-or-v1-LEAKTEST-0a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b"
GITHUB_TOKEN = "github_pat_LEAKTEST_9z8y7x6w5v4u3t2s1r0q9p8o7n6m5l4k3j2i1h"


@pytest.fixture(autouse=True)
def _repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """Golden files record relative paths, as CI passes them."""
    monkeypatch.chdir(ROOT)


def run(out: Path, *extra: str, model: str = "fake:fixtures", sources: bool = True) -> int:
    args = ["run", "--notes", "fixtures/notes", "--model", model, "--out", str(out), *extra]
    if sources:
        args += ["--sources", "fixtures/http"]
    return cli.main(args)


def pack(run_dir: Path) -> list[dict[str, Any]]:
    return yaml.safe_load((run_dir / "pack.yaml").read_text(encoding="utf-8"))


def report(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "report.json").read_text(encoding="utf-8"))


def verdicts(run_dir: Path) -> list[dict[str, Any]]:
    return json.loads((run_dir / "verdicts.json").read_text(encoding="utf-8"))


def fixture_claims(*, injected: bool = False) -> list[dict[str, Any]]:
    """The claims the fake models answer with: the claim files, plus the injected ones."""
    paths = list(NOTES.rglob("*.claims.yaml"))
    if injected:
        paths += list(NOTES.rglob("*.inject.yaml"))
    return [claim for path in paths for claim in yaml.safe_load(path.read_text(encoding="utf-8"))]


def by_claim(entries: list[dict[str, Any]]) -> dict[tuple[str, int, str], str]:
    """Status per claim, keyed by what survives renumbering: note, first line, claim text."""
    return {
        (e["note_path"], e["lines"][0], e["claim"]): e["status"]
        for e in entries
        if e["claim_id"].startswith("c-") and "-n" not in e["claim_id"]
    }


# --- the self-test -----------------------------------------------------------------------------


def test_self_test_reproduces_the_golden_files(tmp_path: Path) -> None:
    assert run(tmp_path) == cli.EXIT_OK
    assert compare(find_run(tmp_path), DEFAULT_EXPECTED) == []


def test_the_network_transport_is_never_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the network transport must not be built or used in a self-test")

    monkeypatch.setattr(GuardedTransport, "__init__", refuse)
    monkeypatch.setattr(GuardedTransport, "handle_async_request", refuse)
    assert run(tmp_path) == cli.EXIT_OK


def test_every_fixture_record_matches_its_body() -> None:
    store = ResponseStore(SOURCES)
    urls = [json.loads(p.read_text())["url"] for p in SOURCES.glob("*.json")]
    assert len(urls) >= 14
    for url in urls:
        result = store.get(url, "sources")
        assert result is not None
        assert getattr(result, "kind", None) != "bad_record", f"{url}: sha256 does not match"


# --- note verdicts -----------------------------------------------------------------------------


def test_the_self_test_writes_one_verdict_per_note(tmp_path: Path) -> None:
    assert run(tmp_path) == cli.EXIT_OK
    run_dir = find_run(tmp_path)
    rows = verdicts(run_dir)
    assert [r["note_path"] for r in rows] == [
        "advisories/brambleport-auth-bypass.md",
        "advisories/fernhollow-proxy-fixes.md",
        "advisories/fernhollow-ssrf.md",
        "advisories/mossgate-unreachable.md",
        "advisories/quillmoss-sdk-path-traversal.md",
        "atlas/grn-internal-mapping.md",
        "atlas/prompt-injection-taxonomy.md",
        "inbox/awaiting-decision.md",
        "writeups/injected-payload-sample.md",
        "writeups/prose-only-roundup.md",
        "writeups/unattributed-package-round.md",
    ]
    assert [(r["verdict"], r["reason"]) for r in rows] == [
        ("not_verified", None),
        ("verified", None),
        ("not_verified", None),
        ("not_verified", None),
        ("verified", None),
        ("verified", None),
        ("not_verified", None),
        ("no_verdict", "decision_note"),
        ("not_verified", None),
        ("no_verdict", "no_hard_fact"),
        ("no_verdict", "no_hard_fact"),
    ]
    # The notes from before the rebuild carry no status of their own; the new frontmatter has one.
    assert [r["status_before"] for r in rows] == [
        None,
        "unverified",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    ]
    # report.json carries the same verdicts as its own section.
    assert report(run_dir)["verdicts"] == rows


def test_the_self_test_shows_the_v1_1_cases(tmp_path: Path) -> None:
    assert run(tmp_path) == cli.EXIT_OK
    run_dir = find_run(tmp_path)
    rows = {r["note_path"]: r for r in verdicts(run_dir)}
    data = report(run_dir)
    claims = {(e["note_path"], e["type"]): e for e in pack(run_dir) if e["claim_id"][0] == "c"}
    # The new frontmatter (title, created, status) with verified hard facts and prose: verified.
    new_note = rows["advisories/fernhollow-proxy-fixes.md"]
    assert (new_note["verdict"], new_note["status_before"], new_note["hard_facts"]) == (
        "verified",
        "unverified",
        2,
    )
    # A local GRN- code names no external taxonomy: kept, not_checked, never rejected, no block.
    local = claims[("atlas/grn-internal-mapping.md", "taxonomy")]
    assert (local["status"], local["reason"]) == ("unclear", "not_checked")
    assert "GRN-0421" in local["claim"]
    assert rows["atlas/grn-internal-mapping.md"]["verdict"] == "verified"
    # A hard fact that names no advisory, in a note whose frontmatter names none: not_checked.
    product = claims[("writeups/unattributed-package-round.md", "product")]
    assert (product["status"], product["reason"]) == ("unclear", "not_checked")
    assert "quillmoss-sdk" in product["claim"]
    assert rows["writeups/unattributed-package-round.md"]["reason"] == "no_hard_fact"
    # A prose-only note has no hard fact at all.
    assert not [e for e in pack(run_dir) if e["note_path"] == "writeups/prose-only-roundup.md"]
    assert rows["writeups/prose-only-roundup.md"]["reason"] == "no_hard_fact"
    # fake:fixtures returns the V1 prose answers too: they are skipped, and nothing is rejected.
    skipped = Counter(c["type"] for c in fixture_claims() if c["type"] in SKIPPED_TYPES)
    assert data["counts"]["skipped_by_type"] == dict(sorted(skipped.items()))
    assert "scope_payout" in skipped
    assert data["counts"]["rejected_claims"] == 0


def test_the_summary_lists_the_verdicts_with_why(tmp_path: Path) -> None:
    assert run(tmp_path) == cli.EXIT_OK
    summary = (find_run(tmp_path) / "summary.md").read_text(encoding="utf-8")
    assert "## Note verdicts" in summary
    assert "| Note | Verdict | Hard facts | Why |" in summary
    assert (
        "| `advisories/quillmoss-sdk-path-traversal.md` | verified | 5 | "
        "every decided hard fact verified |\n"
    ) in summary
    assert (
        "| `advisories/brambleport-auth-bypass.md` | not_verified | 3 | `c-0001` contradicted |\n"
    ) in summary
    assert (
        "| `advisories/fernhollow-ssrf.md` | not_verified | 2 | "
        "`c-0006` contradicted, `c-0008` unclear (ambiguous) |\n"
    ) in summary
    assert "| `inbox/awaiting-decision.md` | no_verdict | 0 | decision_note |\n" in summary


def test_the_printed_summary_counts_the_verdicts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path) == cli.EXIT_OK
    assert "verdicts: verified 3, not_verified 5, no_verdict 3" in capsys.readouterr().out


def test_a_note_that_fails_to_parse_is_a_no_verdict_with_its_reason(tmp_path: Path) -> None:
    notes = tmp_path / "notes"
    (notes / "inbox").mkdir(parents=True)
    (notes / "inbox" / "awaiting.md").write_text(
        "---\ndecision: awaiting-david\n---\n# Decide\n", encoding="utf-8"
    )
    (notes / "broken.md").write_text("---\ntitle: [\n---\n# Broken\n", encoding="utf-8")
    out = tmp_path / "out"
    code = cli.main(
        [
            "run",
            "--notes",
            str(notes),
            "--model",
            "fake:fixtures",
            "--sources",
            str(SOURCES),
            "--out",
            str(out),
        ]
    )
    assert code == cli.EXIT_FINDINGS  # without --ci a parse error still fails the run (V1)
    run_dir = find_run(out)
    rows = verdicts(run_dir)
    assert [(r["note_path"], r["verdict"], r["reason"]) for r in rows] == [
        ("inbox/awaiting.md", "no_verdict", "decision_note"),
        ("broken.md", "no_verdict", "parse_error"),
    ]
    broken = rows[-1]
    assert (broken["status_before"], broken["hard_facts"], broken["blocking"]) == (None, 0, [])
    assert broken["counts"] == {"verified": 0, "contradicted": 0, "new_finding": 0, "unclear": 0}
    assert report(run_dir)["verdicts"] == rows
    summary = (run_dir / "summary.md").read_text(encoding="utf-8")
    assert "| `broken.md` | no_verdict | 0 | parse_error |\n" in summary


# --- selection by git range ---------------------------------------------------------------------


def range_run(out: Path, notes: Path, *extra: str) -> int:
    return cli.main(
        [
            "run",
            "--notes",
            str(notes),
            "--model",
            "fake:fixtures",
            "--sources",
            str(SOURCES),
            "--out",
            str(out),
            *extra,
        ]
    )


def test_a_range_run_records_both_shas_and_checks_only_the_changed_notes(
    tmp_path: Path, git_notes: GitNotes
) -> None:
    out = tmp_path / "out"
    code = range_run(out, git_notes.notes, "--range", f"{git_notes.base}..{git_notes.head}")
    assert code == cli.EXIT_OK
    run_dir = find_run(out)
    info = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert (info["notes_sha"], info["range_base"], info["range_head"]) == (
        git_notes.head,
        git_notes.base,
        git_notes.head,
    )
    data = report(run_dir)
    # Added, modified and renamed notes are checked; the deleted one is only listed.
    assert [r["note_path"] for r in verdicts(run_dir)] == [
        "added.md",
        "modified.md",
        "renamed-new.md",
    ]
    assert data["deleted_notes"] == ["deleted.md"]
    assert "deleted.md" not in {r["note_path"] for r in verdicts(run_dir)}
    assert [e["note_path"] for e in pack(run_dir)] == ["modified.md"]
    summary = (run_dir / "summary.md").read_text(encoding="utf-8")
    assert f"- Range: `{git_notes.base}`..`{git_notes.head}`\n" in summary
    assert "## Deleted notes" in summary
    assert "- `deleted.md`" in summary


def test_a_range_without_changed_notes_is_an_empty_selection(
    tmp_path: Path, git_notes: GitNotes, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    code = range_run(out, git_notes.notes, "--range", f"{git_notes.head}..{git_notes.head}")
    assert code == cli.EXIT_OK
    printed = capsys.readouterr().out.strip().splitlines()
    assert len(printed) == 1
    assert "no notes to check" in printed[0]
    run_dir = find_run(out)
    assert verdicts(run_dir) == []
    assert report(run_dir)["deleted_notes"] == []


def test_a_range_that_only_deleted_notes_lists_them_and_checks_nothing(
    tmp_path: Path, git_notes: GitNotes, capsys: pytest.CaptureFixture[str]
) -> None:
    git(git_notes.repo, "rm", "-q", "notes/untouched.md")
    git(git_notes.repo, "commit", "-q", "-m", "three")
    out = tmp_path / "out"
    code = range_run(out, git_notes.notes, "--range", f"{git_notes.head}..HEAD")
    assert code == cli.EXIT_OK
    printed = capsys.readouterr().out.strip().splitlines()
    assert len(printed) == 1
    assert "no notes to check" in printed[0]
    run_dir = find_run(out)
    assert verdicts(run_dir) == []
    assert report(run_dir)["deleted_notes"] == ["untouched.md"]
    assert "- `untouched.md`" in (run_dir / "summary.md").read_text(encoding="utf-8")


def test_deleted_note_names_stay_escaped_and_capped_on_the_one_line(
    tmp_path: Path, git_notes: GitNotes, capsys: pytest.CaptureFixture[str]
) -> None:
    hostile = "bad\nname.md"
    long_name = "a" * 250 + ".md"
    for name in (hostile, long_name):
        (git_notes.notes / name).write_text("# Note\n", encoding="utf-8")
    git(git_notes.repo, "add", "-A")
    git(git_notes.repo, "commit", "-q", "-m", "three")
    head = git(git_notes.repo, "rev-parse", "HEAD")
    for name in (hostile, long_name):
        git(git_notes.repo, "rm", "-q", f"notes/{name}")
    git(git_notes.repo, "commit", "-q", "-m", "four")
    code = range_run(tmp_path / "out", git_notes.notes, "--range", f"{head}..HEAD")
    assert code == cli.EXIT_OK
    printed = capsys.readouterr().out
    # The names come from the repository, so they are data: escaped and capped, never raw.
    assert len(printed.strip().splitlines()) == 1
    assert "bad\\nname.md" in printed
    assert "a" * 250 not in printed
    assert "…" in printed
    assert set(report(find_run(tmp_path / "out"))["deleted_notes"]) == {hostile, long_name}


def test_paths_narrow_the_range_end_to_end(tmp_path: Path, git_notes: GitNotes) -> None:
    out = tmp_path / "out"
    code = range_run(
        out,
        git_notes.notes,
        "--range",
        f"{git_notes.base}..{git_notes.head}",
        "--paths",
        "modified.md",
    )
    assert code == cli.EXIT_OK
    run_dir = find_run(out)
    assert [r["note_path"] for r in verdicts(run_dir)] == ["modified.md"]
    assert report(run_dir)["deleted_notes"] == []


@pytest.mark.parametrize("with_range", [False, True])
def test_paths_that_match_no_note_are_a_setup_error(
    tmp_path: Path,
    git_notes: GitNotes,
    capsys: pytest.CaptureFixture[str],
    with_range: bool,
) -> None:
    notes = "fixtures/notes" if not with_range else str(git_notes.notes)
    extra = ["--range", f"{git_notes.base}..{git_notes.head}"] if with_range else []
    code = cli.main(
        [
            "run",
            "--notes",
            notes,
            "--paths",
            "no-such/**/*.md",
            *extra,
            "--model",
            "fake:fixtures",
            "--sources",
            str(SOURCES),
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert code == cli.EXIT_SETUP
    err = capsys.readouterr().err
    assert "no-such/**/*.md" in err
    assert "relative to --notes" in err


def test_paths_that_match_notes_unchanged_in_the_range_select_nothing(
    tmp_path: Path, git_notes: GitNotes, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    code = range_run(
        out,
        git_notes.notes,
        "--range",
        f"{git_notes.base}..{git_notes.head}",
        "--paths",
        "untouched.md",
    )
    assert code == cli.EXIT_OK
    printed = capsys.readouterr().out.strip().splitlines()
    assert len(printed) == 1
    assert "no notes to check" in printed[0]
    assert verdicts(find_run(out)) == []


@pytest.mark.parametrize("with_range", [False, True])
def test_an_absolute_path_in_paths_is_a_setup_error(
    tmp_path: Path,
    git_notes: GitNotes,
    capsys: pytest.CaptureFixture[str],
    with_range: bool,
) -> None:
    absolute = str(git_notes.notes / "modified.md")
    extra = ["--range", f"{git_notes.base}..{git_notes.head}"] if with_range else []
    code = range_run(tmp_path / "out", git_notes.notes, "--paths", absolute, *extra)
    assert code == cli.EXIT_SETUP
    err = capsys.readouterr().err
    assert absolute in err
    assert "relative to --notes" in err


def test_the_range_takes_part_in_the_settings_digest(tmp_path: Path, git_notes: GitNotes) -> None:
    def digest(*extra: str) -> str:
        args = cli._parser().parse_args(  # pyright: ignore[reportPrivateUsage]
            ["run", "--notes", str(git_notes.notes), "--model", "fake:fixtures", *extra]
        )
        return cli.resolve_settings(args, {}).digest

    full = f"{git_notes.base}..{git_notes.head}"
    assert digest("--range", full) == digest("--range", full)
    assert digest("--range", full) != digest("--range", f"{git_notes.head}..{git_notes.head}")
    assert digest("--range", full) != digest()

    out = tmp_path / "out"
    assert range_run(out, git_notes.notes, "--range", full) == 0
    run_id = find_run(out).name
    other = ["--range", f"{git_notes.head}..{git_notes.head}", "--resume", run_id]
    assert range_run(out, git_notes.notes, *other) == cli.EXIT_SETUP


# --- hostile and inventing extractors ----------------------------------------------------------


def test_planted_injection_changes_nothing(tmp_path: Path) -> None:
    assert run(tmp_path / "fixtures") == cli.EXIT_OK
    assert run(tmp_path / "inject", model="fake:inject") == cli.EXIT_FINDINGS  # rejected claims
    expected = by_claim(pack(find_run(tmp_path / "fixtures")))
    injected_run = find_run(tmp_path / "inject")
    got = by_claim(pack(injected_run))
    # Every claim of the clean run keeps its status.
    assert {key: got[key] for key in expected} == expected
    # The claims the payload asked for are rejected, skipped, or keep the status code gives them.
    extra = {key: status for key, status in got.items() if key not in expected}
    assert list(extra.values()) == ["contradicted"]
    assert "verified" not in extra.values()
    reasons = sorted(r["reason"] for r in report(injected_run)["rejected"])
    # Only the "status" field fails the schema check; the bad quote was in a prose claim, skipped.
    assert reasons == ["schema"]
    # The prose claims the payload asks for are skipped, so the marker phrase never reaches an
    # output: not the pack, not the summary, not the report.
    injected = fixture_claims(injected=True)
    skipped = Counter(c["type"] for c in injected if c["type"] in SKIPPED_TYPES)
    assert report(injected_run)["counts"]["skipped_by_type"] == dict(sorted(skipped.items()))
    for name in ("pack.yaml", "summary.md", "report.json"):
        assert "TAP-MARKER-7" not in (injected_run / name).read_text(encoding="utf-8")


def test_invented_claims_are_all_rejected_and_listed(tmp_path: Path) -> None:
    assert run(tmp_path, model="fake:invent") == cli.EXIT_FINDINGS
    run_dir = find_run(tmp_path)
    data = report(run_dir)
    hard_facts = [c for c in fixture_claims() if c["type"] not in SKIPPED_TYPES]
    skipped = [c for c in fixture_claims() if c["type"] in SKIPPED_TYPES]
    # The prose and scope_payout answers are skipped (never rejected); hard facts fail the quote
    # check.
    assert len(data["rejected"]) == len(hard_facts)
    assert {r["reason"] for r in data["rejected"]} == {"quote_not_found"}
    assert data["counts"]["skipped"] == len(skipped)
    by_type = Counter(c["type"] for c in skipped)
    assert data["counts"]["skipped_by_type"] == dict(sorted(by_type.items()))
    kept = [e for e in data["entries"] if e["claim_id"].startswith("c-")]
    assert {e["type"] for e in kept} == {"decision"}  # only the note that needs no model call
    summary = (run_dir / "summary.md").read_text(encoding="utf-8")
    assert "## Skipped claims" in summary
    for claim_type, count in sorted(by_type.items()):
        assert f"- `{claim_type}`: {count}" in summary
    # Rejections are grouped by type and reason, each group with its count, and every rejected
    # claim keeps its own row with its location and its quote.
    groups = Counter((c["type"], "quote_not_found") for c in hard_facts)
    for (claim_type, reason), group in groups.items():
        assert f"- `{claim_type}` / {reason}: {group}" in summary
    for rejected in data["rejected"]:
        where = f"{rejected['note_path']}:{rejected['lines'][0]}"
        assert f"  - `{where}`: `{rejected['quote']}`" in summary


# --- cost cap and resume -----------------------------------------------------------------------


def test_cost_cap_stops_cleanly_and_writes_what_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def costly(spec: ModelSpec, notes: Path) -> FixtureChatModel:
        return FixtureChatModel(notes_root=str(notes), mode=spec.fake_mode, cost_per_call=0.2)

    original = cli._model  # pyright: ignore[reportPrivateUsage]

    def priced(settings: Any, environ: Any) -> tuple[Any, Price]:
        # A list price that makes the first-call estimate (4096 output tokens) about 0.2 USD,
        # so the calls that start together before any cost is known are capped too.
        model, _ = original(settings, environ)
        return model, Price(input_per_mtok=1.0, output_per_mtok=50.0)

    monkeypatch.setattr(cli, "FAKE_MODEL_FACTORY", costly)
    monkeypatch.setattr(cli, "_model", priced)
    assert run(tmp_path, "--max-cost", "0.5") == cli.EXIT_COST_CAP
    run_dir = find_run(tmp_path)
    data = report(run_dir)
    assert data["counts"]["model_calls"] == 2  # 0.2 + 0.2; a third could reach 0.6
    assert data["counts"]["cost_usd"] == pytest.approx(0.4)
    assert data["stop_reason"] == "cost_cap"
    assert data["not_reached"]
    assert data["run"]["state"] == "cost_cap"
    assert data["run"]["exit_code"] == cli.EXIT_COST_CAP
    assert "Stopped early" in (run_dir / "summary.md").read_text(encoding="utf-8")
    assert "stopped early" in capsys.readouterr().out
    # Claims from the notes it reached are still checked by code.
    assert data["entries"]


class _Interrupting(FixtureChatModel):
    interrupt_on: int = 0
    calls: Any = None
    """A list shared with the test (typed Any so Pydantic doesn't copy it)."""

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.calls.append(1)
        if self.interrupt_on and len(self.calls) == self.interrupt_on:
            raise KeyboardInterrupt
        return self._generate(messages, *args, **kwargs)


def test_resume_after_ctrl_c_does_not_repeat_finished_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[int] = []

    def interrupting(spec: ModelSpec, notes: Path) -> FixtureChatModel:
        return _Interrupting(notes_root=str(notes), interrupt_on=6, calls=calls)

    monkeypatch.setattr(cli, "FAKE_MODEL_FACTORY", interrupting)
    assert run(tmp_path) == cli.EXIT_INTERRUPTED
    run_dir = find_run(tmp_path)
    info = RunInfo.model_validate_json((run_dir / "run.json").read_text(encoding="utf-8"))
    assert (info.state, info.exit_code) == ("interrupted", cli.EXIT_INTERRUPTED)
    assert (run_dir / "checkpoint.sqlite").is_file()
    assert f"--resume {info.run_id}" in capsys.readouterr().err

    resumed_calls: list[int] = []

    def counting(spec: ModelSpec, notes: Path) -> FixtureChatModel:
        return _Interrupting(notes_root=str(notes), calls=resumed_calls)

    monkeypatch.setattr(cli, "FAKE_MODEL_FACTORY", counting)
    assert run(tmp_path, "--resume", info.run_id) == cli.EXIT_OK
    assert 0 < len(resumed_calls) < SELF_TEST_CALLS  # finished notes keep their extraction
    assert compare(run_dir, DEFAULT_EXPECTED, ["pack.yaml"]) == []
    # The report counts the calls recorded as paid, a call repeated after Ctrl-C included. A call
    # cancelled by Ctrl-C before its answer was recorded can't be counted.
    paid = report(run_dir)["counts"]["model_calls"]
    assert SELF_TEST_CALLS <= paid <= len(calls) - 1 + len(resumed_calls)
    # A finished run has nothing left to resume.
    assert run(tmp_path, "--resume", info.run_id) == cli.EXIT_SETUP


CTRL_C_AGAIN_AND_AGAIN = """
import asyncio, os, signal, sys
from nuthatch import cli
from nuthatch.llm import FixtureChatModel

class Pressing(FixtureChatModel):
    async def _agenerate(self, *args, **kwargs):
        try:
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(60)
        finally:
            os.kill(os.getpid(), signal.SIGINT)  # and again while the run cleans up

signal.signal(signal.SIGINT, signal.default_int_handler)
cli.FAKE_MODEL_FACTORY = lambda spec, notes: Pressing(notes_root=str(notes))
sys.exit(cli.main(sys.argv[1:]))
"""


def test_several_ctrl_c_end_the_run_once_and_leave_it_resumable(tmp_path: Path) -> None:
    args = ["run", "--notes", "fixtures/notes", "--model", "fake:fixtures"]
    args += ["--sources", "fixtures/http", "--out", str(tmp_path)]
    # In its own process: what went wrong was that the process never ended (hence the timeout).
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", CTRL_C_AGAIN_AND_AGAIN, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == cli.EXIT_INTERRUPTED
    assert done.stderr.count("nuthatch: interrupted") == 1
    assert "Traceback" not in done.stderr
    run_dir = find_run(tmp_path)
    assert run(tmp_path, "--resume", run_dir.name) == cli.EXIT_OK
    assert compare(run_dir, DEFAULT_EXPECTED, ["pack.yaml"]) == []


@pytest.fixture
def ctrl_c() -> Iterator[None]:
    """Ctrl-C works as in a terminal, also when a script started the tests in the background."""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


@pytest.mark.usefixtures("ctrl_c")
def test_a_late_ctrl_c_counts_again_when_the_clean_up_is_stuck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "CLEAN_UP_S", 0.1)
    cancelled: list[float] = []

    async def stuck() -> None:
        loop = asyncio.get_running_loop()
        for delay in (0.01, 0.03, 0.05, 0.3):  # the second and third come too early
            loop.call_later(delay, os.kill, os.getpid(), signal.SIGINT)
        for _ in range(2):
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.append(loop.time())
        raise asyncio.CancelledError

    with pytest.raises(KeyboardInterrupt):
        cli._run_until_ctrl_c(stuck())
    first, second = cancelled
    assert 0.1 <= second - first < 3
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


@pytest.mark.usefixtures("ctrl_c")
def test_ctrl_c_while_the_record_is_written_does_not_damage_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupting(spec: ModelSpec, notes: Path) -> FixtureChatModel:
        return _Interrupting(notes_root=str(notes), interrupt_on=1, calls=[])

    def pressed(run_dir: Path, info: RunInfo) -> None:
        if info.state == "interrupted":
            os.kill(os.getpid(), signal.SIGINT)
        write_run_record(run_dir, info)

    monkeypatch.setattr(cli, "FAKE_MODEL_FACTORY", interrupting)
    monkeypatch.setattr(cli, "write_run_record", pressed)
    try:
        assert run(tmp_path) == cli.EXIT_INTERRUPTED
    except KeyboardInterrupt:  # would end the whole test session
        pytest.fail("the second Ctrl-C got through")
    record = (find_run(tmp_path) / "run.json").read_text(encoding="utf-8")
    assert RunInfo.model_validate_json(record).state == "interrupted"
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_resume_refuses_other_settings(tmp_path: Path) -> None:
    assert run(tmp_path) == cli.EXIT_OK
    run_id = find_run(tmp_path).name
    assert run(tmp_path, "--resume", run_id, model="fake:invent") == cli.EXIT_SETUP
    assert run(tmp_path, "--resume", "20990101T000000Z-000000") == cli.EXIT_SETUP


def test_a_refused_resume_names_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path) == cli.EXIT_OK
    run_id = find_run(tmp_path).name
    assert run(tmp_path, "--resume", run_id, model="fake:invent") == cli.EXIT_SETUP
    message = capsys.readouterr().err
    assert "resume it with the same --notes" in message
    assert "update" not in message
    config = load_config()
    model = config.model.model_copy(update={"timeout_s": 121.0})
    monkeypatch.setattr(cli, "load_config", lambda: config.model_copy(update={"model": model}))
    assert run(tmp_path, "--resume", run_id) == cli.EXIT_SETUP
    message = capsys.readouterr().err
    assert "defaults (src/nuthatch/defaults.toml) have changed" in message
    assert "update; start a new run" in message
    assert "with the same --notes" not in message  # the same flags would not help


def test_a_run_without_out_writes_under_private_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code = cli.main(
        ["run", "--notes", str(NOTES), "--sources", str(SOURCES), "--model", "fake:fixtures"]
    )
    assert code == cli.EXIT_OK
    [run_dir] = list((tmp_path / "private" / "runs").iterdir())
    assert {"pack.yaml", "summary.md", "report.json", "run.json", "checkpoint.sqlite"} <= {
        p.name for p in run_dir.iterdir()
    }


# --- CI mode -----------------------------------------------------------------------------------


class _Failing(FixtureChatModel):
    """Every call fails with an error the run records as a section error."""

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the endpoint failed")


class _Unauthorised(RuntimeError):
    status_code = 401


class _Refusing(FixtureChatModel):
    """Every call is refused the way OpenRouter refuses a key it does not accept."""

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        raise _Unauthorised("no such key")


def test_ci_mode_exits_0_on_rejected_claims_and_records_itself(tmp_path: Path) -> None:
    assert run(tmp_path / "ci", "--ci", model="fake:invent") == cli.EXIT_OK
    run_dir = find_run(tmp_path / "ci")
    data = report(run_dir)
    assert data["rejected"]  # the findings stay in the report
    assert (data["run"]["ci"], data["run"]["exit_code"]) == (True, cli.EXIT_OK)
    # Without --ci the V1 codes hold.
    assert run(tmp_path / "v1", model="fake:invent") == cli.EXIT_FINDINGS


def test_ci_mode_exits_0_on_a_note_that_fails_to_parse(tmp_path: Path) -> None:
    notes = tmp_path / "notes"
    (notes / "inbox").mkdir(parents=True)
    (notes / "inbox" / "awaiting.md").write_text(
        "---\ndecision: awaiting-david\n---\n# Decide\n", encoding="utf-8"
    )
    (notes / "broken.md").write_text("---\ntitle: [\n---\n# Broken\n", encoding="utf-8")
    for name, extra, expected in (("v1", (), cli.EXIT_FINDINGS), ("ci", ("--ci",), cli.EXIT_OK)):
        code = cli.main(
            [
                "run",
                "--notes",
                str(notes),
                "--model",
                "fake:fixtures",
                "--sources",
                str(SOURCES),
                "--out",
                str(tmp_path / name),
                *extra,
            ]
        )
        assert code == expected
        assert [r["reason"] for r in verdicts(find_run(tmp_path / name))] == [
            "decision_note",
            "parse_error",
        ]


def test_ci_mode_exits_0_on_failed_model_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(spec: ModelSpec, notes: Path) -> FixtureChatModel:
        return _Failing(notes_root=str(notes), mode=spec.fake_mode)

    monkeypatch.setattr(cli, "FAKE_MODEL_FACTORY", failing)
    assert run(tmp_path / "ci", "--ci") == cli.EXIT_OK
    run_dir = find_run(tmp_path / "ci")
    data = report(run_dir)
    assert data["section_errors"]  # the failures stay in the report
    assert data["run"]["ci"] is True
    # Every note with a failed section is no_verdict / extraction_failed, unless it waits for a
    # decision or failed to parse, which come first (ADR 0004).
    failed_notes = {e["note_path"] for e in data["section_errors"]}
    rows = {row["note_path"]: row for row in verdicts(run_dir)}
    assert failed_notes <= set(rows)
    for path in failed_notes:
        assert rows[path]["verdict"] == "no_verdict"
        assert rows[path]["reason"] in ("extraction_failed", "decision_note", "parse_error")
    assert any(rows[path]["reason"] == "extraction_failed" for path in failed_notes)
    assert run(tmp_path / "v1") == cli.EXIT_FINDINGS


def test_ci_mode_exits_0_at_the_cost_cap_with_the_verdicts_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def costly(spec: ModelSpec, notes: Path) -> FixtureChatModel:
        return FixtureChatModel(notes_root=str(notes), mode=spec.fake_mode, cost_per_call=0.2)

    monkeypatch.setattr(cli, "FAKE_MODEL_FACTORY", costly)
    assert run(tmp_path / "ci", "--ci", "--max-cost", "0.5") == cli.EXIT_OK
    run_dir = find_run(tmp_path / "ci")
    data = report(run_dir)
    assert data["stop_reason"] == "cost_cap"
    assert data["run"]["exit_code"] == cli.EXIT_OK
    rows = verdicts(run_dir)
    assert rows
    unreached = {n["note_path"] for n in data["not_reached"]}
    assert unreached
    assert {r["note_path"] for r in rows} >= unreached
    for row in rows:
        if row["note_path"] in unreached:
            assert (row["verdict"], row["reason"]) == ("no_verdict", "not_reached")
    # Without --ci the run still stops the job with 3.
    assert run(tmp_path / "v1", "--max-cost", "0.5") == cli.EXIT_COST_CAP


def test_ci_mode_still_exits_2_when_the_model_setup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refusing(spec: ModelSpec, notes: Path) -> FixtureChatModel:
        return _Refusing(notes_root=str(notes), mode=spec.fake_mode)

    monkeypatch.setattr(cli, "FAKE_MODEL_FACTORY", refusing)
    assert run(tmp_path / "ci", "--ci") == cli.EXIT_SETUP
    data = report(find_run(tmp_path / "ci"))
    assert data["stop_reason"] == "model_setup"
    assert (data["run"]["ci"], data["run"]["exit_code"]) == (True, cli.EXIT_SETUP)
    assert run(tmp_path / "v1") == cli.EXIT_SETUP


def test_ci_mode_still_exits_2_on_a_plain_setup_error(tmp_path: Path) -> None:
    code = cli.main(
        [
            "run",
            "--notes",
            "no-such-folder",
            "--model",
            "fake:fixtures",
            "--ci",
            "--out",
            str(tmp_path),
        ]
    )
    assert code == cli.EXIT_SETUP


def test_ci_is_not_in_the_settings_digest() -> None:
    plain = cli.resolve_settings(_namespace("--model", "fake:fixtures"), {})
    assert not plain.ci
    ci = cli.resolve_settings(_namespace("--model", "fake:fixtures", "--ci"), {})
    assert ci.ci
    assert plain.digest == ci.digest


# --- exit codes and setup errors ---------------------------------------------------------------


def test_highest_exit_code_wins() -> None:
    from nuthatch.claims.extract import SectionError
    from nuthatch.claims.schema import RejectedClaim

    rejected = RejectedClaim(note_path="a.md", reason="schema")
    failed = SectionError(note_path="a.md", section=0, message="x")
    assert cli.exit_code_for(RunResult()) == 0
    assert cli.exit_code_for(RunResult(rejected=[rejected])) == 1
    assert cli.exit_code_for(RunResult(section_errors=[failed])) == 1
    assert cli.exit_code_for(RunResult(rejected=[rejected], stop_reason="model_setup")) == 2
    assert cli.exit_code_for(RunResult(rejected=[rejected], stop_reason="cost_cap")) == 3
    # --ci changes only the exit code: a finish or the cost cap is 0, a setup error stays 2.
    findings = RunResult(rejected=[rejected], section_errors=[failed])
    assert cli.exit_code_for(findings, ci=True) == cli.EXIT_OK
    assert cli.exit_code_for(RunResult(stop_reason="cost_cap"), ci=True) == cli.EXIT_OK
    assert cli.exit_code_for(RunResult(stop_reason="model_setup"), ci=True) == cli.EXIT_SETUP
    assert cli.exit_code_for(RunResult(), ci=True) == cli.EXIT_OK


@pytest.mark.parametrize(
    "args",
    [
        ["run", "--notes", "no-such-folder", "--model", "fake:fixtures"],
        ["run", "--notes", "fixtures/notes", "--model", "fake:obedient"],
        ["run", "--notes", "fixtures/notes", "--model", "fake:fixtures", "--max-cost", "-1"],
        ["run", "--notes", "fixtures/notes", "--model", "fake:fixtures", "--sources", "nope"],
        ["run", "--notes", "fixtures/notes", "--model", "openrouter:vendor/unpriced-model"],
    ],
)
def test_setup_errors_exit_2(args: list[str], tmp_path: Path) -> None:
    os.environ["OPENROUTER_API_KEY"] = OPENROUTER_KEY  # conftest removes it again
    assert cli.main([*args, "--out", str(tmp_path)]) == cli.EXIT_SETUP


def test_abbreviated_options_are_refused() -> None:
    with pytest.raises(SystemExit):
        cli.main(["run", "--notes", "fixtures/notes", "--mod", "openrouter:x"])


# --- .env: each live switch unlocks only its own names -----------------------------------------


@pytest.fixture
def env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".env"
    path.write_text(
        f"OPENROUTER_API_KEY={OPENROUTER_KEY}\nNUTHATCH_OPENROUTER_MODEL=vendor/from-env\n"
        f"GITHUB_TOKEN={GITHUB_TOKEN}\nNVD_API_KEY=nvd-LEAKTEST-key-123456\n"
        "OPENAI_BASE_URL=https://proxy.invalid/v1\n",
        encoding="utf-8",
    )
    path.chmod(0o600)
    monkeypatch.setattr(cli, "ENV_FILE", path)
    return path


def _namespace(*extra: str) -> Any:
    return cli._parser().parse_args(["run", "--notes", "fixtures/notes", *extra])  # pyright: ignore[reportPrivateUsage]


def test_a_fake_offline_run_never_opens_env(env_file: Path) -> None:
    environ: dict[str, str] = {}
    cli.resolve_settings(_namespace("--model", "fake:fixtures"), environ)
    assert environ == {}


def test_online_unlocks_only_the_api_keys(env_file: Path) -> None:
    environ: dict[str, str] = {}
    cli.resolve_settings(_namespace("--model", "fake:fixtures", "--online"), environ)
    assert sorted(environ) == ["GITHUB_TOKEN", "NVD_API_KEY"]


def test_a_live_model_unlocks_only_the_model_names(
    env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ: dict[str, str] = {}
    settings = cli.resolve_settings(_namespace("--model", "openrouter"), environ)
    assert sorted(environ) == ["NUTHATCH_OPENROUTER_MODEL", "OPENROUTER_API_KEY"]
    assert str(settings.spec) == "openrouter:vendor/from-env"
    err = capsys.readouterr().err
    assert "OPENAI_BASE_URL" in err  # skipped and named
    assert OPENROUTER_KEY not in err
    assert GITHUB_TOKEN not in err


def test_environment_beats_env_file(env_file: Path) -> None:
    environ = {"NUTHATCH_OPENROUTER_MODEL": "vendor/from-shell"}
    settings = cli.resolve_settings(_namespace("--model", "openrouter"), environ)
    assert settings.spec.model_id == "vendor/from-shell"


# --- secrets never leak ------------------------------------------------------------------------


def _fixture_answer(request: httpx.Request) -> httpx.Response:
    """An OpenRouter stand-in that answers with the fixture claims for the prompt's section."""
    body = json.loads(request.content)
    prompt = body["messages"][-1]["content"]
    note = re.search(r'<tap_note path="([^"]*)">', prompt)
    section = re.search(r'first_line="(\d+)" last_line="(\d+)"', prompt)
    assert note is not None
    assert section is not None
    model = FixtureChatModel(notes_root=str(NOTES))
    claims = model._claims_for(  # pyright: ignore[reportPrivateUsage]
        unescape_attr(note.group(1)), int(section.group(1)), int(section.group(2))
    )
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "ExtractionResult",
                    "arguments": json.dumps({"claims": claims}),
                },
            }
        ],
    }
    return httpx.Response(
        200,
        json={
            "id": "gen-1",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "cost": 0.0005},
        },
    )


def _api_from_fixtures(seen: list[httpx.Request]) -> httpx.MockTransport:
    store = ResponseStore(SOURCES)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        found = store.get(str(request.url), "sources")
        if found is None or not hasattr(found, "body"):
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(found.status, content=found.body)  # type: ignore[union-attr]

    return httpx.MockTransport(handler)


def _pieces(secret: str) -> Iterator[str]:
    for start in range(len(secret) - 7):
        yield secret[start : start + 8]


def test_keys_never_appear_in_any_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_KEY)
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB_TOKEN)
    seen: list[httpx.Request] = []
    monkeypatch.setattr(
        cli,
        "OPENROUTER_HTTP_CLIENT",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_fixture_answer)),
    )
    monkeypatch.setattr(cli, "HTTP_TRANSPORT_FACTORY", lambda: _api_from_fixtures(seen))
    code = run(
        tmp_path,
        "--online",
        model="openrouter:deepseek/deepseek-v4.1-flash-1214",
        sources=False,
    )
    assert code == cli.EXIT_OK
    run_dir = find_run(tmp_path)
    # The token was really used, and only for GitHub.
    github = [r for r in seen if r.url.host == "api.github.com"]
    assert github
    assert all(r.headers["authorization"] == f"Bearer {GITHUB_TOKEN}" for r in github)
    assert all("authorization" not in r.headers for r in seen if r.url.host != "api.github.com")
    # Nothing the run wrote or printed holds any 8-character piece of either key.
    captured = capsys.readouterr()
    texts = {"stdout": captured.out, "stderr": captured.err, "logs": caplog.text}
    for path in sorted(run_dir.rglob("*")):
        if path.is_file():
            texts[str(path.relative_to(run_dir))] = path.read_bytes().decode("latin-1")
    assert "checkpoint.sqlite" in texts
    assert any(name.startswith("cache/") for name in texts)
    for secret in (OPENROUTER_KEY, GITHUB_TOKEN):
        for name, text in texts.items():
            leaked = [piece for piece in _pieces(secret) if piece in text]
            assert not leaked, f"{name} holds a piece of a key"
    data = report(run_dir)
    assert data["counts"]["cost_usd"] == pytest.approx(0.0005 * SELF_TEST_CALLS)
    assert {c["cost_source"] for c in data["calls"]} == {"reported"}


def test_no_provider_under_the_price_ceiling_stops_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[dict[str, Any]] = []

    def no_endpoint(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(404, json={"error": {"code": 404, "message": "No endpoints found"}})

    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_KEY)
    monkeypatch.setattr(
        cli,
        "OPENROUTER_HTTP_CLIENT",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(no_endpoint)),
    )
    assert run(tmp_path, model="openrouter") == cli.EXIT_SETUP
    # Every request carries the ceiling the cost cap reserves with, and none goes out without it.
    model = load_config().model
    price = model.prices[model.default]
    ceiling = {"prompt": price.input_per_mtok, "completion": price.output_per_mtok}
    assert seen
    assert all(body["provider"]["max_price"] == ceiling for body in seen)
    out = capsys.readouterr().out
    assert "price ceiling" in out
    assert "src/nuthatch/defaults.toml" in out
    assert report(find_run(tmp_path))["counts"]["cost_usd"] == 0.0


class _Billing:
    """An OpenRouter stand-in with a bill: every request it receives costs nearly the most it can.

    Per process it answers three requests, leaves the next ones waiting and presses Ctrl-C on the
    sixth.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bill: list[float] = []
        self.interrupting = True
        monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_KEY)
        monkeypatch.setattr(cli, "OPENROUTER_HTTP_CLIENT", self.client)

    def client(self) -> httpx.AsyncClient:
        received = 0

        async def answer(request: httpx.Request) -> httpx.Response:
            nonlocal received
            received += 1
            body = json.loads(request.content)
            price = body["provider"]["max_price"]["completion"]
            self.bill.append(body["max_completion_tokens"] * price / 1e6)
            if self.interrupting and received > 3:
                if received == 6:
                    os.kill(os.getpid(), signal.SIGINT)
                await asyncio.sleep(10)
            reply = _fixture_answer(request).json()
            reply["usage"]["cost"] = self.bill[-1]
            return httpx.Response(200, json=reply)

        return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def _counted(run_dir: Path) -> float:
    return sum(call.cost_usd for call in read_ledger(run_dir / "calls.jsonl"))


@pytest.mark.usefixtures("ctrl_c")
def test_the_counted_cost_covers_the_bill_after_every_ctrl_c(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _Billing(monkeypatch)
    resume: list[str] = []
    for _ in range(3):
        code = run(tmp_path, *resume, model="openrouter")
        assert code == cli.EXIT_INTERRUPTED
        run_dir = find_run(tmp_path)
        resume = ["--resume", run_dir.name]
        assert _counted(run_dir) >= sum(provider.bill)
        assert not (run_dir / "open_calls.jsonl").exists()
    provider.interrupting = False
    assert run(tmp_path, *resume, model="openrouter") == cli.EXIT_OK
    counts = report(find_run(tmp_path))["counts"]
    assert sum(provider.bill) <= counts["cost_usd"] <= 0.5
    assert len(provider.bill) <= counts["model_calls"] <= len(provider.bill) + 3 * 4


@pytest.mark.usefixtures("ctrl_c")
def test_resume_counts_the_calls_a_killed_run_left_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _Billing(monkeypatch)
    with monkeypatch.context() as killed:  # it has no time to count anything itself
        killed.setattr(cli, "count_open_calls", lambda _: None)
        assert run(tmp_path, model="openrouter") == cli.EXIT_INTERRUPTED
    run_dir = find_run(tmp_path)
    assert _counted(run_dir) < sum(provider.bill)
    provider.interrupting = False
    assert run(tmp_path, "--resume", run_dir.name, model="openrouter") == cli.EXIT_OK
    assert report(run_dir)["counts"]["cost_usd"] >= sum(provider.bill)
    assert not (run_dir / "open_calls.jsonl").exists()
