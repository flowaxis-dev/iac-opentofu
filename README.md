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

- Commit `.terraform.lock.hcl` with Linux hashes: `tofu providers lock -platform=linux_amd64`.
- Set `required_version` to allow OpenTofu 1.11.8.
- Private modules and registries that need credentials are not supported: the job has none.
- For an offline plan, add `tests/*.tftest.hcl` with a `mock_provider` per provider and `command = plan` (see `examples/aws-bucket`). `tofu test` applies by default; without mocks, providers that need no credentials would act on the disposable runner. Without test files the run passes with a warning that the plan was not exercised.
- Failures show the stage, file, line and summary. Run `tofu` locally for the full provider message.

## Plan and apply

`.github/workflows/deploy.yml` changes real infrastructure. The `plan` job uses a read-only role, saves an encrypted plan and lists addresses and actions. The `apply` job uses another role, checks the digest, applies exactly that file and requires the next plan to be empty. Between them, a person has to approve the plan. There are two ways:

- **Required reviewers.** If the environment `<environment>` names reviewers, the same run pauses before `apply`. GitHub offers this for public repositories on every plan, and for private ones only on Enterprise.
- **A second run by hand.** Otherwise the run ends after the plan, changes nothing and prints a run ID and a digest. Start the workflow by hand on the same branch with those two values. The digest covers the encrypted plan and the artifact receipt. The plan must come from a successful run of the same commit and expires in one day.

Anyone who can start workflows in the repository can give the second kind of approval. It proves a deliberate step, not a second person.

```yaml
on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      approved-plan: { type: string, default: '' }
      approved-run: { type: string, default: '' }
jobs:
  # target and publish come first. Give publish the condition: inputs.approved-plan == ''
  deploy:
    needs: [target, publish]
    if: ${{ !cancelled() && !failure() }}
    permissions:
      actions: read
      contents: read
      id-token: write
    uses: flowaxis-dev/iac-opentofu/.github/workflows/deploy.yml@v2
    with:
      enabled: ${{ needs.target.outputs.enabled == 'true' }}
      environment: prod
      account-id: ${{ needs.target.outputs.account }}
      region: ${{ needs.target.outputs.region }}
      plan-role: ${{ needs.target.outputs.plan-role }}
      apply-role: ${{ needs.target.outputs.apply-role }}
      state-bucket: example-tofu-state-${{ needs.target.outputs.account }}-${{ needs.target.outputs.region }}
      state-prefix: example-api
      artifact: ${{ needs.publish.outputs.artifact }}
      approved-plan: ${{ inputs.approved-plan }}
      approved-run: ${{ inputs.approved-run }}
    secrets:
      TOFU_ENCRYPTION_PASSPHRASE: ${{ secrets.TOFU_ENCRYPTION_PASSPHRASE }}
      TOFU_INPUTS: ${{ secrets.TOFU_INPUTS }}
```

- `v2` does not exist until this version is tagged.
- The roles and buckets come from `cfn/access` in `flowaxis-dev/bootstrap`. The subjects use the environments `<environment>-plan` and `<environment>`.
- The root declares `backend "s3" {}` and enforces plan encryption. A root without that block or a plain-text plan is refused.
- One apply runs at a time per environment and application, and the S3 lock file also covers runs outside this workflow.
- Keep `TOFU_ENCRYPTION_PASSPHRASE` somewhere safe outside GitHub too. Without it the encrypted state cannot be read.
- The workflow sets the variables `target_account`, `encryption_passphrase` and, when given, `artifact`. `TOFU_INPUTS` is a JSON object with any other private variable.
- A plan that deletes or replaces a resource fails unless `allow-destroy` is true.
- If apply fails, fix the cause and run the workflow again. It makes a new plan from the current state.
- Apply refuses a commit that is no longer the newest one of its branch, so re-running an old run cannot roll back a newer deployment. Revert in Git instead.

`modules/lambda-runtime` creates an ARM64 `provided.al2023` function from the publish receipt, with zero reserved concurrency by default. See `examples/aws-lambda`.
