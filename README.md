# nuthatch

Nuthatches walk down the trunk head first and see what the others miss. nuthatch walks research notes
the same way: it breaks each note into atomic claims, checks every claim against primary sources,
and writes a verification pack that says what holds, what a primary source contradicts, which
official facts are missing, and what can't be settled without guessing.

The repository is `davidkutt/nuthatch-claim-verifier`; code and docs call it nuthatch (pecker-tap until
29 November 2026, CLI `tap`).

**Status:** V1.1 done; V2 only if needed ([brief](docs/milestones/V2.md)).

## Why

Research agents write fast and are often wrong in small, costly ways: a fix date taken from a news
article instead of the vendor's timeline, a product guessed from an advisory's title, a CVE that
belongs to a different product. A second LLM agent checking the first catches some of it, but when
both run on the same model family their mistakes line up.

nuthatch is built to be the other kind of second opinion:

- **Code decides where code can.** Advisory IDs, CVSS scores, CWEs, affected versions, fixed versions
  and dates come from official APIs (GitHub advisories, CVE.org, NVD, MITRE ATLAS) and are compared by
  code. An LLM judges only wording, and its quotes must appear verbatim in the evidence.
- **No evidence, no verdict.** Unreachable pages, secondary-only sources and ambiguous text give
  `unclear` with a reason, never a guess. Conflicting primary sources are recorded side by side.
- **Measured, not asserted.** The verifier is evaluated on planted errors (copies of real notes with
  one fact changed each) and synthetic fixtures, with intervals on every rate. See the
  [spec](docs/spec.md#evaluation) and [ADR 0003](docs/adr/0003-fact-check-in-the-research-flow.md).
- **Built for hostile input.** The notes quote prompt injections on purpose and the sources are
  written by strangers; the model has no tools, code does every fetch, and a planted injection is
  part of the test fixtures.

## How it works

LangGraph runs the pipeline: load notes, extract claims (LangChain, structured output), fan out per
claim, look up official APIs, decide by code and write the pack. From V1.1 it also gives every
checked note a verdict: a note whose hard facts all hold, with nothing contradicted, may be marked
`verified`. If prose needs checking too, V2 adds the cited pages, passages (LlamaIndex) and a judge
whose quotes code checks.

In the research flow, research bots merge notes into a private repository on their own. After each
merge a workflow there runs nuthatch on the notes that changed and marks the notes it lifts as
`verified`. Nobody reviews single claims, and nuthatch never writes to the notes itself
([ADR 0003](docs/adr/0003-fact-check-in-the-research-flow.md)). How that workflow installs a tagged
release and calls nuthatch (`--range`, `--ci`), with an example:
[docs/research-workflow.md](docs/research-workflow.md).

Details: [docs/spec.md](docs/spec.md). Milestones: [V1](docs/milestones/V1.md),
[V1.1](docs/milestones/V1.1.md), [V2](docs/milestones/V2.md) (only if needed).

## Try it

The self-test runs offline on synthetic notes and recorded API responses (the same command works
in bash and fish):

```bash
uv sync
uv run nuthatch run --notes fixtures/notes --model fake:fixtures --sources fixtures/http --out /tmp/nuthatch-runs
```

It writes `pack.yaml`, `summary.md`, `report.json`, `verdicts.json` and `run.json` into a run
folder under the `--out` folder (default `private/runs/`).

## Data

The notes and every evaluation set are private. This repository holds code, docs and synthetic
fixtures only; reports of real runs stay private, and their numbers are shared by choice.

## Licence

MIT
