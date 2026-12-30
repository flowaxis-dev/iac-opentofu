# iac-opentofu
OpenTofu infrastructure workflows

With OpenTofu 1.11.8 on PATH run `python tools/validate.py examples/basic/infra` and
`python -m unittest discover -s tests`. Use a disposable runner without credentials.
The fixture has no providers or remote modules. Backend-free validation does not prevent downloads or code execution with other inputs.
The mock consumes a synthetic approval in one process. It trusts simulated actions and time, provides no persistent replay protection and never runs plan or apply.

## F5 saved-plan simulation

Use MockState with a temporary SQLite file and a fresh connection per worker. Plan emits canonical synthetic bytes. Approve records one ticket per plan digest with an expiry. Apply acquires a write lock, checks the live stack serial and exact context and consumes the ticket in the same transaction as the serial change. Verify checks the committed digest and serial. Competing writers cannot both consume the same approval.

The local file stores synthetic metadata only. Approvals and time are test inputs. There is no real provider plan inspection, durable operator service or remote lock. The simulated serial models state changes, not out-of-band provider discovery. Roll infrastructure forward with a new plan after reverting source. Never restore a state file for application rollback.

## Infrastructure-only pipeline

`.github/workflows/infra.yml` checks one OpenTofu root module, with any provider and no application code. It runs `fmt`, `init -backend=false -lockfile=readonly`, `validate` and, when test files exist, `tofu test`. It never applies to real infrastructure and receives no credentials, secrets or backend.

```yaml
name: Infrastructure
on:
  pull_request:
    paths: ['infra/**', '.github/workflows/infrastructure.yml']
permissions:
  contents: read
jobs:
  infra:
    uses: flowaxis-dev/iac-opentofu/.github/workflows/infra.yml@v1.1.0
    with:
      working-directory: infra
```

Use `v1.1.0`, an immutable tag, or its full commit SHA. The `v1.0.0` tag predates this workflow.

- Commit `.terraform.lock.hcl` with Linux hashes: `tofu providers lock -platform=linux_amd64 -platform=linux_arm64`.
- Set `required_version` to allow OpenTofu 1.11.8.
- Private modules and registries that need credentials are not supported: the job has none.
- For an offline plan, add `tests/*.tftest.hcl` with a `mock_provider` per provider and `command = plan` (see `examples/aws-bucket`). `tofu test` applies by default; without mocks, providers that need no credentials would act on the disposable runner. Without test files the run passes with a warning that the plan was not exercised.
- Failures show the stage, file, line and summary. Run `tofu` locally for the full provider message.

### Run the check as a step

GitHub bills each job of a private repository as at least one minute. To check the infrastructure in the job that already tests the application, use the action instead of the workflow. It runs the same check:

```yaml
jobs:
  test:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803
        with:
          persist-credentials: false
      # the tests of the application
      - name: Check the infrastructure
        if: ${{ !cancelled() }}
        uses: flowaxis-dev/iac-opentofu/.github/actions/infra@v3.5.1
        with:
          working-directory: infra
```

The action exists from `v3.5.1` on. `if: ${{ !cancelled() }}` shows the result of the infrastructure also when a test of the application fails.

To move from the workflow:

1. Add the step, and remove the job that calls `infra.yml`.
2. If a ruleset requires the check of the old job, require the test job instead. Otherwise the pull request waits for a check that never comes.
3. If the old workflow had a `paths` filter, the step now runs with every run of the test job.

What changes with a step:

- **The job is the boundary, and now it is yours.** The providers of the root run on the same runner as the other steps. The workflow gives them a runner of their own with a read-only token. For the step, use a job with `contents: read` only and without secrets, cloud login or environment. If your test job needs any of these, keep the workflow.
- The action refuses a job with `id-token: write` and a checkout that keeps its token. It cannot see secrets or other permissions of the job.
- OpenTofu 1.11.8 stays on `PATH` for the steps that follow.
- The time limit and `concurrency` are those of your job. Use a Linux runner. On ARM, `.terraform.lock.hcl` needs the `linux_arm64` hashes, see [Runner](#runner).

The workflow keeps its input and its result, and calls the same action.

## Runner

`infra.yml`, `plan.yml` and `deploy.yml` take `runner`, `ubuntu-24.04` by default or `ubuntu-24.04-arm`. Any other value fails before a job starts, so no job with credentials goes to a self-hosted machine. On ARM `.terraform.lock.hcl` needs the hashes of `linux_arm64`, with the command above. See [what works on ARM](https://github.com/flowaxis-dev/core/blob/main/docs/runners.md).

## Plan, apply and destroy

> **Not tested in AWS.** The separation by `repository_id:<ID>` is documented by AWS and was only modelled offline here. Do not migrate any state to the new key before confirming, in a real account, that a repository reaches its own key and is refused on the key of another.

Two workflows reach real infrastructure. `plan.yml` shows a plan and changes nothing. `deploy.yml` plans and applies in one run, or plans and destroys when `destroy` is true. There is no approval step: the branch is the decision. `main` delivers to `prod` and `release/**` to `sandbox`, and both workflows refuse any other combination.

```yaml
  plan:
    needs: target
    if: needs.target.outputs.operation == 'plan'
    permissions: {contents: read, id-token: write}
    uses: flowaxis-dev/iac-opentofu/.github/workflows/plan.yml@v3.4.0
    with:
      enabled: ${{ needs.target.outputs.enabled == 'true' }}
      environment: ${{ needs.target.outputs.environment }}
      account-id: ${{ needs.target.outputs.account }}
      region: ${{ needs.target.outputs.region }}
      prefix: ${{ needs.target.outputs.prefix }}
      project: ${{ needs.target.outputs.project }}
      app: ${{ needs.target.outputs.app }}
      service: ${{ needs.target.outputs.service }}
      working-directory: ${{ needs.target.outputs.infra-directory }}
      destroy: ${{ needs.target.outputs.destroy == 'true' }}
    secrets:
      TOFU_ENCRYPTION_PASSPHRASE: ${{ secrets.TOFU_ENCRYPTION_PASSPHRASE }}
      TOFU_INPUTS: ${{ secrets.TOFU_INPUTS }}
```

`deploy.yml` takes the same inputs and `artifact`, the receipt of `lambda-publish.yml` in `flowaxis-dev/cloud-aws`. Without a receipt it keeps the ZIP that is in the state. For a static site it also takes `rollback`, see [Deliver a static site](#deliver-a-static-site). The complete caller, with both workflows, is `examples/delivery/workflow.yml` in `flowaxis-dev/core`.

What a run does:

1. Assumes `<prefix>-plan` or `<prefix>-apply`, from the `<prefix>-access` stack of `flowaxis-dev/bootstrap` `v8`. Role and bucket names come from `prefix`.
2. Opens the state `repository_id:<ID>.json` in `<prefix>-tofu-state-<account>-<region>`. The ID comes from GitHub and is not an input.
3. Saves an encrypted plan and lists addresses and actions. Deletions and replacements stand at the top of the summary and do not stop the run.
4. **Control step.** Refuses the plan, before any change, when it has one of the problems below.
5. Applies exactly the saved plan and requires the next plan to be empty.
6. Writes `repository_id:<ID>.resources.json`, even after a failed apply. It lists the address, type, ID, ARN and name of each resource, and no other value.
7. Turns on the tags of its buckets for IAM (ABAC). S3 ignores `flowaxis:repo` without it, so until then only the control step separates the buckets of the repositories. It needs the AWS provider 6.23 or newer in `.terraform.lock.hcl` and `bootstrap` `v8.3`. Without one of them the run only warns.

### What the control step refuses

- A resource that is in the registry of another repository, by ID, ARN or name, also as the target of a permission, a policy or an import. Some IDs repeat between repositories, such as the stage `$default` or the `statement_id` of a Lambda permission. Those types, in `SCOPED` of `tools/control.py`, count together with their parent, as the `key` of the registry: API and stage, function and statement. What a repository may add to a resource of another is listed in [Use what another repository owns](#use-what-another-repository-owns).
- A policy that lets a role call an API (`execute-api:Invoke`) that is not in a registry of the prefix. Wildcards in the API ID count as such, also in a statement with `Action: "*"`, and so do the AWS managed policies `AdministratorAccess`, `PowerUserAccess` and `AmazonAPIGatewayInvokeFullAccess`.
- A runtime role with the tag `flowaxis:app` of an application of another repository.
- The roles, policies, buckets and OIDC provider of the pipeline.
- A taggable resource without `flowaxis:repo = repository_id:<ID>` and `flowaxis:prefix = <prefix>`. The workflow gives these tags to the AWS provider, so the root needs no change.
- A new permission for an Alexa Smart Home skill (`alexa-connectedhome.amazon.com`) without `event_source_token`, the skill ID. IAM has no condition for it when the permission is added.
- Object Lock in `COMPLIANCE` mode, or in a mode that is only known after apply. Nobody can undo it, not even the root user, and IAM has no condition for the mode.
- A role that trusts IAM Roles Anywhere without `aws:SourceArn` set to whole ARNs of trust anchors with the tag of this repository, or without a condition on the certificate (`aws:PrincipalTag/x509...`). A role that already exists without them is refused too.
- An `aws_rolesanywhere_profile` with a role that is not in the same root, and any `aws_rolesanywhere_trust_anchor`. An administrator creates the anchor.
- `aws_s3_bucket_public_access_block`, `aws_s3_bucket_ownership_controls` and `aws_s3_bucket_acl`. The Apply role refuses them, because one action both closes and opens a bucket. New buckets already block public access and ACLs.
- `aws_cloudfront_origin_access_control`, and cache, origin request and response headers policies of CloudFront. They have no tag, so nothing would tell who owns them. Use the managed ones and the origin access control of the prefix.
- Provisioners, and providers other than `hashicorp/aws`, `hashicorp/archive` and `hashicorp/random`.

A consumer cannot remove the step, because it lives in this workflow and the roles trust only this file at a FlowAxis tag. It is not the last line: the HCL runs in the same job as the credentials, and a hostile expression could read them. The four IAM locks in `flowaxis-dev/bootstrap` hold in that case, and its README lists what they do not cover.

The registry knows only what went through this workflow. Something made by hand, or by a repository that has not run `v3` yet, collides only when AWS refuses the name.

### Use what another repository owns

Applications of the same prefix and account use the resources of each other without a list or an approval. Read the settings with a `data` block, and name the resource in the policy of your own runtime role. What the runtime roles may do is in [Shared use](https://github.com/flowaxis-dev/bootstrap/blob/main/cfn/README.md#shared-use), and needs `bootstrap` `v8.2`.

A repository may also add these to a resource of another. Each addition belongs to the one that made it, and nobody else can change it:

- `aws_apigatewayv2_route`, `aws_apigatewayv2_integration` and `aws_apigatewayv2_api_mapping` in an HTTP API. The owner of the API sets `auto_deploy = true` in its stage.
- `aws_sns_topic_subscription` on a topic.
- `aws_cloudwatch_event_rule` on an event bus.

Changing or deleting the resource itself, its policy, stage or authorizer is refused. Roles and policies are never shared: each application has its own.

Call this workflow as `@v3.2.0`: the tag `v3` stays at the first version. The owner has to run it at `v3.2` once before others can use its Cognito, CloudFront or functions without the prefix in the name, because that run adds `flowaxis:prefix`. Its API must be in the registry for others to call it. A policy that names an API created in the same plan is only known after apply, so the next run checks it.

### A root without a function

A root needs neither a function nor a site. `app` is then only a label that has to pass the validation of the input: use the name of the application. Do not declare the variable `artifact`: OpenTofu ignores what a root does not declare. The message about the missing ZIP can be ignored, and the actions `terraform-plan` and `terraform` do everything.

A root that declares `artifact` needs one deploy with a receipt first, `lambda-deploy` or `site-deploy`. After that the workflow finds the live receipt by itself: in the function, or in the output `site` of a static site.

### Deliver a static site

`modules/static-site` creates a private bucket behind CloudFront, and `examples/aws-static-site` calls it. From another repository its `source` is `git::https://github.com/flowaxis-dev/iac-opentofu.git//modules/static-site?ref=v3.5.0`. With `service: static-site` the deploy workflow also moves the files. Needs `bootstrap` `v8.4` and the receipt of `site-publish.yml` in `flowaxis-dev/cloud-aws` `v7.1`.

How a version goes live:

1. The plan passes the control step. The output `site` must name a bucket of this root, use the receipt of the run, and list files that exist in the ZIP.
2. The Apply role downloads the ZIP by version, checks its SHA-256 and creates the files under `releases/<release>/`. `<release>` is the digest of the ZIP. Files with a hash in their name go to `shared/` once for all versions, so a page that is already open still finds its chunks. Nothing is overwritten.
3. The apply publishes the router, a CloudFront function with the release in its code. That is the switch. The distribution does not change.

Nobody invalidates anything: the router changes the address before the cache looks it up, so each version has its own entries. In the first deploy the bucket does not exist yet, so the files come right after the apply, and the site answers 403 until then.

**Rollback.** `rollback: true` makes the version before the live one live again, without a build. The registry keeps both receipts, so a second rollback returns to the newer one. The rest of the root is applied from the current commit. The action `terraform` keeps the version that is live. To go further back, revert in Git and deploy.

What to know before using it:

- **The variables `artifact` and `site_access_control` come from the workflow.** The second is the ID of the origin access control `<prefix>-site`, which the access stack creates once for the prefix. The bucket policy only lets the own distribution read, so other sites of the prefix cannot use it to get in.
- **The root must have the output `site`**, as in the example.
- **`fallback` answers every address without a dot that is not in `pages`**, for the routes of a single-page application. An address with a dot is a file, and a missing file answers 403.
- **Headers come from a function**, `content_security_policy` and `headers`, because an own response headers policy is refused. CloudFront does not run it when the origin answers 400 or more, and API routes keep the headers of the API.
- **Browsers revalidate HTML on every visit and keep hashed files for a year.** A name counts as hashed with 8 characters `A-Z0-9` or 16 to 20 hexadecimal ones before the extension, and at least one letter among them. The same name with other content stops the deploy.
- **Old versions stay in the bucket.** Nothing deletes them until `infra.destroy`, which empties the bucket first.
- **Changing `app` or `prefix` replaces the bucket**, and S3 does not delete one with files. Create a second site instead.
- Each function has a limit of 10 KB, for the sum of the prelude, the redirects and the `pages`. With only `pages`, that is about 200.

**Own code at the entrance.** `viewer_request_prelude` is JavaScript that runs before the router, and on every path of `api_routes` in a second function, `<prefix>-<app>-api`. Without it the APIs would be outside the protection. It is the body of a function with the parameter `event`:

```hcl
viewer_request_prelude = var.access_token_sha256 == null ? null : templatefile("${path.module}/gate.js.tftpl", { sha256 = var.access_token_sha256 })
```

- Return an object with `statusCode` to answer. With anything else, also `return event.request`, the request goes on, with the changes that the code made in `event.request`.
- In CloudFront a `Set-Cookie` goes into `cookies` of the answer and not into `headers`: `cookies: { access: { value: "...", attributes: "Path=/; Secure; HttpOnly" } }`.
- CloudFront does not run the function of the headers on these answers, so `content_security_policy` and `headers` are not on a 403 or a redirect. Put what they need in the answer.
- It is synchronous: no `await`, and no `import`. `require('crypto')` works. An error in the code gives an error to the visitor and does not open the site.
- The code is in the plan, in the state and in CloudFront. Put the SHA-256 of a token there, never the token.
- It guards what goes through this distribution. The address of the API itself, such as `execute-api`, stays open: the API keeps its own authorizer.

[`gate.js.tftpl`](examples/aws-static-site/infra/gate.js.tftpl) of the example opens a sandbox only with a cookie, which `/?access=<token>` sets.

**Redirects.** `redirects = { "/old" = "/new" }` answers 301, after the prelude and before `pages` and files. `/old` and `/old/` are the same address. The new address is a path or starts with `https://`, and is used exactly as written: the query string of the visitor is dropped. Paths of `api_routes` do not reach the router, so a redirect there has no effect. Browsers keep a 301 for a long time, so test the address first.

**APIs on the same origin.** `api_routes` sends a path to an HTTP API, also one of [another repository of the prefix](#use-what-another-repository-owns): read its address with `data "aws_apigatewayv2_api"`, as in the example. No permission is needed for that, because CloudFront calls the public address. The API gets the whole path, every header but `Host`, and is never cached. Its own authorizer still decides who may call it.

**Own domain.** CloudFront reads certificates only in `us-east-1`. The root may set `region = "us-east-1"` in the certificate, as in the example, or use a second `provider "aws"` with an alias: the tags reach both. A new domain takes two deploys, first the certificate and then `aliases`, because its DNS record is made outside. Route 53 and WAF stay out of the pipeline by decision: a DNS zone and a web ACL are shared by several applications and have no owner in this model.

### Keep backups that nobody can delete

`modules/protected-bucket` creates a bucket for a machine outside AWS, and `examples/aws-retention` calls it. The machine enters with a certificate through IAM Roles Anywhere and only adds objects. It cannot read, overwrite or delete.

1. An administrator launches [`trust-anchor.yaml`](https://github.com/flowaxis-dev/bootstrap/blob/main/cfn/README.md#trust-anchors) with the ID of the repository.
2. The root calls the module with the ARN of that anchor. The pipeline creates the bucket, the role and the profile.
3. The machine runs `aws_signing_helper` with the outputs `trust_anchor_arn`, `profile_arn` and `role_arn`.

What to know before using it:

- **The mode is always `GOVERNANCE`.** The roles in `admin_arns` can lift it, and nobody else. Name a role that a person assumes with MFA.
- **The bucket policy shuts everybody else out**, other pipelines and applications included. It recognizes the pipeline of this repository by the subject of its token, which nobody tested in AWS yet. If that fails, the pipeline is refused, and a role in `admin_arns` fixes the policy.
- **Every upload needs `If-None-Match: *`**, also the call that completes a multipart upload. Without it the upload is refused, because it could cover an older object.
- **The bucket, its policy and its lock have `prevent_destroy`.** `infra.destroy` stops at the plan.
- **Do not tag the bucket with `put-bucket-tagging`.** With ABAC on, S3 accepts only `TagResource` and `UntagResource`. The provider already uses them.

### Setup and use

- The repository must ask GitHub for the subject `repository_id:<ID>` and have the environments `sandbox` and `prod`. See `docs/pipeline-v2.md` in `flowaxis-dev/core`.
- The root declares `backend "s3" {}` and enforces encryption of state and plan. A root without that block or with a plain-text plan is refused.
- Keep `TOFU_ENCRYPTION_PASSPHRASE` somewhere safe outside GitHub too. Without it the encrypted state cannot be read.
- The workflow sets the variables `target_account`, `encryption_passphrase`, `artifact` and `site_access_control`. `TOFU_INPUTS` is a JSON object with any other private variable.
- One change runs at a time per environment, and the S3 lock file also covers runs outside this workflow.
- A run refuses a commit that is no longer the newest one of its branch, so re-running an old run cannot roll back a newer deployment. Revert in Git instead, or use `rollback` for a static site.
- If apply fails, fix the cause and run it again. It makes a new plan from the current state.
- A bucket with objects other than the files of a static site, or any resource with its own deletion protection, still stops a destroy.

### Migrate from `v2`

`v2` keeps working with the roles of `<prefix>-app-<app>`. To move, follow [Migrate to v8](https://github.com/flowaxis-dev/bootstrap/blob/main/cfn/README.md#migrate-to-v8): an administrator copies the state once to the new key, and the first plan must show only the new tag. The inputs `plan-role`, `apply-role`, `state-bucket`, `state-prefix`, `approved-plan`, `approved-run` and `allow-destroy` no longer exist.

`modules/lambda-runtime` creates an ARM64 `provided.al2023` function from the publish receipt, with zero reserved concurrency by default. See `examples/aws-lambda`. `modules/static-site` is in [Deliver a static site](#deliver-a-static-site), and `modules/protected-bucket` in [Keep backups that nobody can delete](#keep-backups-that-nobody-can-delete).
