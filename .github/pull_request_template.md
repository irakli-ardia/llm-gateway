## What and why

<!-- One or two sentences. Link the issue or discussion. -->

## Checks run locally

| Check | Result |
| --- | --- |
| `make lint` | |
| `make typecheck` | |
| `make test` | |
| `node scripts/checks/docs-check.mjs` | |
| Runtime verification | <!-- what you exercised, where --> |

Skipped checks and why:

## Docs updated

- [ ] Public docs (`README.md`, `docs/`) match the change
- [ ] A changed boundary or rule is explained in the description above

If any check above is unverified, the author adds `do-not-merge` once after opening (the agent may draft the command); the author removes it only after every relevant check passed on the final commit. The label blocks merging only if `Merge gate` is a required check.
