"""Selection by git range (V1.1 brief, deliverable 1: ``--range BASE..HEAD``).

The checkout is read-only: this module runs ``git rev-parse --verify``, ``git diff --name-only
--relative --diff-filter=AMR --find-renames`` and ``--diff-filter=D --find-renames``, one
``git diff HEAD --name-only`` and one ``git ls-files -v`` for the dirty check, nothing else. No
checkout switch, no fetch, no write to the notes repository; ``--relative`` makes every path
relative to ``--notes``, and ``GIT_OPTIONAL_LOCKS=0`` keeps git from taking locks in a checkout it
only reads. ``--find-renames`` makes a renamed note the same on every machine, whatever the
repository's ``diff.renames`` configuration says. Only ``*.md`` files outside hidden folders are
notes.

The notes are read from the working tree, so a range only makes sense on its head commit without
uncommitted changes to a selected note. Anything else raises ``RangeError``, which the CLI turns
into a setup error (exit 2). ``--paths`` narrows the changed and the deleted list; globs that match
notes but nothing changed in the range select nothing, which is a normal empty selection.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict

from nuthatch.excerpt import escape_excerpt
from nuthatch.notes.loader import matches_patterns

RANGE_HINT = "--range takes BASE..HEAD, for example 'main..HEAD'"
_TIMEOUT_S = 30
_REV = re.compile(r"[A-Za-z0-9_./^~@{}-]+")
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class RangeError(ValueError):
    """The range or the checkout cannot be used (the CLI reports it as a setup error)."""


class RangeSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base: str
    """The range's base commit as a full SHA."""
    head: str
    """The range's head commit as a full SHA; the checkout is on it."""
    changed: tuple[str, ...] = ()
    """Notes added, modified or renamed in the range, relative to the notes folder."""
    deleted: tuple[str, ...] = ()
    """Notes deleted in the range (listed in the report, never checked)."""


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    binary = shutil.which("git")
    if binary is None:
        msg = "--range needs git; install it to select notes by range"
        raise RangeError(msg)
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(  # noqa: S603 - fixed git subcommands, no shell
            [binary, "-C", str(root), "-c", "core.fsmonitor=false", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_S,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"--range: git {args[0]} could not run ({type(exc).__name__})"
        raise RangeError(msg) from None


def _named(text: str, limit: int = 80) -> str:
    return escape_excerpt(text, limit)


def split_range(spec: str) -> tuple[str, str]:
    """``BASE..HEAD`` as two revisions. Anything else raises ``RangeError``."""
    base, marker, head = spec.partition("..")
    if (
        not marker
        or not base
        or not head
        or spec.count("..") != 1
        or any(
            rev.startswith((".", "-")) or rev.endswith(".") or not _REV.fullmatch(rev)
            for rev in (base, head)
        )
    ):
        msg = f"--range {_named(spec)!r}: {RANGE_HINT}"
        raise RangeError(msg)
    return base, head


def _commit(root: Path, rev: str) -> str:
    done = _git(root, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}")
    sha = done.stdout.strip()
    if done.returncode != 0 or not _SHA.fullmatch(sha):
        msg = f"--range: {_named(rev)!r} is not a commit in {root}"
        raise RangeError(msg)
    return sha


def _is_note(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return path.endswith(".md") and not any(part.startswith(".") for part in parts)


def _diff(root: Path, base: str, head: str, diff_filter: str) -> tuple[str, ...]:
    done = _git(
        root,
        "diff",
        "--name-only",
        "--relative",
        "--no-color",
        "-z",
        f"--diff-filter={diff_filter}",
        "--find-renames",
        base,
        head,
        "--",
    )
    if done.returncode != 0:
        msg = f"--range: git diff failed ({_named(done.stderr.strip(), 300)})"
        raise RangeError(msg)
    found = (part for part in done.stdout.split("\0") if part)
    return tuple(path for path in dict.fromkeys(found) if _is_note(path))


_HIDDEN_FLAGS = {
    "h": "assume-unchanged",
    "S": "skip-worktree",
    "s": "assume-unchanged and skip-worktree",
}
"""``git ls-files -v`` tags that keep a note out of ``git diff HEAD``: ``S`` is skip-worktree, and
``git ls-files -v`` lowercases the tag of a file that is assume-unchanged, so a note with both flags
is ``s``."""


def _dirty(root: Path, paths: Sequence[str]) -> tuple[str, ...]:
    """The selected notes with uncommitted changes (staged or not) in the working tree."""
    if not paths:
        return ()
    literals = [f":(literal){path}" for path in paths]
    done = _git(
        root, "diff", "--name-only", "--relative", "--no-color", "-z", "HEAD", "--", *literals
    )
    if done.returncode != 0:
        msg = f"--range: git diff failed ({_named(done.stderr.strip(), 300)})"
        raise RangeError(msg)
    reported = set(done.stdout.split("\0"))
    return tuple(path for path in paths if path in reported)


def _hidden(root: Path, paths: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """The selected notes whose index flag makes git report their working-tree content as clean.

    ``assume-unchanged`` and ``skip-worktree`` leave a modified file out of ``git diff HEAD``, so
    the worktree can differ from ``<head>`` without the dirty check seeing it. The flag itself is
    the evidence: it says the working-tree content is not to be trusted, and a sparse checkout can
    leave such a note absent altogether.
    """
    if not paths:
        return ()
    literals = [f":(literal){path}" for path in paths]
    done = _git(root, "ls-files", "-v", "-z", "--", *literals)
    if done.returncode != 0:
        msg = f"--range: git ls-files failed ({_named(done.stderr.strip(), 300)})"
        raise RangeError(msg)
    wanted = set(paths)
    flags: dict[str, str] = {}
    for record in done.stdout.split("\0"):
        # Each record is "<tag> <path>", the tag being one character and a space.
        if len(record) > 2 and record[0] in _HIDDEN_FLAGS and record[2:] in wanted:
            flags[record[2:]] = _HIDDEN_FLAGS[record[0]]
    return tuple((path, flags[path]) for path in paths if path in flags)


def select_by_range(root: Path, spec: str, patterns: Sequence[str] = ()) -> RangeSelection:
    """The notes under ``root`` that ``BASE..HEAD`` changed, narrowed by ``--paths`` globs.

    Raises ``RangeError`` for an unreadable range, a checkout that isn't on ``<head>``, or changes
    to a selected note that are not committed.
    """
    base_rev, head_rev = split_range(spec)
    top = _git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or not top.stdout.strip():
        msg = f"--range needs a git checkout: {root} is not inside a git repository"
        raise RangeError(msg)
    base = _commit(root, base_rev)
    head = _commit(root, head_rev)
    current = _commit(root, "HEAD")
    if current != head:
        msg = (
            f"--range: the checkout's HEAD is {current[:12]}, not {_named(head_rev)!r} "
            f"({head[:12]}); the notes are read from the working tree, so check that commit out"
        )
        raise RangeError(msg)
    changed = tuple(
        path for path in _diff(root, base, head, "AMR") if matches_patterns(path, patterns)
    )
    deleted = tuple(
        path for path in _diff(root, base, head, "D") if matches_patterns(path, patterns)
    )
    hidden = _hidden(root, changed)
    if hidden:
        msg = (
            "--range: these selected notes carry an index flag that hides their changes: "
            + ", ".join(f"{_named(path, 200)} ({flag})" for path, flag in hidden)
            + "; clear it (git update-index --no-assume-unchanged / --no-skip-worktree), "
            "the notes are read from the working tree"
        )
        raise RangeError(msg)
    dirty = _dirty(root, changed)
    if dirty:
        msg = (
            "--range: these selected notes have uncommitted changes: "
            + ", ".join(_named(path, 200) for path in dirty)
            + "; commit or stash them, the notes are read from the working tree"
        )
        raise RangeError(msg)
    return RangeSelection(base=base, head=head, changed=changed, deleted=deleted)
