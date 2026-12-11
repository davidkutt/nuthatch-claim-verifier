# The research workflow

How the private research repository runs nuthatch after a merge. The workflow itself lives in that
repository, not here (ADR 0003): nuthatch stays read-only, and that repository's workflow runs it and
acts on the result. This page documents what the workflow does, which secrets and command it needs,
and gives an example workflow to copy.

## What the workflow does

Research bots write notes through pull requests into the private research repository, and its gate
merges them. Every note written that way carries `status: unverified | verified`. After every merge
to `main` the workflow:

1. checks the notes the merge changed (`--range <before>..<after>`),
2. keeps the run folder as an artifact of the private repository,
3. reads `verdicts.json` and opens one pull request that sets `status: verified` on the notes
   nuthatch lifted.

The example below implements 1 and 2 and lists in the job summary what 3 would lift. Step 3 is the
research repository's own code, written and reviewed there; this repository ships no such step and
tests none of it. nuthatch itself never writes to the notes checkout and never calls GitHub with
write access (ADR 0003); the only write of the flow is that status pull request, and it goes through
the repository's gate like any other bot content.

A note is lifted when its verdict is `verified` and its `status_before` is not `verified` already.
`status_before: null` (a note from before the rebuild carries no `status` yet) counts as not
verified, so such a note is lifted too. Nothing is ever set back to `unverified`. A note with
`no_verdict` or `not_verified` keeps its status; its claims stay in the run folder and in the run's
artifact.

A merge that touches no note is normal: the run exits 0, writes an empty `verdicts.json` and says so
in one line. There is nothing to lift.

## Trigger and history

The trigger is a push to `main`. The run reads the notes from the working tree and compares two
commits, so the checkout must contain both and be on the newer one:

- The example checks out with `fetch-depth: 0`: a notes repository is small enough that the whole
  history costs a second, and that checkout holds the push's `before` commit whatever the push
  carries.
- `fetch-depth: 2` is enough when every push to `main` carries exactly one commit (a squash merge is
  one; a merge commit is not): the pushed commit and its parent.
- Do not fetch the base in a separate step. The checkout runs with `persist-credentials: false`, so
  a later `git fetch` has no credential, and a private repository rejects it before nuthatch runs.
  A fetch that has to happen goes through the job's token explicitly instead.
- `actions/checkout` checks out the pushed commit on a push event, so the checkout's `HEAD` is
  `<after>`. nuthatch refuses a range whose head is not checked out, and a selected note with
  uncommitted changes, with a setup error (exit 2). A clean CI checkout has neither.
- A push that creates `main` sends forty zeros as `before`, which is not a commit: nuthatch refuses
  that range as a setup error. After a rebuild the first run is the one by hand, below.

Both ends of the range are full SHAs in `run.json` (`range_base`, `range_head`), so a run folder
says which merge it checked.

## Installing the tagged release

The workflow installs a fixed version, never a moving branch: a commit merged after the workflow was
reviewed must not quietly change the check. David tags `v0.2.0` after the V1.1 merge, and the next
release gets its own tag.

```bash
uv tool install "git+https://github.com/davidkutt/nuthatch-claim-verifier@v0.2.0"
uv tool dir --bin >> "$GITHUB_PATH"
```

`uv tool install` builds the tagged release into its own environment and puts `nuthatch` into uv's
tool bin directory, which `uv tool dir --bin` names. The step adds that directory to `PATH` through
`$GITHUB_PATH`, which applies to the steps after it; the install is its own step for that reason.
To run it without installing,
`uvx --from "git+https://github.com/davidkutt/nuthatch-claim-verifier@v0.2.0" nuthatch run ...`
does the same in one command. Both commands are identical in bash and fish.

The installed release carries its defaults (model, HTTP limits, rate limits, ATLAS pin) inside the
package, so it needs nothing from this repository's checkout; CI runs the self-test from the built
wheel outside the checkout to keep it that way. `uv tool install` does not read `uv.lock`: the
dependencies resolve within the minor-version pins of `pyproject.toml` at install time.

The tag is the pin: bumping it in the workflow is the whole upgrade, and it is a reviewable diff
unlike a floating `@main`.

## Secrets

The workflow's secrets are Actions secrets of the private research repository. `./.env` is not used
in CI; nuthatch reads the same names from the environment, and values never appear in output
(cowbird ADR 0007).

| Name | Needed | Why |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | required | The live model (`--model openrouter`), with zero data retention enforced (`provider.zdr`). A key that refuses the settings stops the run as a setup error. |
| `NVD_API_KEY` | recommended | NVD allows only 5 requests per 30 seconds without a key, and 50 with one. A note with many CVEs otherwise waits, and the run can hit the job timeout. |
| `GITHUB_TOKEN` | recommended | Raises the GitHub advisory API rate limit above the 60 requests per hour of anonymous calls (a job token gets 1,000 per hour per repository). The job that runs nuthatch has `contents: read`, so its token can read the private research repository and cannot write to it; nuthatch reads the checkout from disk and every API host it calls is public, so a fine-grained token with no repository access works too. |

Give the OpenRouter key a monthly limit of its own; the cost cap stays per run (`--max-cost`,
default 0.50 USD, ADR 0003).

## The command

```
nuthatch run --notes . --range <before>..<after> --model openrouter --online --ci --out <tmp>
```

- `--notes .` is the checkout itself: the run folder goes elsewhere, and nuthatch writes nothing into
  the notes.
- `--range` selects the notes added, modified or renamed between the push's `before` and `after`
  commits, both full SHAs. Deleted notes are listed in `report.json` and `summary.md` and are not
  checked. `--paths` may narrow the range further; its globs must match at least one note in the
  checkout, and globs that match notes but nothing changed in the range select nothing.
- `--model openrouter` and `--online` are the two live switches: the live model and live fetches.
  In CI the keys come from the environment; a `./.env` would only be read for the names a switch
  unlocks, and the environment beats it.
- `--ci` changes only the exit code: 0 when the run finished or stopped at the cost cap (the findings
  and the verdicts are written; notes it didn't reach are `no_verdict` / `not_reached`), 2 for a
  setup error. Rejected claims, parse errors and failed model calls stay in the report and never fail
  the job, because a background check must not block a merge.
- `--out` is the parent of run folders; the run writes `<out>/<run_id>/`.

## The run folder as an artifact

The run folder holds the full note text, the model calls with their cost, source excerpts and the
caches. It is private data: it becomes an artifact of the private research repository
(`retention-days: 3` is plenty for the follow-up and the review) and never reaches this repository.
A setup error caught before the run starts (an unreadable notes folder, a refused range, a selection
that matches no note, a missing key) exits 2 and writes no run folder at all. A model that refuses
the settings once the run is under way is different: it stops the run with `model_setup` and exits 2
too, but the folder exists by then, with `run.json`, the steps that finished and the outputs written
for that failure. The example uploads the run folder whenever the job was not cancelled, so that
partial folder becomes an artifact as well, and an upload with no folder to upload is not an error.
An interrupted run leaves its folder too; `--resume` continues it.

`verdicts.json` in that folder is the array the status step reads: one entry per selected note, in
note order, with `note_path`, `verdict`, `status_before`, `hard_facts`, counts per status and
`blocking` (claim IDs with status and reason) or `reason` for a `no_verdict` note.

## Reading `verdicts.json` and opening the status pull request

The status step is the research repository's own. It takes every entry whose `verdict` is `verified`
and whose `status_before` is not `verified`, updates each of those notes' `status` in its frontmatter
to `verified`, and opens one status pull request for the repository's gate. Which identity and token
open it is that repository's decision, not nuthatch's (ADR 0003): a pull request opened with the
job's `GITHUB_TOKEN` starts no other workflows, so a repository that runs a gate on every pull request
needs a token of its own there, and that token is the one place where the flow writes. The same
holds for the branch name, the title, and whether the branch is deleted after the merge.

Three requirements for that step follow from the shape of the list and of the notes; the listing step
in the example below implements none of them, because it writes nothing:

- `note_path` is the path relative to `--notes`, exactly as git reports it. Git allows newlines and
  leading dashes in file names and nuthatch keeps both, so the step reads the paths NUL-terminated
  and keeps each one a single file-name operand. A newline-separated list would split such a note
  into two paths, and one of them may not exist.
- Only the opening frontmatter block is edited, and as YAML, not line by line: a note may write
  `status` as a folded scalar (`status: >-`) or inside a flow mapping, and a line-wise edit turns
  valid YAML into a different value or into none at all. A lifted note whose frontmatter has no
  `status` gets one, and a note without frontmatter gets a minimal `---` block at the top.
- After the edit the step reparses the frontmatter and requires `status` to read `verified` before
  it commits, so a note whose edit did not take is left out instead of being lifted wrongly.

It never edits a note whose verdict is `no_verdict` or `not_verified` and never sets anything back to
`unverified`.

## Example workflow

Copy this into the research repository's `.github/workflows/`, add the secrets above and set the tag
to the release to run. It follows the CI rules of this repository: actions pinned by SHA,
`persist-credentials: false`, permissions as small as they can be, and event fields only through
`env:`, never inside a `run:` line nor inside a step's `with:` — the artifact name reads `env.AFTER`
for that reason.

There is no `concurrency` group, on purpose. `cancel-in-progress: false` protects only the run that
is already active: when a third push arrives, GitHub cancels the run that is still pending in favor
of the newest one, and the cancelled push's `before..after` range is not covered by the later run,
so its notes would never be checked. Each push runs on its own instead, so a pending range is only
ever waiting, not discarded.

```yaml
name: nuthatch

# No concurrency group on purpose: a pending run cancelled by a newer push would leave its range
# unchecked (see above).
on: # zizmor: ignore[concurrency-limits]
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 45
    # Event fields reach the steps only through env:.
    env:
      BEFORE: ${{ github.event.before }}
      AFTER: ${{ github.event.after }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
          # Both commits of the range, and no second fetch that this checkout's token cannot sign.
          fetch-depth: 0
      - uses: astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d # v10.4.0
        with:
          python-version: "3.13"
          enable-cache: false
      - name: Install the tagged release
        run: |
          uv tool install "git+https://github.com/davidkutt/nuthatch-claim-verifier@v0.2.0"
          uv tool dir --bin >> "$GITHUB_PATH"
      - name: Check the notes the merge changed
        env:
          OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
          NVD_API_KEY: ${{ secrets.NVD_API_KEY }}
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: >-
          nuthatch run --notes . --range "$BEFORE..$AFTER" --model openrouter --online --ci
          --out "$RUNNER_TEMP/nuthatch"
      # Private data, short retention: the run folder holds the notes and source excerpts. Also
      # after a failed run (a model-setup failure leaves a partial folder), but not when cancelled.
      - name: Run folder as an artifact
        if: ${{ !cancelled() }}
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: nuthatch-${{ env.AFTER }}
          path: ${{ runner.temp }}/nuthatch
          retention-days: 3
          if-no-files-found: ignore
      # What the repository's status step would lift. This step only reads and lists.
      - name: Notes to lift
        env:
          RUN_DIR: ${{ runner.temp }}/nuthatch
        run: |
          set -euo pipefail
          # Only exit 1 means "no note matches". Any other code (malformed JSON, a missing file, a
          # usage error, a missing jq) must fail the job, not report nothing.
          status=0
          jq -s -e 'any(.[][]; .verdict == "verified" and .status_before != "verified")' \
            "$RUN_DIR"/*/verdicts.json >/dev/null || status=$?
          if [ "$status" -eq 1 ]; then
            echo "nothing to lift" >> "$GITHUB_STEP_SUMMARY"
            exit 0
          elif [ "$status" -ne 0 ]; then
            echo "reading the run folder failed (jq exit $status)" >&2
            exit "$status"
          fi
          # One path per note, NUL-terminated: a newline-separated list would split a note whose
          # name holds a newline. The paths are relative to --notes ("."), and no shell variable
          # holds them.
          echo "notes to lift:" >> "$GITHUB_STEP_SUMMARY"
          jq -s -j '.[][] | select(.verdict == "verified" and .status_before != "verified")
            | .note_path + "\u0000"' "$RUN_DIR"/*/verdicts.json \
            | while IFS= read -r -d '' note; do
                printf -- "- %s\n" "$note" >> "$GITHUB_STEP_SUMMARY"
              done
```

The runner image ships `jq`, and a Linux runner's default shell is `bash`, which the step's
NUL-delimited `read` relies on.

No step here edits a note, commits, pushes or opens a pull request. Every action above is pinned by
commit SHA with the version it is (`actions/checkout` v7.0.1, `setup-uv` v10.4.0, `upload-artifact`
v7.0.2). Bumping one means replacing its SHA and the comment together; a tag such as `@v4` that
moves is not a pin.

## Running it by hand

To rehearse the workflow on a merged research pull request, install the release as above so that
`nuthatch` is on `PATH`, check the repository out on the merge commit and give nuthatch the same
range. After a merge commit or a squash merge, `HEAD^1` is the commit `main` pointed to before, the
push's `before`; after a fast-forward push of several commits, use that push's `before` instead.
Read the key without leaving it in the shell history, and replace `PATH-TO-THE-RESEARCH-CHECKOUT`.

bash:

```bash
cd PATH-TO-THE-RESEARCH-CHECKOUT
read -s OPENROUTER_API_KEY
export OPENROUTER_API_KEY
base=$(git rev-parse 'HEAD^1')
nuthatch run --notes . --range "$base..HEAD" --model openrouter --online --ci --out /tmp/nuthatch-range
```

fish:

```fish
cd PATH-TO-THE-RESEARCH-CHECKOUT
read -s -x OPENROUTER_API_KEY
set -x base (git rev-parse 'HEAD^1')
nuthatch run --notes . --range "$base..HEAD" --model openrouter --online --ci --out /tmp/nuthatch-range
```

The run folder is `/tmp/nuthatch-range/<run_id>/`, and its `verdicts.json` is the list the status step
acts on. Setting the key in `./.env` instead works too for a live run; nuthatch reads that file only
when a live switch is set, and the environment beats it.
