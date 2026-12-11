"""Selection by git range: ``--range BASE..HEAD`` over a local checkout (spec, Inputs and outputs).

The checkout is read-only: the module runs ``git rev-parse``, ``git diff --name-only``,
``git diff HEAD --name-only`` and ``git ls-files -v`` for the dirty check, nothing else. No
checkout switch, no fetch.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from gitnotes import GitNotes, git

from nuthatch.notes.range import RangeError, select_by_range


def test_changed_and_deleted_notes_come_from_the_two_commits(git_notes: GitNotes) -> None:
    selection = select_by_range(git_notes.notes, f"{git_notes.base}..{git_notes.head}")
    assert (selection.base, selection.head) == (git_notes.base, git_notes.head)
    # AMR: the added note, the modified note and the new name of the renamed note, nothing else.
    assert selection.changed == git_notes.changed
    assert selection.deleted == git_notes.deleted
    # Non-Markdown files in the same range are not notes.
    assert "attachment.txt" not in selection.changed
    assert "gone.txt" not in selection.deleted


def test_refs_come_back_as_full_shas(git_notes: GitNotes) -> None:
    selection = select_by_range(git_notes.notes, f"{git_notes.base[:8]}..HEAD")
    assert selection.base == git_notes.base
    assert selection.head == git_notes.head
    assert len(selection.base) == len(selection.head) == 40
    assert selection.changed == git_notes.changed


def test_paths_narrow_the_changed_and_the_deleted_list(git_notes: GitNotes) -> None:
    narrowed = select_by_range(
        git_notes.notes, f"{git_notes.base}..{git_notes.head}", ["modified.md"]
    )
    assert (narrowed.changed, narrowed.deleted) == (("modified.md",), ())
    deleted = select_by_range(
        git_notes.notes, f"{git_notes.base}..{git_notes.head}", ["deleted.md"]
    )
    assert (deleted.changed, deleted.deleted) == ((), ("deleted.md",))
    everything = select_by_range(
        git_notes.notes, f"{git_notes.base}..{git_notes.head}", ["**/*.md"]
    )
    assert everything.changed == git_notes.changed


def test_patterns_that_match_notes_but_nothing_changed_select_nothing(
    git_notes: GitNotes,
) -> None:
    selection = select_by_range(
        git_notes.notes, f"{git_notes.base}..{git_notes.head}", ["untouched.md"]
    )
    assert (selection.base, selection.head) == (git_notes.base, git_notes.head)
    assert (selection.changed, selection.deleted) == ((), ())


def test_head_must_be_the_checkout(git_notes: GitNotes) -> None:
    git(git_notes.repo, "checkout", "-q", git_notes.base)
    with pytest.raises(RangeError) as refused:
        select_by_range(git_notes.notes, f"{git_notes.base}..{git_notes.head}")
    message = str(refused.value)
    assert git_notes.head[:12] in message
    assert "HEAD" in message


def test_a_dirty_selected_note_is_refused_with_its_path(git_notes: GitNotes) -> None:
    path = git_notes.notes / "modified.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nAn uncommitted line.\n", encoding="utf-8")
    with pytest.raises(RangeError) as refused:
        select_by_range(git_notes.notes, f"{git_notes.base}..{git_notes.head}")
    message = str(refused.value)
    assert "modified.md" in message
    assert "renamed-new.md" not in message


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_selected_note_hidden_from_diff_by_an_index_flag_is_refused(
    git_notes: GitNotes, flag: str
) -> None:
    # Both flags keep the note out of ``git diff HEAD``, so the dirty check cannot see it.
    git(git_notes.repo, "update-index", flag, "notes/modified.md")
    path = git_notes.notes / "modified.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nAn uncommitted line.\n", encoding="utf-8")
    with pytest.raises(RangeError) as refused:
        select_by_range(git_notes.notes, f"{git_notes.base}..{git_notes.head}")
    message = str(refused.value)
    assert "modified.md" in message
    assert "renamed-new.md" not in message
    assert flag.lstrip("-") in message


def test_a_note_hidden_by_both_index_flags_is_refused(git_notes: GitNotes) -> None:
    # Git reports a note that carries both flags as lowercase ``s``, not ``S`` or ``h``.
    git(git_notes.repo, "update-index", "--assume-unchanged", "notes/modified.md")
    git(git_notes.repo, "update-index", "--skip-worktree", "notes/modified.md")
    path = git_notes.notes / "modified.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nAn uncommitted line.\n", encoding="utf-8")
    with pytest.raises(RangeError) as refused:
        select_by_range(git_notes.notes, f"{git_notes.base}..{git_notes.head}")
    message = str(refused.value)
    assert "modified.md" in message
    assert "renamed-new.md" not in message
    assert "assume-unchanged and skip-worktree" in message


def test_renames_are_found_even_when_the_repository_disables_rename_detection(
    git_notes: GitNotes,
) -> None:
    git(git_notes.repo, "config", "diff.renames", "false")
    selection = select_by_range(git_notes.notes, f"{git_notes.base}..{git_notes.head}")
    assert selection.changed == git_notes.changed
    assert selection.deleted == git_notes.deleted
    assert "renamed-old.md" not in selection.deleted


def test_a_dirty_note_outside_the_selection_is_fine(git_notes: GitNotes) -> None:
    path = git_notes.notes / "untouched.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nAn uncommitted line.\n", encoding="utf-8")
    selection = select_by_range(git_notes.notes, f"{git_notes.base}..{git_notes.head}")
    assert selection.changed == git_notes.changed


@pytest.mark.parametrize("spec", ["main", "..", "a...b", "a..b..c", "HEAD..", "-o..HEAD"])
def test_a_range_that_is_not_base_dot_dot_head_is_refused(git_notes: GitNotes, spec: str) -> None:
    with pytest.raises(RangeError) as refused:
        select_by_range(git_notes.notes, spec)
    assert "BASE..HEAD" in str(refused.value)


def test_an_unknown_rev_is_refused(git_notes: GitNotes) -> None:
    with pytest.raises(RangeError) as refused:
        select_by_range(git_notes.notes, f"no-such-ref..{git_notes.head}")
    assert "no-such-ref" in str(refused.value)


def test_a_folder_that_is_not_a_git_checkout_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RangeError) as refused:
        select_by_range(tmp_path, "main..HEAD")
    assert "git" in str(refused.value)
