# ADR 0003: nuthatch is the automatic fact check in the research flow

Status: accepted (David, 3 December 2026, planning chat). Supersedes ADR 0001.

## Context

The research flow was rebuilt on 2 December 2026. Research bots (Grok-based) write notes through
pull requests into the private research repository, and a fixed workflow there merges them when the
repository's gate passes. Every note carries `status: unverified | verified`, which replaces the old
review fields and the promotion step. David reads the findings as short chat messages and reacts
with emojis; he doesn't review the research repository, pull request diffs or single facts, and
nobody asks him about a fact unless he asked for it. The old Wren bot is gone; the own research agent
(magpie) is frozen.

The original plan for nuthatch assumed the opposite: a pack that David reviews, a review step that
waits for his decision on every correction, a delta request he passes on, and an evaluation whose
labels are his verdicts on single claims (ADR 0001). The research flow needs none of that. It needs
a check that runs on its own after a merge and says which notes can be marked `verified`.

## Decision

1. **Note verdict.** nuthatch gives each checked note one of three verdicts:
   - `verified`: at least one hard fact in the note was decided, every decided hard fact is
     `verified`, and no claim of the note is `contradicted` or `unclear` for a reason other than
     `not_checked`. Descriptions, examples and other prose ride along: nuthatch doesn't check them in
     V1, and they don't block. (David chose this over a strict rule under which a note with any
     unchecked prose stays `unverified`.)
   - `not_verified`: a claim is `contradicted`, or `unclear` with reason `unreachable`,
     `secondary_only`, `ambiguous` or `no_source`.
   - `no_verdict`: nothing in the note was decided (only prose, only `not_checked` claims, a
     `decision` note), or the note failed to parse, its extraction failed or the run didn't reach it.

   Hard facts are claims of the types `identifier`, `severity`, `weakness`, `version`, `date`,
   `product` and `taxonomy`. A hard-fact claim that names no advisory, in a note whose frontmatter
   names none either, has nothing to be compared with: from V1.1 it is `unclear` / `not_checked`,
   not `no_source`, and so neutral. `no_source` stays for an advisory the note names that no
   primary source has, or a field no primary source states, and it blocks: an invented CVE ID must
   not end up `verified`. (David, 3 December 2026, after the first live run: 114 of its 116
   `no_source` claims named no advisory.) `new_finding` entries never block: an official fact the note lacks is
   not an error, and a primary-source conflict the note doesn't record is recorded next to a claim
   that is itself `verified`. nuthatch never picks a winner between primary sources and never sets a
   note back to `unverified`.
2. **nuthatch stays read-only.** It never writes to the notes checkout and never calls GitHub with
   write access. It writes the verdicts into its run folder (`verdicts.json`). A workflow in the
   research repository runs nuthatch on the notes a merge to `main` changed and opens a pull request
   that sets `status: verified` on the notes nuthatch lifted. That pull request goes through the
   research repository's gate and auto-merge like any bot content pull request. The workflow lives
   in the research repository, not here.
3. **Live runs in the workflow.** The workflow runs with `--model openrouter --online`. The OpenRouter
   key is an Actions secret of the research repository, zero data retention is enforced as in every
   live run, the cost cap stays per run (default 0.50 USD), and a monthly limit sits on the OpenRouter
   key. `GITHUB_TOKEN` stays read-only for public data. Run folders become workflow artifacts of the
   private research repository and never reach this repository. Coding agents still never run live
   models or live fetches.
4. **The plan is cleaned up.**
   - Dropped: the review step with its interrupt, the delta request, the German summary, blind
     adjudication, the holdout set and its guard, the gold import with overlays, agreement with Wren
     as a metric, and source snapshots in Wren's manifest format.
   - Moved: selection by git range (`--range`) from V3 to V1.1.
   - New milestone V1.1: range selection, note verdicts, a CI mode, the research rules below, a
     release for the workflow to install.
   - V2 only if V1.1 isn't enough (the trigger is below). If it comes, it brings cited-URL evidence,
     passages and the judge, and an evaluation on planted errors only; their labels come from the
     planting script, so nobody labels single claims.
   - V3 is dropped.
5. **Only hard facts are extracted** (David, 3 December 2026). From V1.1 the extraction asks only
   for the hard-fact types; prose isn't extracted, because nothing checks it before V2 and it never
   decides a verdict. In the first live run 84 % of the claims were prose, and their extraction was
   most of the cost and time. Prose extraction returns with the judge in V2.
6. **Research rules.** The research flow treats exact bounty amounts and the dates of events and
   competitions as unimportant. nuthatch doesn't extract them: the `scope_payout` claim type leaves
   the extraction, and event dates are out of the extraction prompt. Local taxonomy codes (`GRN-*`)
   are allowed in the notes; nuthatch lists them as `not_checked` instead of rejecting them.

## Consequences

- David spends no time on single facts, and nuthatch never asks him anything.
- `verified` now means "the hard facts hold and nothing contradicts them". The prose in a verified
  note is unchecked unless David confirmed it with a reaction. The research flow's handoff described
  stricter behaviour for descriptions and examples; it is updated to this decision.
- Most new notes are mostly prose (what a technique is, how it works, examples, defences). Many of
  them will get `no_verdict`. The share of `no_verdict` notes over the first weeks decides whether V2
  is needed.
- "Measured, not asserted" now rests on planted errors and synthetic fixtures. There are no numbers
  against human labels.
- The old Wren packs and raw-copy exports stay private and unused by nuthatch.
- The research flow was supposed to start without nuthatch and still does: nothing here blocks it.

## Open points

- A note without a single decided hard fact gets `no_verdict`, not `verified`. This follows from
  "at least one hard fact" in decision 1, which the planning chat added; David can still change it.
- Which identity the status pull requests use is the research repository's decision.
