"""Command line: ``nuthatch run`` (V1 brief, deliverables 10 and 12).

``nuthatch run --notes <dir> [--paths <glob>...] [--range BASE..HEAD] --model <m>
[--sources <dir>] [--online] [--ci] [--out <dir>] [--max-cost <usd>] [--resume <run_id>]``

- ``--paths`` are globs relative to ``--notes``. Globs that match no note in the checkout and an
  absolute path are setup errors, with or without ``--range`` (a live run once matched nothing and
  nobody noticed; ADR 0004). With ``--range`` they narrow the range, and globs that match notes but
  nothing changed select nothing.
- ``--range`` checks the notes added, modified or renamed between two commits of the local checkout
  (read-only git, no checkout switch, no fetch) and lists the deleted ones in the report. The notes
  are read from the working tree, so the checkout must be on ``<head>`` with no uncommitted changes
  to a selected note (an ``assume-unchanged`` or ``skip-worktree`` index flag counts as one, since
  git then hides the change); otherwise it is a setup error. An empty range is a normal empty
  selection.
- ``--model`` is required. ``fake:fixtures``, ``fake:invent`` and ``fake:inject`` never touch the
  network; ``openrouter`` and ``openrouter:<id>`` are live models.
- ``--online`` lets the HTTP client reach the network; without it evidence comes only from
  ``--sources``. The two live switches are separate, so a gate can match either.
- ``./.env`` is opened only when a live switch is set, and each switch unlocks only its own names:
  ``--model openrouter`` reads ``OPENROUTER_API_KEY`` and ``NUTHATCH_OPENROUTER_MODEL``;
  ``--online`` reads ``GITHUB_TOKEN`` and ``NVD_API_KEY``. The environment beats ``.env``. Values
  never appear in output (cowbird ADR 0007).
- ``--out`` is the parent of run folders (default ``private/runs/``).
- ``--resume <run_id>`` continues a stopped run; it needs the original flags (the settings digest
  is checked), so live switches stay visible on the command line. ``--ci`` is not one of them: it
  changes only the exit code.
- ``--ci`` runs in the research workflow: 0 when the run finished or stopped at the cost cap (the
  findings and the verdicts stay in the outputs), 2 on a setup error, which would block the job
  anyway. Rejected claims, parse errors and failed model calls never fail the job.

Exit codes: 0 finished; 1 finished with rejected claims, parse errors or failed model calls;
2 setup error; 3 stopped by the cost cap (partial pack written); 130 interrupted by Ctrl-C
(resumable). When several apply, the highest wins. With ``--ci`` only 2 applies (and 130).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Coroutine, Generator, Mapping, MutableMapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel

from nuthatch import __version__
from nuthatch.config import Config, ConfigError, Price, config_digest, load_config
from nuthatch.cost import CostMeter, count_open_calls, read_ledger
from nuthatch.envfile import EnvFileError, EnvFileResult, load_env_file
from nuthatch.evidence.atlas import AtlasSource
from nuthatch.evidence.http import HttpClient
from nuthatch.excerpt import escape_excerpt
from nuthatch.graph.run import LEDGER_FILE, RunDeps, run_graph
from nuthatch.llm import (
    OPENROUTER_KEY_ENV,
    OPENROUTER_MODEL_ENV,
    MissingApiKeyError,
    ModelSpec,
    ModelSpecError,
    asks_for_openrouter,
    fake_model,
    openrouter_model,
    parse_model_spec,
    refuse_key_as_model_id,
    resolve_openrouter_id,
)
from nuthatch.netguard import block_network
from nuthatch.notes.loader import iter_note_files, notes_sha
from nuthatch.notes.range import RangeError, select_by_range
from nuthatch.pack.writers import RunInfo, RunResult, counts, write_outputs, write_run_record
from nuthatch.verdict.entry import STATUSES
from nuthatch.verdict.notes import VERDICTS

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_SETUP = 2
EXIT_COST_CAP = 3
EXIT_INTERRUPTED = 130

PATHS_HINT = "--paths are globs relative to --notes; quote them in the shell"
ENV_FILE = Path(".env")
"""Read from the working directory, and only when a live switch is set (spec)."""
DEFAULT_OUT = Path("private") / "runs"
MODEL_NAMES = (OPENROUTER_KEY_ENV, OPENROUTER_MODEL_ENV)
ONLINE_NAMES = ("GITHUB_TOKEN", "NVD_API_KEY")
CLEAN_UP_S = 2.0
"""How long a further Ctrl-C is ignored; the clean-up after the first takes far less."""
GITHUB_API_HOST = "api.github.com"
NVD_API_HOST = "services.nvd.nist.gov"

HTTP_TRANSPORT_FACTORY: Callable[[], httpx.AsyncBaseTransport] | None = None
"""Tests replace the network transport; ``None`` uses the guarded transport."""
OPENROUTER_HTTP_CLIENT: Callable[[], httpx.AsyncClient] | None = None
"""Tests replace the OpenRouter HTTP client; ``None`` uses the OpenAI SDK's default."""
FAKE_MODEL_FACTORY: Callable[[ModelSpec, Path], BaseChatModel] = fake_model
"""Tests replace the fake models (cost and interruption tests)."""


def utc_now() -> datetime:
    return datetime.now(UTC)


class SetupError(RuntimeError):
    """A problem with the command line or the settings (exit code 2). Never quotes a secret."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nuthatch",
        description="Checks research notes claim by claim against primary sources.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"nuthatch {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="verify a selection of notes", allow_abbrev=False)
    run.add_argument("--notes", required=True, type=Path, help="notes checkout (read-only)")
    run.add_argument(
        "--paths",
        action="extend",
        nargs="+",
        default=[],
        metavar="GLOB",
        help="notes to check, as globs relative to --notes (quote them); default: all",
    )
    run.add_argument(
        "--range",
        dest="range_spec",
        metavar="BASE..HEAD",
        help="notes changed between two commits of the checkout; --paths narrows the range",
    )
    run.add_argument(
        "--model",
        required=True,
        help="fake:fixtures, fake:invent, fake:inject, openrouter or openrouter:<model id>",
    )
    run.add_argument("--sources", type=Path, help="recorded responses or an earlier run's cache/")
    run.add_argument("--online", action="store_true", help="allow network fetches (live)")
    run.add_argument(
        "--ci",
        action="store_true",
        help="exit 2 only on a setup error; findings and the cost cap exit 0 (research workflow)",
    )
    run.add_argument("--out", type=Path, default=DEFAULT_OUT, help="parent of run folders")
    run.add_argument("--max-cost", type=float, default=0.50, help="cost cap in USD (0.50)")
    run.add_argument("--resume", metavar="RUN_ID", help="continue a stopped run")
    return parser


def _warn(message: str) -> None:
    print(f"nuthatch: {message}", file=sys.stderr)


def _warn_about_env_file(result: EnvFileResult, names: Sequence[str]) -> None:
    if result.ignored:
        _warn(f".env: skipped entries not unlocked by this command: {', '.join(result.ignored)}")
    if result.unnamed:
        _warn(f".env: skipped {result.unnamed} entries that are not NAME=value lines")
    if result.readable_by_others:
        _warn(".env can be read by other users; run chmod 600 .env")
    if result.loaded:
        _warn(f".env: loaded {', '.join(result.loaded)} (of {', '.join(names)})")


@dataclass
class Settings:
    notes: Path
    patterns: list[str]
    spec: ModelSpec
    model_origin: str
    sources: Path | None
    online: bool
    out: Path
    max_cost: float
    resume: str | None
    config: Config
    ci: bool = False
    """``--ci``: only a setup error fails. Not in the digest, so it changes nothing else."""
    range_base: str | None = None
    range_head: str | None = None
    selection: tuple[str, ...] | None = None
    """Exact note paths from ``--range``, or ``None`` to read every note matching ``--paths``."""
    deleted: tuple[str, ...] = ()
    """Notes deleted in the range: listed in the report, never checked."""

    @property
    def digest(self) -> str:
        data = {
            "notes": str(self.notes.resolve()),
            "paths": sorted(self.patterns),
            "range": [self.range_base, self.range_head] if self.range_base else None,
            "model": str(self.spec),
            "sources": str(self.sources.resolve()) if self.sources else None,
            "online": self.online,
            "config": config_digest(self.config),
        }
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def _check_paths(notes: Path, patterns: Sequence[str]) -> None:
    """Refuse an absolute ``--paths`` entry and globs that match no note in the checkout."""
    for pattern in patterns:
        if PurePosixPath(pattern).is_absolute():
            msg = f"--paths {pattern!r} is an absolute path; {PATHS_HINT}"
            raise SetupError(msg)
    if patterns and next(iter(iter_note_files(notes, patterns)), None) is None:
        named = ", ".join(repr(pattern) for pattern in patterns)
        msg = f"--paths {named} matches no note under {notes}; {PATHS_HINT}"
        raise SetupError(msg)


def resolve_settings(args: argparse.Namespace, environ: MutableMapping[str, str]) -> Settings:
    if args.max_cost is None or not args.max_cost >= 0:
        msg = "--max-cost must be a number of USD, 0 or more"
        raise SetupError(msg)
    if not args.notes.is_dir():
        msg = f"--notes {args.notes} is not a folder"
        raise SetupError(msg)
    patterns = list(args.paths)
    _check_paths(args.notes, patterns)
    selection: tuple[str, ...] | None = None
    range_base: str | None = None
    range_head: str | None = None
    deleted: tuple[str, ...] = ()
    if args.range_spec is not None:
        try:
            selected = select_by_range(args.notes, args.range_spec, patterns)
        except RangeError as exc:
            raise SetupError(str(exc)) from None
        range_base, range_head = selected.base, selected.head
        selection, deleted = selected.changed, selected.deleted
    if args.sources is not None and not args.sources.is_dir():
        msg = f"--sources {args.sources} is not a folder"
        raise SetupError(msg)
    live_model = asks_for_openrouter(args.model)
    names = [*(MODEL_NAMES if live_model else ()), *(ONLINE_NAMES if args.online else ())]
    if names:
        try:
            result = load_env_file(ENV_FILE, names, environ)
        except EnvFileError as exc:
            raise SetupError(str(exc)) from None
        _warn_about_env_file(result, names)
    try:
        config = load_config()
        spec = parse_model_spec(args.model)
        spec, origin = resolve_openrouter_id(spec, environ, config.model.default)
        refuse_key_as_model_id(spec, environ)
    except (ConfigError, ModelSpecError) as exc:
        raise SetupError(str(exc)) from None
    if spec.kind == "openrouter" and origin != "--model":
        _warn(f"model {spec.model_id} (from {origin})")
    return Settings(
        notes=args.notes,
        patterns=patterns,
        spec=spec,
        model_origin=origin,
        sources=args.sources,
        online=bool(args.online),
        out=args.out,
        max_cost=float(args.max_cost),
        resume=args.resume,
        config=config,
        ci=bool(args.ci),
        range_base=range_base,
        range_head=range_head,
        selection=selection,
        deleted=deleted,
    )


def _model(settings: Settings, environ: Mapping[str, str]) -> tuple[BaseChatModel, Price]:
    if settings.spec.is_fake:
        return FAKE_MODEL_FACTORY(settings.spec, settings.notes), Price(
            input_per_mtok=0, output_per_mtok=0
        )
    model_config = settings.config.model
    price = model_config.prices.get(settings.spec.model_id)
    if price is None:
        msg = (
            f"no list price for {settings.spec.model_id} in src/nuthatch/defaults.toml "
            "([model.prices]); every request and the cost cap need it as the price ceiling"
        )
        raise SetupError(msg)
    try:
        model = openrouter_model(
            settings.spec.model_id,
            max_price=price,
            api_key=environ.get(OPENROUTER_KEY_ENV),
            http_async_client=OPENROUTER_HTTP_CLIENT() if OPENROUTER_HTTP_CLIENT else None,
            timeout_s=model_config.timeout_s,
            temperature=model_config.temperature,
            max_output_tokens=model_config.max_output_tokens,
            providers_only=model_config.providers_only,
            providers_ignore=model_config.providers_ignore,
        )
    except MissingApiKeyError as exc:
        raise SetupError(str(exc)) from None
    return model, price


def _host_headers(settings: Settings, environ: Mapping[str, str]) -> dict[str, dict[str, str]]:
    if not settings.online:
        return {}
    headers: dict[str, dict[str, str]] = {}
    token = environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers[GITHUB_API_HOST] = {"Authorization": f"Bearer {token}"}
    nvd_key = environ.get("NVD_API_KEY", "").strip()
    if nvd_key:
        headers[NVD_API_HOST] = {"apiKey": nvd_key}
    return headers


def _run_id(settings: Settings, now: datetime) -> str:
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}-{settings.digest[:6]}"


def _check_resume(run_dir: Path, settings: Settings) -> RunInfo:
    record = run_dir / "run.json"
    if not record.is_file():
        msg = f"no run to resume at {run_dir}"
        raise SetupError(msg)
    try:
        info = RunInfo.model_validate_json(record.read_text(encoding="utf-8"))
    except ValueError:
        msg = f"{record} is not a run record"
        raise SetupError(msg) from None
    if info.config_digest != config_digest(settings.config):
        msg = (
            f"run {info.run_id} can't be resumed: nuthatch's defaults (src/nuthatch/defaults.toml) "
            "have changed since it started, for example through an update; start a new run"
        )
        raise SetupError(msg)
    if info.settings_digest != settings.digest:
        msg = (
            f"run {info.run_id} was started with other settings; resume it with the same --notes, "
            "--paths, --range, --model, --sources and --online"
        )
        raise SetupError(msg)
    return info


def exit_code_for(result: RunResult, *, ci: bool = False) -> int:
    """The run's exit code. With ``--ci`` only a setup error fails, so a job never blocks."""
    if ci:
        return EXIT_SETUP if result.stop_reason == "model_setup" else EXIT_OK
    codes = [EXIT_OK]
    if result.rejected or result.parse_errors or result.section_errors:
        codes.append(EXIT_FINDINGS)
    if result.stop_reason == "model_setup":
        codes.append(EXIT_SETUP)
    if result.stop_reason == "cost_cap":
        codes.append(EXIT_COST_CAP)
    return max(codes)


def _print_summary(info: RunInfo, result: RunResult, run_dir: Path) -> None:
    numbers = counts(result)
    statuses = Counter(e.status for e in result.entries)
    verdicts = Counter(verdict.verdict for verdict in result.verdicts)
    print(f"run {info.run_id}: {info.model}, {result.notes} notes, {numbers['claims']} claims")
    print("  " + ", ".join(f"{status} {statuses.get(status, 0)}" for status in STATUSES))
    print("  verdicts: " + ", ".join(f"{v} {verdicts.get(v, 0)}" for v in VERDICTS))
    print(
        f"  rejected {numbers['rejected_claims']}, parse errors {numbers['parse_errors']}, "
        f"failed model calls {numbers['section_errors']}, cost {result.cost_usd:.4f} USD"
    )
    if result.stop_message:
        print(f"  stopped early: {result.stop_message}")
    print(f"  pack: {run_dir / 'pack.yaml'}")
    print(f"  summary: {run_dir / 'summary.md'}")


def _run_until_ctrl_c[T](main: Coroutine[Any, Any, T]) -> T:
    """``asyncio.run``, except that only the first Ctrl-C counts while ``main`` cleans up after it.

    asyncio cancels ``main`` on the first one too, but raises ``KeyboardInterrupt`` on the next,
    wherever the event loop happens to be. Then a task can lose its next step, or the checkpoint
    database is never closed, and the process waits forever for that task or the database's thread.
    A Ctrl-C more than ``CLEAN_UP_S`` later counts again, in case the clean-up is stuck.
    """
    with asyncio.Runner() as runner:
        loop = runner.get_loop()
        task = loop.create_task(main)
        counted: list[float] = []

        def stop() -> None:
            if counted and loop.time() - counted[-1] < CLEAN_UP_S:
                return
            if counted and task.done():  # what is left is asyncio's own clean-up
                raise KeyboardInterrupt
            counted.append(loop.time())
            task.cancel()

        if _handles_ctrl_c():
            with suppress(NotImplementedError):  # Windows: Ctrl-C raises, as in any script
                loop.add_signal_handler(signal.SIGINT, stop)
        try:
            return loop.run_until_complete(task)
        except asyncio.CancelledError:
            if not task.cancelling():
                raise
            raise KeyboardInterrupt from None


def _handles_ctrl_c() -> bool:
    """False in a thread and where the caller ignores or handles Ctrl-C itself (as asyncio does)."""
    return (
        threading.current_thread() is threading.main_thread()
        and signal.getsignal(signal.SIGINT) is signal.default_int_handler
    )


@contextmanager
def _ctrl_c_ignored() -> Generator[None]:
    """For the moment in which an interrupted run writes its record."""
    if not _handles_ctrl_c():
        yield
        return
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler)


def _run(args: argparse.Namespace) -> int:
    environ = os.environ  # the CLI copies unlocked .env names into its own environment
    try:
        settings = resolve_settings(args, environ)
        if settings.spec.is_fake and not settings.online:
            block_network()  # a fake, offline run must never reach the network
        model, price = _model(settings, environ)
        now = utc_now()
        run_id = settings.resume or _run_id(settings, now)
        run_dir = settings.out / run_id
        previous = _check_resume(run_dir, settings) if settings.resume else None
    except SetupError as exc:
        _warn(str(exc))
        return EXIT_SETUP
    if settings.sources is None and not settings.online:
        _warn("no --sources and not --online: every lookup will be unclear / no_source")

    started = time.perf_counter()
    http = HttpClient(
        settings.config.http,
        settings.config.rate_limit,
        online=settings.online,
        sources=settings.sources,
        cache_dir=run_dir / "cache",
        host_headers=_host_headers(settings, environ),
        transport_factory=HTTP_TRANSPORT_FACTORY,
    )
    atlas = AtlasSource(http, settings.config.atlas, settings.config.http.size_cap("atlas"))
    info = RunInfo(
        run_id=run_id,
        tool=f"nuthatch {__version__}",
        started_at=previous.started_at if previous else now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        checked_on=previous.checked_on if previous else now.date().isoformat(),
        notes_dir=str(settings.notes),
        notes_sha=notes_sha(settings.notes),
        selection=settings.patterns,
        range_base=settings.range_base,
        range_head=settings.range_head,
        model=str(settings.spec),
        model_origin=settings.model_origin,
        online=settings.online,
        ci=settings.ci,
        sources=str(settings.sources) if settings.sources else None,
        max_cost_usd=settings.max_cost,
        settings_digest=settings.digest,
        config_digest=config_digest(settings.config),
        atlas_release=atlas.pin.release,
        atlas_synthetic_pin=atlas.synthetic,
    )
    write_run_record(run_dir, info)

    async def go() -> tuple[RunResult | None, bool]:
        ledger = run_dir / LEDGER_FILE
        if settings.resume:
            count_open_calls(ledger)
        meter = CostMeter(
            settings.max_cost,
            price,
            settings.config.model.max_output_tokens,
            read_ledger(ledger) if settings.resume else [],
            ledger=ledger,
        )
        deps = RunDeps(
            notes_dir=settings.notes,
            patterns=settings.patterns,
            allowlist=settings.selection,
            deleted=settings.deleted,
            model=model,
            model_name=str(settings.spec),
            http=http,
            atlas=atlas,
            meter=meter,
            run_dir=run_dir,
            info=info,
        )
        try:
            outcome = await run_graph(
                deps, resume=bool(settings.resume), concurrency=settings.config.model.concurrency
            )
        finally:
            await http.aclose()
        return outcome.result, outcome.already_finished

    try:
        result, already_finished = _run_until_ctrl_c(go())
    except KeyboardInterrupt:
        with _ctrl_c_ignored():
            info.state = "interrupted"
            info.exit_code = EXIT_INTERRUPTED
            info.duration_s = round(time.perf_counter() - started, 3)
            write_run_record(run_dir, info)
            count_open_calls(run_dir / LEDGER_FILE)
            _warn(
                f"interrupted: continue with the same command plus --resume {run_id} "
                "(finished steps are not repeated)"
            )
        return EXIT_INTERRUPTED
    if already_finished or result is None:
        _warn(f"run {run_id} has already finished; nothing to resume")
        return EXIT_SETUP
    if settings.range_base and settings.range_head and not settings.selection:
        info.state = "finished"
        info.exit_code = EXIT_OK
        info.finished_at = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        info.duration_s = round(time.perf_counter() - started, 3)
        write_outputs(run_dir, info, result)
        print(
            f"run {run_id}: no notes to check in {settings.range_base[:12]}.."
            f"{settings.range_head[:12]}"
            + (
                "; deleted: " + ", ".join(escape_excerpt(path, 200) for path in settings.deleted)
                if settings.deleted
                else "; nothing changed"
            )
        )
        return EXIT_OK
    code = exit_code_for(result, ci=settings.ci)
    info.state = result.stop_reason or "finished"
    info.exit_code = code
    info.finished_at = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
    info.duration_s = round(time.perf_counter() - started, 3)
    if result.stop_reason == "model_setup":
        info.errors.append(result.stop_message)
    write_outputs(run_dir, info, result)
    _print_summary(info, result, run_dir)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "run":
        return _run(args)
    return EXIT_SETUP  # pragma: no cover - argparse enforces the subcommand


if __name__ == "__main__":
    sys.exit(main())
