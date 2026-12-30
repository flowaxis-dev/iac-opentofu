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

## 2026-12-25 · Plan and apply

`deploy.yml` and `tools/deploy.py` run a saved, encrypted plan with separate Plan and Apply roles. Apply also refuses a commit that is no longer the newest of its branch. Nine tests run the real OpenTofu 1.11.8 binary on a local backend with the built-in `terraform_data` resource: convergence, replacement refusal, altered and stale plans, missing encryption, perpetual difference and redacted output. `modules/lambda-runtime` and `examples/aws-lambda` pass validation and a mocked plan with AWS provider 5.100.0. The S3 backend, its lock, OIDC and the AWS provider were not exercised against an account. This changes the earlier rule that kept real plan and apply out: the owner approved building them on 2026-12-25, not running them.

Approval added the same day: apply now needs a required reviewer on the environment or a manual run that names the planning run and the plan digest. A root without an S3 backend is refused, because OpenTofu would otherwise keep the state on the runner. `integration/` runs OpenTofu with its S3 backend against moto 5.2.7: encrypted state, one apply per plan, a held lock and parallel applies with one winner. The two GitHub paths of the approval were tested as functions, not in a live run.

The Lambda example uses the fixed boundary `<prefix>-runtime-ceiling` of `bootstrap` `v7` and tags its role with `flowaxis:app`. Only the example changed: `deploy.yml` and the modules are the same as in `v2`, so no new tag is needed. Existing applications keep working with their own boundary.

## 2026-12-26 · One run, central roles

`plan.yml` is new and `deploy.yml` was rewritten for `v3`. The branch decides the environment and there is no approval between plan and apply, by decision of the owner. `tools/approval.py` was removed. State and registry are named by the repository ID. `tools/control.py` checks each plan before a change: other repositories, the pipeline itself, the tag `flowaxis:repo`, provisioners and providers. Unit tests run the real OpenTofu 1.11.8. `integration/` runs plan, deploy, register and destroy with the S3 backend against moto 5.2.7. A local run with the real AWS provider 5.100.0 against moto confirmed the default tag, the registry, the refusal of a collision and of a foreign tag, and the destroy, with a topic and a log group. The Lambda resources ran only with mocks. Nothing ran in a real account, and the custom subject as a policy variable is not confirmed.

The account test of the custom subject was skipped by decision of the owner. The README now says that it is untested and that no state may move before it.

## 2026-12-26 · Release flow

`release-flow.yml` calls the flow of Core `v2.1.0`: it opens the pull requests from a change to `release/X.Y.Z` and from there to `main`, and the merge into `main` creates the tag. People only merge. From here on each version has its own release branch, instead of the fixed `release/0.1.0`. No library code changed.

## 2026-12-26 · Core pin

The Core reusable workflows in this repository are pinned to the commit of v2.1.0, `f1f4c97c6bd4cab9e2c6f4884ad33e305330a731`. Verified by the pull request checks only. No cloud qualification.

## 2026-12-27 · IDs that repeat

The control step refused to change, delete or forget a stage `$default` or a Lambda permission when another repository had registered the same ID. 22 types with such an ID now count together with their parent, and the registry keeps that as `key`. The list comes from reading how the AWS provider sets the ID of each resource (source of 2026-12-23). Values of `random` and `archive` no longer have an owner: every `random_password` has the ID `none`. A function is also recognized by an ARN or a qualified name. Registries without `key` keep working: the ARN or the check of the parent decides, and for types without either the ID still does until the owner runs this version. Verified with unit tests and hand-written plans. Nothing ran in a real account.

## 2026-12-26 · Shared use

By decision of the owner, applications of a prefix use the resources of each other, and only roles and policies stay per application. `tools/control.py` accepts routes, integrations, domain mappings and subscriptions in resources of other repositories and keeps each addition with its creator. It requires the new tag `flowaxis:prefix`, refuses policies on the event bus and topic of another repository, and refuses `execute-api:Invoke` on an API that no registry of the prefix has, because IAM cannot limit that action to a prefix. Unit tests cover each case and what stays refused, with hand-written plans. The integration suite confirmed the two default tags with the real AWS provider 5.100.0 against moto. Nothing ran in a real account, and no shared HTTP API was created.

## 2026-12-27 · Protected retention

The owner approved this with the wide permissions of `bootstrap` `v8.3`. `tools/control.py` now refuses Object Lock in `COMPLIANCE`, trusts in IAM Roles Anywhere without an own anchor and a certificate, profiles with roles of another root, trust anchors, and the three bucket resources that the Apply role refuses anyway. The owner of an anchor comes from its tag, read with the AWS CLI. The register step turns on ABAC in the buckets of the repository, so that the IAM lock by owner reaches them, and only warns when it cannot. `modules/protected-bucket` and `examples/aws-retention` are new.

Verified: unit tests for each refusal with hand-written plans, and the mocked tests of the example. A plan of the module with the real AWS provider 6.75.0 passed the control step, and was refused with another owner of the anchor and with `COMPLIANCE`. Against moto, without the profile, which moto does not have, the module applied and the second plan was empty, also with ABAC on. moto drops the tags of `CreateBucket`, so they were set by hand there. The bucket policy was evaluated offline with the model of `bootstrap`.

Not verified: a real account, Access Analyzer, a login with a certificate, and the subject of the token in a bucket policy.

## 2026-12-27 · Trust anchors next to other registries

`v3.3.0` refused every trust in IAM Roles Anywhere with "the trust policy cannot be read" as soon as another repository of the prefix had a registry. In `check_plan`, the loop over the registries reused the name of the function that reads the owner of an anchor. It only refused too much and never let a foreign anchor through. The rules are unchanged. A unit test failed before the fix and now covers, with other registries present, an own anchor, a foreign one, one without a readable tag, a missing certificate condition and `COMPLIANCE`. Nothing ran in a real account.

## 2026-12-27 · Static sites

The owner asked for static sites with the model of the functions: central roles, a receipt, plan and apply as the only door. `modules/static-site` and `examples/aws-static-site` are new. `tools/site.py` uploads the files of the receipt with the Apply role, `deploy.yml` got `service` and `rollback`, and the registry keeps the live and the previous receipt. The control step refuses the CloudFront resources without an owner tag. `plan.yml` and `deploy.yml` without `service` behave as before.

The switch is the code of a CloudFront function and not the origin path of the distribution. The function changes the address before the cache lookup, so no invalidation is needed, and hashed files can stay shared between versions.

Verified: unit tests, the edge functions in Node.js against the same names as the upload, and the mocked tests of the example. Against moto, with the real AWS provider 6.75.0 and the AWS CLI, a site went through first deploy, second version, rollback, repeated run, rollback to the newer version and destroy. A plan of the whole module with the real provider passed the control step. The root against moto has no distribution, and it ignores the tags of the bucket, which moto drops.

Not verified: a real account, CloudFront itself, how long a switch takes at the edge, and the size of a real Angular build.

## 2026-12-27 · Prelude and redirects of static sites

`modules/static-site` takes `viewer_request_prelude`, code of the application that runs before the router and, in a second function, on every API route, and `redirects`, answered with 301 by the router. The limit of 10 KB now counts bytes of the whole function, and no longer characters. Without a prelude there is no second function. An update to this version publishes the router once more, because its code has the list of redirects.

Verified: the functions in Node.js, with the gate of the example, and the mocked tests of the module and of the example with OpenTofu 1.11.8 and the AWS provider 6.75.0. Not verified: CloudFront itself, which runs its own JavaScript engine, and a real account.

## 2026-12-29 · GitHub App in the release flow

`release-flow.yml` and the review check use Core `v3.0.0`. The pull requests of the flow are opened with a token of the GitHub App in `FLOW_APP_CLIENT_ID` and `FLOW_APP_PRIVATE_KEY` instead of `FLOW_TOKEN`, so their checks start without a click. Without the App the run fails and says what is missing. The tag still uses `GITHUB_TOKEN`.

## 2026-12-29 · Infrastructure check as a step

`.github/actions/infra` offers the check of `infra.yml` as a step, so that a caller can run it in its test job and pay for one job. `infra.yml` calls the same action, with the same input, permissions and separate runner. `tools/infra.py` now refuses a job with `id-token: write` and a checkout that keeps a token, because providers of the caller run there. It cannot see other secrets of the job, so the README tells callers that need them to keep the workflow.

Verified: unit tests of the refusals, and the examples with OpenTofu 1.11.8. Library checks runs the action both ways, through the workflow and as a step. Not verified: a caller in another repository.

## 2026-12-30 · Choice of the runner

The workflows take `runner`, `ubuntu-24.04` by default or `ubuntu-24.04-arm`, from a closed list. Library checks now run on both, including the state against a local S3 emulator. The examples have the provider hashes of `linux_arm64`: without them `validate` failed on ARM. Nothing ran against AWS.
