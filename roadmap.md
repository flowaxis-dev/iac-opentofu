# Roadmap

- P0 in review — Backend-free OpenTofu validation and approval simulation.
- P0 next — Bind real saved plan inspection to protected state, durable authorization and lock ownership before implementing apply.
- Before publication, verify compatibility with Core, CI and security checks.
- F4 in review — validate a clean checkout from Core with OpenTofu 1.11.8. Qualify provider sources separately.
- F5 in review — atomic approval consumption, exact synthetic plan and per-stack drift checks. Real provider qualification remains separate.
- F7 in review — validate the exact merge candidate and secret scan before enabling required checks.
- P0 in review — reusable infrastructure-only check for any provider with mocked offline plan. Real plan and apply stay out until protected state and authorization exist.
- In review — real plan and apply (`deploy.yml`) and the ARM64 Lambda module. Next: tag as `v2` after merge, then run once in a real account with authorization.
- In review — Lambda example with the fixed boundary of `bootstrap` `v7`. Merged.
- In review — Plan, apply and destroy in one run, state and registry by repository ID, and the control step. Next: tag as `v3` after `bootstrap` `v8`, then try the custom subject against an empty bucket in a real account before moving any state.
- In review — Ownership of types whose ID repeats (`SCOPED`). Next: in a real account, change a stage `$default` while another repository has one.
- In review — Shared use between repositories of a prefix. Next: after the update of the access stack to `bootstrap` `v8.2`, add a route to an API of another repository in a real account.
- In review — Protected retention: control rules, ABAC and `modules/protected-bucket`. Next: in a sandbox account, after the access stack is on `bootstrap` `v8.3`, apply the example, confirm an empty second plan, and try to read, overwrite and delete as the machine.

- Release flow in use: pull requests and tags are created by Core `flow.yml`. Next: confirm the first automatic tag of this repository.
- In review — Static sites: `modules/static-site`, upload and rollback in `deploy.yml`. Next: in a sandbox account, after the access stack is on `bootstrap` `v8.4`, deploy two versions of one site, roll back, and open an API route.
- In review — `viewer_request_prelude` and `redirects` of `modules/static-site`. Next: tag `v3.5.0`, then open and close a sandbox of `mfe-luxor` with the gate, on the site and on an API route.
- In review — Infrastructure check as a step (`.github/actions/infra`). Next: after the tag, move the check of one consumer into its test job.
