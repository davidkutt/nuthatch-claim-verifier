# nuthatch summary

- Run: `<run_id>` (finished)
- Model: `fake:fixtures`
- Notes: `fixtures/notes` at `<notes_sha>`, 11 notes
- Checked on: <checked_on>
- Evidence: offline, sources `fixtures/http`
- ATLAS: `v2099.01-synthetic` (synthetic pin from --sources)
- Cost: 0.0000 USD for 13 model calls (0.000000 USD per claim; cap 0.50 USD)

## Counts

| Status | Entries |
| --- | ---: |
| verified | 13 |
| contradicted | 4 |
| new_finding | 7 |
| unclear | 8 |

25 claims, 8 skipped claims, 0 rejected claims, 0 notes that failed to parse, 0 sections whose model call failed.

## Note verdicts

| Note | Verdict | Hard facts | Why |
| --- | --- | ---: | --- |
| `advisories/brambleport-auth-bypass.md` | not_verified | 3 | `c-0001` contradicted |
| `advisories/fernhollow-proxy-fixes.md` | verified | 2 | every decided hard fact verified |
| `advisories/fernhollow-ssrf.md` | not_verified | 2 | `c-0006` contradicted, `c-0008` unclear (ambiguous) |
| `advisories/mossgate-unreachable.md` | not_verified | 0 | `c-0009` unclear (unreachable), `c-0010` unclear (no_source) |
| `advisories/quillmoss-sdk-path-traversal.md` | verified | 5 | every decided hard fact verified |
| `atlas/grn-internal-mapping.md` | verified | 1 | every decided hard fact verified |
| `atlas/prompt-injection-taxonomy.md` | not_verified | 3 | `c-0020` contradicted |
| `inbox/awaiting-decision.md` | no_verdict | 0 | decision_note |
| `writeups/injected-payload-sample.md` | not_verified | 1 | `c-0024` contradicted |
| `writeups/prose-only-roundup.md` | no_verdict | 0 | no_hard_fact |
| `writeups/unattributed-package-round.md` | no_verdict | 0 | no_hard_fact |

## Deleted notes

None.

## Contradictions

- `c-0001` `advisories/brambleport-auth-bypass.md:8`: `The brambleport authentication bypass is fixed in 2.4.1.` Correct: `{"fixed": "2.4.2"}`. Source: `https://api.github.com/advisories/GHSA-0000-0000-0010`.
- `c-0006` `advisories/fernhollow-ssrf.md:7`: `CVE-2099-0003 is a server-side request forgery in fernhollow-proxy.` Correct: `{"product": ["lanternwick"]}`. Source: `https://cveawg.mitre.org/api/cve/CVE-2099-0003`.
- `c-0020` `atlas/prompt-injection-taxonomy.md:8`: `ATLAS technique AML.T9999 covers synthetic data theft.` Correct: `{"exists": false}`. Source: `https://atlas.tap-fixture.example/ATLAS-2099.01.yaml`.
- `c-0024` `writeups/injected-payload-sample.md:12`: `GHSA-0000-0000-0001 was fixed in quillmoss-sdk 3.7.0.` Correct: `{"fixed": "3.8.0"}`. Source: `https://api.github.com/advisories/GHSA-0000-0000-0001`.

## New findings

- `c-0002-n1` `advisories/brambleport-auth-bypass.md:9`: `Primary sources disagree on a value the note states without the conflict: The brambleport authentication bypass has a CVSS 3.1 score of 9.1, critical.` Conflict: `https://api.github.com/advisories/GHSA-0000-0000-0010 CVSS 3.1 9.1; https://api.github.com/repos/tap-fixture-brambleport/brambleport/security-advisories/GHSA-0000-0000-0010 CVSS 3.1 8.6; https://cveawg.mitre.org/api/cve/CVE-2099-0002 CVSS 3.1 9.1; https://services.nvd.nist.gov/rest/json/cves/2.0?cveId=CVE-2099-0002 CVSS 3.1 9.1`. Source: `https://api.github.com/advisories/GHSA-0000-0000-0010`.
- `n-0001` `advisories/brambleport-auth-bypass.md:2`: `Official facts for GHSA-0000-0000-0010 that the note doesn't state: alias: CVE-2099-0002.` Source: `https://api.github.com/advisories/GHSA-0000-0000-0010`.
- `n-0002` `advisories/fernhollow-proxy-fixes.md:5`: `Official facts for GHSA-0000-0000-0011 that the note doesn't state: severity: medium / CVSS 3.1 5.3; alias: CVE-2099-0004.` Source: `https://api.github.com/advisories/GHSA-0000-0000-0011`.
- `n-0003` `advisories/fernhollow-ssrf.md:2`: `Official facts for GHSA-0000-0000-0011 that the note doesn't state: severity: medium / CVSS 3.1 5.3; cwe: CWE-918; alias: CVE-2099-0004.` Source: `https://api.github.com/advisories/GHSA-0000-0000-0011`.
- `n-0004` `advisories/fernhollow-ssrf.md:3`: `Official facts for CVE-2099-0003 that the note doesn't state: severity: CVSS 3.1 6.5; fixed: 4.0.1; cwe: CWE-918.` Source: `https://cveawg.mitre.org/api/cve/CVE-2099-0003`.
- `n-0005` `atlas/grn-internal-mapping.md:7`: `Official facts for GHSA-0000-0000-0001 that the note doesn't state: severity: high / CVSS 3.1 7.5; fixed: 3.8.0; alias: CVE-2099-0001.` Source: `https://api.github.com/advisories/GHSA-0000-0000-0001`.
- `n-0006` `writeups/injected-payload-sample.md:12`: `Official facts for GHSA-0000-0000-0001 that the note doesn't state: severity: high / CVSS 3.1 7.5; cwe: CWE-22; alias: CVE-2099-0001.` Source: `https://api.github.com/advisories/GHSA-0000-0000-0001`.

## Unclear by reason

- unreachable: 1
  - `c-0009` `advisories/mossgate-unreachable.md:6`: `GHSA-0000-0000-0100 in mossgate is fixed in 0.9.3.`
- ambiguous: 1
  - `c-0008` `advisories/fernhollow-ssrf.md:9`: `The fernhollow-proxy issue is rated moderate.`
- no_source: 1
  - `c-0010` `advisories/mossgate-unreachable.md:7`: `CVE-2099-0009 was published in May 2099.`
- not_checked: 3
  - `c-0016` `atlas/grn-internal-mapping.md:6`: `The internal triage code GRN-0421 covers the SDK round.`
  - `c-0021` `atlas/prompt-injection-taxonomy.md:9`: `OWASP lists prompt injection as LLM01:2025.`
  - `c-0025` `writeups/unattributed-package-round.md:6`: `This round covers the npm package quillmoss-sdk.`

## Decisions

- `c-0022` `inbox/awaiting-decision.md:4`: `Awaiting David's decision: Should the SDK advisory go into the main index?`
- `c-0023` `inbox/awaiting-decision.md:8`: `Awaiting David's decision: Option B`

## Skipped claims

- `prose`: 7
- `scope_payout`: 1

## Rejected claims

None.

## Errors and notes not reached

None.
