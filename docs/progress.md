# Engineering checkpoint

## 2026-12-19 · Backend-free OpenTofu validation and approval simulation

Initial integration targets `release/0.1.0` from `feature/offline-foundation`.
See the [pull request and checks](https://github.com/flowaxis-dev/iac-opentofu/pulls?q=is%3Apr+head%3Afeature%2Foffline-foundation) for the exact head and merge candidate. Local scope only. No release or cloud qualification.

Two unit tests and provider-free fmt, init and validate with OpenTofu 1.11.8.

Next step — Bind real saved plan inspection to protected state, durable authorization and lock ownership before implementing apply.

## 2026-12-19 · F4 integration

PR #1 restricts Feature inputs and emits only stage status. Tests assert exact command order, no backend, read-only lock, early stop and rejection of state. Core pins this adapter after build, tests and artifact validation. Provider policy remains pending.

## 2026-12-19 · F5

[PR #1](https://github.com/flowaxis-dev/iac-opentofu/pull/1) adds a SQLite simulation and tests across connections. Six tests cover plan/context tampering, expiry, stack isolation, competing applies, stale state, validation and replay after restart. Next exercise the pinned model with Core. There is no real plan or apply.

## 2026-12-19 · F7 governance

PR #1 verifies merge parents, route, secrets and applicable checks. Review the latest flowaxis-merge job on the current candidate. No ruleset was changed and no major version was published.

## 2026-12-23 · Infrastructure-only workflow

`infra.yml` checks any OpenTofu root module without an application: fmt, backend-free init with a read-only lock, validate and mocked `tofu test`. No credentials, state, plan file or apply. `examples/aws-bucket` exercises it in Library checks. Core does not call it and its pins are unchanged. Outstanding: a new immutable tag needs a separate decision.

## 2026-12-23 · v1.1.0 release

The owner authorized promoting the infrastructure-only workflow to `main` and tagging it as `v1.1.0`, which the README now references. `v1.0.0` is unchanged and no moving major tag exists. Consumption from an external repository is not yet qualified.
