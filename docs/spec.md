# nuthatch spec

Status: draft, 23 November 2026. Written in the planning chat before V1; V1 added what the build
decided (claim values, comparison details, run folder, resume) and ADR 0002. Reworked on 3 December
2026 for the rebuilt research flow (ADR 0003): note verdicts and a CI mode in V1.1, no review step,
no evaluation against human labels. Updated on 11 December 2026 with what the V1.1 build decided
(ADR 0004). Parts marked V1.1 are built; parts marked V2 describe planned behaviour.

## Purpose

Check research notes claim by claim against primary sources, the way a careful reviewer would, and
say for each claim what holds, what a primary source contradicts, which official facts are missing,
and what can't be settled without guessing. The output is a verification pack and, from V1.1, a
verdict per note; the verifier never edits notes.

The notes are David's private Markdown knowledge base on AI security and bug bounty work. Research
bots (Grok-based) write notes through pull requests into the research repository, and a workflow
there merges them when the repository's gate passes. Every note carries `status: unverified |
verified`. David reads the findings in chat; he doesn't review the repository, pull request diffs or
single facts. nuthatch is the automatic fact check (ADR 0003): after a merge, a workflow in the
research repository runs it on the notes that changed and marks a note `verified` when nuthatch
confirms its hard facts and nothing contradicts them.

- **Different model family** than the research bots, so its mistakes don't line up with theirs.
- **Code where code can decide.** Advisory IDs, scores, CWEs, versions and dates come from official
  APIs and are compared by code. An LLM judges only wording (V2).
- **Measured.** Planted errors in copies of real notes give numbers without anybody labelling single
  claims: how many wrong facts it catches, how often it cries wolf, how often it says "unclear",
  what it costs.

A woodpecker taps bark to find hollow wood. Same job.

## Inputs and outputs

**Input:** a local checkout of the notes repository (read-only), a selection of notes (paths, or
from V1.1 the notes changed in a git range such as a merge of a research PR), and a model. The run
records the checkout's commit SHA. The verifier never writes to that checkout and never talks to
GitHub with write access.

**Selection:**

- `--paths` takes globs relative to `--notes`. An absolute path is a setup error, and so are globs
  that match no note in the checkout, with or without `--range` (ADR 0004).
- `--range <base>..<head>` (V1.1) selects the Markdown notes added, modified or renamed between two
  commits (read-only `git diff --name-only --relative --diff-filter=AMR --find-renames`; no checkout
  switch, no fetch). Notes deleted in the range are listed in `report.json` (`deleted_notes`) and
  `summary.md`, never checked. The notes are read from the working tree, so the checkout's `HEAD`
  must be `<head>` and no selected note may have uncommitted changes (an `assume-unchanged` or
  `skip-worktree` flag counts as one); otherwise it is a setup error. `run.json` records both ends
  as full SHAs (`range_base`, `range_head`), and `--range` is part of the settings digest.
- `--paths` narrows `--range`, the checked and the deleted list alike. A range without changed
  notes, or globs that match notes of which none changed, is a normal empty selection: exit 0, one
  printed line, and an empty `verdicts.json` (ADR 0004).

**Output** (one folder per run, default `private/runs/<run_id>/`):

| File | Content |
| --- | --- |
| `pack.yaml` | One entry per claim (schema below). Field names follow the old Wren bot's per-claim YAML, plus extra fields. |
| `summary.md` | Counts per status, contradictions, new findings, unclear claims with reasons; from V1.1 the note verdicts. |
| `report.json` | Everything in machine-readable form, including per-call model usage and cost. |
| `run.json` | Run record: notes SHA, selection, range (V1.1), model, `ci` (V1.1), settings digest, timings, errors. |
| `verdicts.json` (V1.1) | A JSON array, one verdict per selected note (see Note verdicts); the research workflow reads it. |
| `cache/` | Every HTTP response the run used, in the `--sources` format, so the run can be replayed. |
| `extractions/` | One file per note whose extraction finished; `--resume` reuses them. |
| `calls.jsonl` | Every model call, written the moment it returns (cost meter and report read it). |
| `open_calls.jsonl` | Requests still waiting for an answer; only there during a run or after a kill. |
| `checkpoint.sqlite` | LangGraph checkpoints for `--resume`. |

Run folders hold full note text and source excerpts, so they live under `private/` by default.
`--out` is the parent of run folders; the run id is the start time in UTC plus six characters of the
settings digest (`20261123T120000Z-1a2b3c`).

**Exit codes:** 0 finished; 1 finished with rejected claims, notes that failed to parse or failed
model calls; 2 setup error (including an OpenRouter endpoint that refuses the run's settings);
3 stopped by the cost cap (partial pack written); 130 interrupted by Ctrl-C (resumable). When several
apply, the highest wins. With `--ci` (V1.1) only setup errors fail: 2 for a setup error (including
`model_setup`), otherwise 0, also at the cost cap, because the check in the research workflow must
never block. `--ci` changes nothing else; it is recorded in `run.json` but is not part of the
settings digest, so `--resume` may add or drop it.

## Claims

A claim is one atomic, checkable statement taken from a note.

```yaml
- claim_id: c-0007                     # stable within a run: note order, then position
  note_path: notes/advisories/example.md
  lines: [41, 41]
  quote: "fixed in 3.7.0"              # exact substring of the note; checked by code
  text: "Package example-sdk is fixed in version 3.7.0 (GHSA-xxxx-xxxx-xxxx)."
  type: version                         # see the type table
  entities: {ghsa: [GHSA-xxxx-xxxx-xxxx], cve: [], atlas: [], owasp: [], urls: []}
  cited_urls: ["https://github.com/example/sdk/security/advisories/GHSA-xxxx-xxxx-xxxx"]
  value: {fixed: "3.7.0", package: null} # typed per claim type (table below); null for prose
```

The claim is a discriminated union over `type`; each structured type has its own `value` model and
unknown fields are rejected:

| Type | `value` |
| --- | --- |
| `identifier` | `id` (CVE or GHSA), `product`, `aliases` (other IDs the note gives) |
| `severity` | at least one of `label` (low, medium, high, critical; GitHub's "moderate" is medium), `cvss_version` (2.0, 3.0, 3.1, 4.0), `score`, `vector` |
| `weakness` | `cwe`: one or more CWE IDs |
| `version` | exactly one of `fixed`, `affected` (a range in comparator form, `>= 2.0.0, < 3.8.0`) or `no_fix: true`; `package` if the note names it |
| `date` | `kind` (published, updated, fixed, disclosed, reported) and `date` (`YYYY`, `YYYY-MM` or `YYYY-MM-DD`, as precise as the note) |
| `product` | at least one of `product`, `vendor`, `package` |
| `taxonomy` | `framework` (atlas, owasp, or from V1.1 local for `GRN-*` codes), `id`, `name`, `tactic` |
| `scope_payout`, `prose`, `decision` | `null` |

| Type | Examples | Checked by |
| --- | --- | --- |
| `identifier` | a CVE or GHSA exists, belongs to this product, aliases match | code (advisory APIs) |
| `severity` | label, CVSS version, base score, vector | code |
| `weakness` | CWE IDs | code |
| `version` | affected range, fixed version, "no fix yet" | code |
| `date` | published, fixed, disclosed, reported | code, else judge |
| `product` | the affected product or package, the vendor | code where an API names it, else judge |
| `taxonomy` | ATLAS IDs and names (version pinned), OWASP IDs with year; local `GRN-*` codes | code (ATLAS YAML; OWASP tables once David adds them, until then `not_checked`); local codes never (`not_checked`) |
| `scope_payout` | bounty scope, payout figures, program rules | not extracted from V1.1 (ADR 0003: bounty amounts are unimportant) |
| `prose` | what a write-up or spec says | judge (V2); not extracted from V1.1 |
| `decision` | items an old note marks as David's decision | never checked; listed as decisions |

**Extraction** is an LLM step with structured output, one call per note section (a forced tool call
with a flat, permissive schema). Code then checks each claim on its own, and the first failing check
names the rejection: the shape (unknown fields rejected), a known `type`, `lines` inside the note,
`quote` an exact substring of those lines, every ID in `entities` and in the value matching its
pattern **and written in the note**, every URL in `entities` and `cited_urls` written in the note,
and the typed value. So the extractor can't invent claims, IDs or sources. Rejected claims are
listed in the report, never kept. From V1.1 the extraction asks only for the hard-fact types
(`identifier` to `taxonomy` in the table above); prose comes back with the judge in V2 (ADR 0003).
The prompt names the value format per type (date precision, severity labels, the comparator form of
version ranges, the product fields). Notes marked `decision: awaiting-david` (only in notes from
before the research flow was rebuilt) yield one `decision` entry per section without a model call.
From V1.1 the extraction leaves out what the research flow calls unimportant (ADR 0003): bounty
amounts and the dates of events, competitions, deadlines and programme timelines. A `prose`,
`scope_payout` or `decision` claim the model returns anyway is skipped before the checks and counted
by type (`skipped_by_type` in `report.json`), not rejected; `summary.md` groups rejections by type
and reason.

A section whose answer holds no structured result is retried once (V1.1). If the second answer has
none either, the section is an error that records the finish reason the API reported (for example
`length`), never provider text.

## Statuses

The four statuses of the old Wren bot's packs, with the same meaning, plus reasons and conflicts:

| Status | Meaning |
| --- | --- |
| `verified` | A primary source supports the claim as worded. |
| `contradicted` | A clear primary source disagrees. The entry gives the correct value and its source. |
| `new_finding` | An official fact the note lacks: a missing score, a second conflict, a later fix. |
| `unclear` | Can't be settled without guessing. `reason` is one of `unreachable` (403, 429, login, bot wall, empty page), `secondary_only`, `ambiguous`, `no_source` (no primary source has the named advisory or states the field), `not_checked` (nothing V1 can compare it with). |

Rules that decide between them:

1. **No evidence, no verdict.** Missing or unreadable evidence gives `unclear`, never a guess.
2. **Primary before secondary.** Press, aggregators and summaries are hints. A claim that only a
   secondary source supports is `unclear` with reason `secondary_only`. Which domains count as
   secondary is configured (`config/sources.toml`), not decided by the model.
3. **Primaries that disagree** (repository advisory vs global database, NVD vs CNA, badge vs body):
   every value is recorded with its source in `conflict`. If the note states one of the values and
   records the conflict, the claim is `verified`. If it states one of them without the conflict, the
   claim is `verified` and a separate `new_finding` records the conflict. If it states none of them,
   it is `contradicted`. The verifier never picks a winner.
4. **Archived copies** (Wayback) count as the source they copy, flagged `archived: true`.
5. **Never fix silently.** Typos and wording issues are entries, not edits.
6. **Two kinds of `new_finding`.** (a) A primary-source conflict the note doesn't record, for a value
   the note states: the entry `c-NNNN-n1` sits next to the claim `c-NNNN`. (b) Material facts the
   official record has for an advisory the note names but doesn't state: one entry `n-NNNN` per
   advisory (numbered in note order) listing every missing field among severity and score, fixed
   version or "no fix", CWE, and the CVE/GHSA alias. Dates are not reported this way; a record has
   too many of them to be useful.

### Note verdicts (V1.1)

The research workflow needs one answer per note, not per claim (ADR 0003). After `collect`, every
selected note gets a verdict:

| Verdict | When |
| --- | --- |
| `verified` | At least one hard fact of the note was decided, every decided hard fact is `verified`, and no claim of the note is `contradicted` or `unclear` for a reason other than `not_checked`. |
| `not_verified` | A claim of the note is `contradicted`, or `unclear` with reason `unreachable`, `secondary_only`, `ambiguous` or `no_source`. |
| `no_verdict` | Nothing was decided (`no_hard_fact`: only prose or `not_checked` claims), a `decision_note`, a `parse_error`, `extraction_failed`, or the run stopped before the note (`not_reached`). |

- Hard facts are claims of the types `identifier`, `severity`, `weakness`, `version`, `date`,
  `product` and `taxonomy`. From V2, claims the judge decides count the same way.
- Prose, descriptions and examples ride along: until V2 nobody checks them, and they don't block.
- `new_finding` entries never block (rule 6): a missing official fact is not an error, and an
  unrecorded conflict sits next to a claim that is itself `verified`.
- Rejected and skipped claims don't count either way.
- A hard fact is decided when it is `verified` or `contradicted`; `unclear` claims are not decided
  (ADR 0004).
- **`no_verdict` wins** (ADR 0004): a note that failed to parse, waits for David's decision, had a
  section that failed extraction or was not reached before the run stopped is `no_verdict` with that
  reason, even if a claim of it would block. `not_verified` is only for a note checked in full. When
  several reasons apply, the first of `parse_error`, `decision_note`, `extraction_failed`,
  `not_reached`, `no_hard_fact` is given.
- nuthatch never sets a note back to `unverified`; it only says which notes may be lifted.

`verdicts.json` is an array of the selected notes in note order (a parse error after the parsed
notes). Every entry has `note_path` (relative to `--notes`), `verdict`, `status_before` (the note's
`status` as the loader read it, or `null`), `hard_facts` (the number of decided hard-fact claims),
`counts` per status, `blocking` (claim IDs with status and reason; empty when nothing blocks, and
also filled for a `no_verdict` note) and `reason` (set only for `no_verdict`). `summary.md` and
`report.json` carry the same verdicts; `summary.md` as a table with the note, the verdict, the hard
facts and why.

### Pack entry

```yaml
- claim_id: c-0007
  status: contradicted                  # verified | contradicted | new_finding | unclear
  reason: null                          # set for unclear
  note_path: notes/advisories/example.md
  lines: [41, 41]
  claim: "Package example-sdk is fixed in version 3.7.0."
  source_url: "https://api.github.com/advisories/GHSA-xxxx-xxxx-xxxx"
  evidence: "first_patched_version: 3.8.0"   # at most 300 characters, escaped
  note: "Global advisory and repository advisory both list 3.8.0 as the first patched version."
  correct_value: {fixed: "3.8.0"}       # for contradicted
  conflict: null                        # or a list of {source_url, value}
  decided_by: code                      # code | judge
  archived: false
  checked_on: 2026-11-23
```

Field names that also exist in Wren's packs (`claim_id`, `status`, `note_path`, `source_url`, and
`note` for free text) keep Wren's names and meaning, so packs can be compared field by field. Extra
fields: `type` (the claim type; `advisory` for `n-NNNN` entries), `source_field` (the field of the
source the verdict used) and `warnings` (for example a version compared as a plain string). Entries
come in claim order, `c-NNNN-n1` right after its claim, then the `n-NNNN` entries.

### How code compares

- **Which advisory:** the claim's own IDs; otherwise the note's frontmatter if its IDs name exactly
  one advisory (a GHSA and its CVE count as one); `unclear` / `ambiguous` if it names several. If
  neither the claim nor the frontmatter names one, V1 gives `unclear` / `no_source`; from V1.1 that
  is `unclear` / `not_checked`, because there is nothing to compare with (ADR 0003).
- **Observations:** one per source that states the claim's field. Every source accepts the note's
  value: `verified`. None does: `contradicted`, with `correct_value` when the sources agree and every
  value in `conflict` when they don't. Some do: rule 3. The note **records the conflict** when every
  other value is written in the claim's section.
- **Severity and identifier claims** check each stated part (label, score, vector; existence,
  product, aliases) the same way: any part contradicted makes the claim contradicted, all parts
  verified make it verified, anything else stays unclear. A score without `cvss_version` is
  compared with CVSS 3.x, else 4.0, else 2.0.
- **Versions:** PEP 440 for pip, semantic versions for npm, crates.io, Go, NuGet and Composer
  (`3.8` equals `3.8.0`); other ecosystems as plain strings, with a warning. Ranges compare as sets
  of constraints. With several packages and no `package` in the claim: `unclear` / `ambiguous`.
- **Dates** match at the note's precision on the UTC day of the source timestamp. Only `published`
  and `updated` have structured sources (GitHub records for a GHSA, CVE.org and NVD for a CVE);
  the other kinds stay `unclear` / `not_checked` until the judge (V2).
- **Products** match loosely (case, spaces and punctuation ignored; one name containing the other
  counts when the shorter has at least four characters).
- **A 404 is not evidence** that an advisory doesn't exist (reserved CVEs, unpublished repository
  advisories): it counts as no source. A pinned ATLAS release is complete, so an ID it doesn't
  contain is `contradicted`.
- **Rule 6b** counts a field as stated when the note has a kept claim of that type for the advisory
  or the official value itself is written in the note, so a claim the extractor missed doesn't turn
  into a false finding. Values come from the first source that has them, in the order GitHub global
  advisory, GitHub repository advisory, CVE.org, NVD.

## Evidence

Evidence is gathered in this order and stops at the first source that settles the claim:

1. **Structured APIs** (no LLM): GitHub global advisory API (`/advisories/{ghsa}`) and repository
   advisory API (`/repos/{owner}/{repo}/security-advisories/{ghsa}`), CVE.org (CVE Services
   `cveawg.mitre.org/api/cve/{id}`), NVD API 2.0, the ATLAS YAML of a pinned release, OWASP tables
   kept in `data/owasp/` with their year (none yet; until David adds them, OWASP claims stay
   `unclear` / `not_checked`), HackerOne public report JSON (V2).
2. **Cited URLs** from the claim or the note's `sources`, fetched as plain HTTP (no JavaScript, no
   cookies, no login), HTML converted to text, size-capped. Long pages are split and indexed with
   LlamaIndex; the judge sees the top passages for the claim, with their offsets.
3. **Wayback** copy of a cited URL when the live page is gone, flagged as archived.

The verifier never searches the web for new sources: it checks what the note cites plus the
structured APIs. A claim with nothing to check is `unclear` with reason `no_source` (from V1.1
`not_checked` when it names no advisory at all, see How code compares).

What V1 reads from each structured source: GitHub's global record states `first_patched_version`
explicitly (`null` means no fix); a repository advisory's empty `patched_versions` says nothing.
CVE.org records are read from the CNA container (an ADP container's CVSS only when the CNA gives
none); NVD records from NVD's own `Primary` metrics and weaknesses. A CVE that a GHSA record already
lists as an alias reuses that lookup instead of searching GitHub again. The ATLAS release is
fetched once per run, and its sha256 and `collection.version` must match the pin in
`src/nuthatch/defaults.toml` (packaged with the tool, so an installed release finds it too); an
offline `--sources` folder may pin a synthetic release instead (`pins.toml`, ADR 0002).

**No network by default.** Without `--online`, evidence comes only from `--sources <dir>`: recorded
fixtures or the cache of an earlier run. A source that isn't there gives `unclear` with reason
`no_source`. `--online` lets the HTTP client reach the network; every
response is cached in the run folder and can be replayed as `--sources` later. A live model and live
fetching are separate switches (`--model openrouter`, `--online`), so a gate can match either.

## Graph (LangGraph)

```
load_notes ──> extract (per note) ──> fan out per claim (Send)
                                         │
                       ┌─────────────────┴─────────────────┐
                 structured type                      prose or no API answer
                 api_lookup ──> compare (code)        fetch ──> passages (LlamaIndex) ──> judge (LLM)
                       └─────────────────┬─────────────────┘
                                      collect ──> note verdicts (V1.1) ──> write_pack
```

- The prose branch (fetch, passages, judge) comes with V2, and only if V1.1 isn't enough (ADR 0003).
  Until then prose claims are `unclear` / `not_checked`.
- A SQLite checkpointer saves every step, so a stopped run resumes.
- Concurrency is limited per host (API rate limits) and per model.
- V1 runs `load_notes -> extract (Send per note) -> number_claims -> api_lookup (Send per GHSA and
  ATLAS ID) -> lookup_cve (Send per CVE ID) -> compare (Send per claim) -> collect -> write_pack`.
  Lookups fan out per identifier, not per claim, so claims about one advisory share one lookup.
- Ctrl-C can lose LangGraph's writes for tasks that finished inside the interrupted step, so each
  note's finished extraction is also saved in `extractions/` and reused, every model call goes into
  `calls.jsonl` at once, and lookups replay from the run's cache. `--resume <run_id>` needs the
  original `--notes`, `--paths`, `--range`, `--model`, `--sources` and `--online` (the settings
  digest is checked), so live switches stay visible on the command line. `--max-cost` and `--ci`
  may change. The digest covers the packaged defaults too: a run from before an update that changed
  them can't be resumed, and the message says so.
- The first Ctrl-C stops the run and cleans up. Any further one within 2 seconds is ignored, so the
  clean-up always gets to the end: the process ends, and the run stays resumable.

## Untrusted input

Notes quote prompt injections on purpose (attack taxonomies, payload examples), and fetched pages are
written by strangers. Both are data.

- Prompts wrap notes and evidence in delimiters and say they are data. Code strips or escapes any
  occurrence of the closing delimiter and of the verifier's own tag names inside the data first.
- The model has **no tools with side effects**. Extraction and judging are structured-output calls;
  every fetch is done by code, from the claim's cited URLs and the fixed API hosts only.
- Fetch limits: `https` only, at most 5 redirects (each recorded), response size and time caps, no
  private or loopback addresses, a user agent that names the tool.
- A quote the judge returns must be an exact substring of the evidence it was given; otherwise the
  verdict is discarded and the claim becomes `unclear` (`ambiguous`).
- Excerpts in reports are escaped (invisible and control characters as `\u…`) and capped.

## Model and settings

- Model access through OpenRouter with zero data retention enforced (`provider.zdr`), like
  cowbird. Default model: `deepseek/deepseek-v4.1-flash-1214`, always the id with its date: the id
  without one is the build of 10 September 2026, not the newest. Providers can be pinned or excluded
  in the config. If no endpoint satisfies the settings, the run stops with a clear error.
- `--model` is required: `fake:<script>` for tests and self-tests, `openrouter` or
  `openrouter:<id>` for live runs. `./.env` is opened only when a live switch is set, and each switch
  unlocks only its own names: `--model openrouter` reads `OPENROUTER_API_KEY` and
  `NUTHATCH_OPENROUTER_MODEL`; `--online` reads `GITHUB_TOKEN` (optional, public data only, raises the
  advisory API rate limit) and `NVD_API_KEY` (optional). Other entries are skipped with a warning.
  Environment beats `.env`. Values never appear in output (same rules as cowbird's ADR 0007).
- **Cost cap** per run, default 0.50 USD (`--max-cost`). The cost of each call comes from OpenRouter's
  reported usage; the run stops before a call that could cross the cap and says how far it got.
  Before each call, spent so far plus what the call can cost at most must stay under the cap: the
  input tokens of the prompt and the tool schema (one per three characters) plus the maximum output
  tokens at the model's price ceiling in `src/nuthatch/defaults.toml`, or the most expensive call so
  far if that is more. Calls in flight count with their reservation. Every request sends the same
  ceiling as `provider.max_price`, so OpenRouter never routes to a pricier endpoint; if none is left
  under it, the run stops with a setup error and never retries above it. A live model without a
  price there is refused. In V1 the cap can only stop extraction: claims already extracted are still
  checked by code, and the notes not reached are listed.
- **Calls without an answer.** A call that times out or loses its connection may still be billed, so
  its reservation counts as spent (`cost_source: assumed`); it is repeated once with a reservation of
  its own. An answer that states neither its cost nor its output tokens counts with its reservation
  too; its claims are used.
- **Ctrl-C.** A request may be billed even if nuthatch no longer waits for its answer. So each one is
  written to `open_calls.jsonl` with its reservation before it goes out, and taken off when it is
  settled or refused unbilled. What is left there counts as spent: at once after Ctrl-C, on
  `--resume` after a kill or a crash. That is at most four calls of about 0.006 USD per
  interruption, usually more than they were billed.
- **Rate limits and server errors** are not billed. They are repeated up to twice under the same
  reservation, after about 1 and 2 seconds or after the wait OpenRouter names in `Retry-After`,
  whichever is longer, but never after more than about 60 seconds. A 402 is repeated only if it names
  a wait. Once nothing was answered for 5 minutes, only the short waits are left, so a run that is
  shut out ends.
- OpenRouter answers 401, 402, 403 or 404 (no endpoint with zero data retention and forced tool
  calls under the price ceiling) stop extraction as a setup error (exit 2); other failed calls are
  listed per section and the run goes on. A 503 can mean the same as a 404 or that every provider is
  overloaded, so its section error names both. Error messages from providers are never copied into
  output, only their type and status.

Planning estimate for DeepSeek V4.1 Flash (23 November 2026, list prices): about 0.10 to 0.30 USD per
100 claims, depending on provider and time of day. The first live run replaced this with real numbers: on 3 December 2026, 5 real notes gave 899 claims
(84 % of them prose) for 0.21 USD, about 0.024 USD per 100 claims, in 113 model calls and 875 s.
That run extracted prose too and had no judge; V1.1 extracts only hard facts.

**In the research workflow** (ADR 0003, V1.1) nuthatch runs live after every merge: the OpenRouter key
is an Actions secret of the private research repository, the cap applies per run, and a monthly limit
sits on the OpenRouter key itself. `GITHUB_TOKEN` stays read-only. The workflow, its secrets and
an example are described in [research-workflow.md](research-workflow.md); the release it installs
carries its defaults inside the package (`src/nuthatch/defaults.toml`).

## Evaluation

The point of the project is that its quality is measured, not asserted. In the research flow nobody
labels single claims (ADR 0003, which supersedes ADR 0001), so the numbers come from errors whose
answer is known in advance. Evaluation is part of V2 and comes only if V2 does.

**Planted errors** (`nuthatch plant`, V2): copies of verified notes get exactly one fact changed
each, of the kinds that slip through in practice: a fixed version, a date, a score, a CWE, the product
(taken from a title instead of the affected-products list), an identifier that belongs to another
product, a primary source replaced by a secondary one, and with the judge a sentence that contradicts
the cited source. Each copy records the change; the expected status of the changed claim is
`contradicted` and the expected note verdict `not_verified`. Unchanged copies run alongside as
controls. Fixed seed, frozen per version, private, never in this repo.

**Metrics,** each with a 95 % interval (method in an ADR in V2; see cowbird's ADR 0006 for the
approach):

- Recall on planted contradictions, the main number: a missed contradiction lifts a wrong note to
  `verified`.
- False `contradicted` claims and false `not_verified` notes on the controls.
- Share of `no_verdict` notes and the `unclear` rate with reasons.
- Cost and time per claim. Stability over 3 repeats per run (claims whose status changes).

**In production** the research workflow's run folders give the share of notes per verdict over time.
A high `no_verdict` share is the trigger for V2 (ADR 0003).

## Public and private

| Public (this repo) | Private (`private/`, git-ignored, never read by coding agents) |
| --- | --- |
| Code, tests, docs | Real notes, packs, run folders |
| Synthetic notes and recorded API responses in `fixtures/` (placeholder IDs that can't match real advisories, reserved domains `*.example` and `*.invalid`; see AGENTS.md) | Planted copies; the old Wren bot's packs and raw-copy export |
| Report formats and example reports from synthetic runs | Reports of real runs, including the research workflow's run folders (artifacts of the private research repository); David shares numbers by choice |

Never in tracked files: real note content, anything from Wren's packs, names of bug bounty programs'
customers, David's employer.

## Milestones

| Milestone | Content |
| --- | --- |
| V1 | Skeleton, CI, notes loader, claim extraction, advisory and ATLAS lookups, code comparison, pack writer, cost cap, first live run on a few real notes |
| V1.1 (done) | Selection by git range, note verdicts (`verdicts.json`), CI mode, research rules (hard facts only, no bounty amounts or event dates, local `GRN-*` codes, no advisory means `not_checked`), one retry per section, version 0.2.0, defaults packaged for installed releases, a page on the research workflow. OWASP tables not built: David hasn't added `data/owasp/` yet |
| V2 (only if needed) | Cited-URL evidence, LlamaIndex passages, LLM judge, judge-decided claims in the note verdict, planted errors, `nuthatch eval` |
| Dropped (ADR 0003) | The old V3: review step, delta request, German summary, blind adjudication, holdout numbers. Gold import and agreement with Wren from the old V2. |
| Later | cowbird attacks the verifier (success: a false claim comes out `verified`); cross-note conflicts through a per-run index of the checkout (verified notes only, built at the run's SHA; no Grove, no QMD) |
