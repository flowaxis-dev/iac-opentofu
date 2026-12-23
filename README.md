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
