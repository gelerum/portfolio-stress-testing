# SMLT and BO-P13: issuer credit pilot acceptance

This historical record covers a separate two-position educational pilot. It is not a statement about current deployment availability, a live account or the default [portfolio workflow](../../README.md). Local Registry approvals, service addresses and report access credentials are not distributed with the project.

## Pinned implementations

| Module | Version | SHA-256 of YAML |
| --- | ---: | --- |
| [fixed_bond_two_flows](../../services/module-registry/modules/base/fixed_bond_two_flows.v1.yaml) | 1 | `ec8fa732f76d75adf8bb7cc12b6c47bc017e856afff6e38e769397fd231aa55a` |
| [bond_default_recovery](../../services/module-registry/modules/base/bond_default_recovery.v1.yaml) | 1 | `849a69cff1694748f590d56f3966f60339023ebaf8d31a6f025d32aa4943a574` |
| [pilot_issuer_positions](../../services/module-registry/modules/base/pilot_issuer_positions.v1.yaml) | 1 | `8f8bbb46882cbaf2807c67787f9c68d004697619a4bcb8508461effe55d749c4` |

The pilot recorded developer approval of these references following review. An earlier review confused a per-bond price with a position value. The evidence was updated to include the field name rather than changing the candidate, reference numbers or admission criteria. A separate generated recovery draft passed review for its originating run only; it did not replace the pinned version.

## Evidence and limits

- Market Data read an exported archive with an independently configured SHA-256 of `d6178a09ee84e1132b16705bc43e098a0296d26aa9d5a7c6782fe98e03bb7719`. Do not replace the expected digest merely to accept a changed export.
- Before admission, the staging checks recorded blocked requests and no stored reports. Browser checks at 320, 390 and 1440 pixels covered the blocked cards, not successful execution. A separate PostgreSQL 17 restart check used a test Registry.
- The subsequent admitted pilot recorded three matching reports after a Simulation Service restart and three additional HTTP submissions and reads. An invalid receipt did not retrieve a report. These are historical observations, not current CI assertions.

All three variants used a shared snapshot, one comparison date, two modeled positions out of two and an end-date baseline of 68,817.50 RUB.

| Scenario | Stress minus baseline (RUB) |
| --- | ---: |
| `issuer-credit-yield` | −103.51 |
| `issuer-credit-joint` | −3,072.51 |
| `issuer-credit-default` | −26,550.00 |

The figures are conditional repricings, not default probabilities, expected losses or a measure of forecast accuracy.

## Repeat acceptance in an isolated environment

1. Review the [pilot overlay](../../compose.issuer-credit.yaml) and [input exporter](../../examples/issuer_credit_demo.py). Use a separate input directory and database, keep the frontend on loopback and supply distinct pilot credentials. Do not copy production holdings or tokens.
2. Verify the archive pin, candidate hashes and corresponding passing reviews. Changed bytes require a new version and [qualification](../../examples/issuer_credit_qualification.py). The Registry is authoritative; this table is not an approval.
3. Use the [release checker](../../examples/issuer_credit_release_check.py) in `run` mode, retain the evidence privately, restart only the isolated Simulation Service, then use `read-back` with the original evidence. Publish the local catalog atomically only after the comparison succeeds.
4. Check the original receipt, coverage, date and position contributions through the local HTTP interface. Keep live provider, test Registry, application restart and browser checks separate. No public deployment is needed for this procedure.
