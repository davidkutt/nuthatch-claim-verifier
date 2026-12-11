"""A throwaway git notes checkout for the range tests (``tests/notes/test_range.py``, ``test_cli``).

Dev-only: tests import this module by name (``tools`` is on their import path, like ``golden``).

Two commits: one note added, one modified, one renamed, one deleted, plus an untouched note and
two files that are not Markdown notes. The notes live in ``repo/notes`` so a path the range
returns must be relative to ``--notes``, not to the repository root.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

MODIFIED_NOTE = "# Modified note\n\nThe fernhollow research note was published in 2099-05.\n"
MODIFIED_CLAIMS = """- first_line: 3
  last_line: 3
  quote: published in 2099-05
  text: The fernhollow research note was published in 2099-05.
  type: date
  value: {kind: published, date: 2099-05}
"""


@dataclass(frozen=True)
class GitNotes:
    repo: Path
    notes: Path
    base: str
    head: str
    changed: tuple[str, ...]
    deleted: tuple[str, ...]


def git(repo: Path, *args: str) -> str:
    """Run git in a test repository (fixed subcommands, local identity, no user config needed)."""
    binary = shutil.which("git")
    if binary is None:
        msg = "the range tests need git"
        raise RuntimeError(msg)
    identity = [
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "init.defaultBranch=main",
    ]
    done = subprocess.run(  # noqa: S603 - fixed git subcommands in a temporary repository
        [binary, "-C", str(repo), "-c", "core.fsmonitor=false", *identity, *args],
        capture_output=True,
        check=True,
        text=True,
    )
    return done.stdout.strip()


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def build_git_notes(tmp_path: Path) -> GitNotes:
    repo = tmp_path / "repo"
    notes = repo / "notes"
    notes.mkdir(parents=True)
    git(repo, "init", "-q")
    write(notes, "modified.md", MODIFIED_NOTE)
    write(notes, "modified.claims.yaml", MODIFIED_CLAIMS)
    write(notes, "renamed-old.md", "# Renamed note\n")
    write(notes, "deleted.md", "# Deleted note\n")
    write(notes, "untouched.md", "# Untouched note\n")
    write(notes, "attachment.txt", "not a note\n")
    write(notes, "gone.txt", "not a note either\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "one")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "mv", "notes/renamed-old.md", "notes/renamed-new.md")
    git(repo, "rm", "-q", "notes/deleted.md")
    git(repo, "rm", "-q", "notes/gone.txt")
    write(notes, "added.md", "# Added note\n")
    write(notes, "modified.md", MODIFIED_NOTE + "\n## Update\n\nThe note gained a section.\n")
    write(notes, "attachment.txt", "still not a note, changed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "two")
    head = git(repo, "rev-parse", "HEAD")
    return GitNotes(
        repo=repo,
        notes=notes,
        base=base,
        head=head,
        changed=("added.md", "modified.md", "renamed-new.md"),
        deleted=("deleted.md",),
    )
