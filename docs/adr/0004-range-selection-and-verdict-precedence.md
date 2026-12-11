# ADR 0004: Range selection with `--paths`, and which verdict wins for a note not fully checked

Status: accepted (David, 11 December 2026, while V1.1 was built). Refines ADR 0003, decision 1.

## Context

V1.1 adds `--range <base>..<head>`, which selects the notes a merge changed, and keeps `--paths`,
which narrows the selection. The brief made a `--paths` selection that matches no note a setup error,
because David's first live run on 25 November 2026 matched nothing and finished with exit 0 without
anyone noticing. It also made a range without changed notes a normal run, because a merge that
touches no note is normal. It left open what happens when both are given and the result is empty.

ADR 0003 defines the three note verdicts. A note can meet the conditions of two of them at once: a
claim of one section is `contradicted`, and another section failed extraction or was not reached
before the cost cap stopped the run. The ADR doesn't say which verdict wins then, nor how the
`no_verdict` reasons rank when several apply.

## Decision

1. **`--range` with `--paths`.** If the globs match no note in the checkout at all, it is the same
   setup error as `--paths` alone (exit 2; the message names the globs and says they are relative to
   `--notes`). If they match notes but none of them changed in the range, it is the normal empty
   selection: exit 0, one printed line, an empty `verdicts.json`. An absolute path in `--paths` is a
   setup error with or without `--range`.
2. **`no_verdict` wins.** A note that failed to parse, waits for David's decision, had a section that
   failed extraction or was not reached before the run stopped is `no_verdict` with that reason, even
   if it also has a `contradicted` claim or an `unclear` claim that would block it. `not_verified` is
   only for a note that was checked in full. The reasons rank `parse_error`, `decision_note`,
   `extraction_failed`, `not_reached`, `no_hard_fact`. The claims themselves stay in `report.json`,
   `summary.md` and the entry's `blocking` list as before.
3. **What counts as decided.** `hard_facts` in `verdicts.json` counts the hard-fact claims decided as
   `verified` or `contradicted`. A note whose hard facts are all `unclear` / `not_checked` is
   `no_verdict` / `no_hard_fact`, as ADR 0003 decision 1 already implies ("at least one hard fact
   decided").

## Consequences

- A typo in a glob fails the run in both modes, so a run that checks nothing by mistake can't pass
  unnoticed again. The research workflow passes no `--paths` and is not affected.
- The workflow lifts only notes whose verdict is `verified`, so for it `no_verdict` and
  `not_verified` lead to the same action: the note keeps its status. The verdict says why: a note not
  checked in full shows that, rather than a verdict based on part of it. A contradiction in such a
  note is still listed in `blocking` and in the report.
- The share of `no_verdict` notes, which decides whether V2 is needed (ADR 0003), includes notes the
  run did not finish. A run that hits the cost cap or fails sections raises that share; the reasons
  in `verdicts.json` keep these cases apart from notes without a decided hard fact.
