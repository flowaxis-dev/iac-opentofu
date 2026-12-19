# iac-opentofu
OpenTofu infrastructure workflows

With OpenTofu 1.11.8 on PATH run `python tools/validate.py examples/basic/infra` and
`python -m unittest discover -s tests`. Use a disposable runner without credentials.
The fixture has no providers or remote modules. Backend-free validation does not prevent downloads or code execution with other inputs.
The mock consumes a synthetic approval in one process. It trusts simulated actions and time, provides no persistent replay protection and never runs plan or apply.

## F5 saved-plan simulation

Use MockState with a temporary SQLite file and a fresh connection per worker. Plan emits canonical synthetic bytes. Approve records one ticket per plan digest with an expiry. Apply acquires a write lock, checks the live stack serial and exact context and consumes the ticket in the same transaction as the serial change. Verify checks the committed digest and serial. Competing writers cannot both consume the same approval.

The local file stores synthetic metadata only. Approvals and time are test inputs. There is no real provider plan inspection, durable operator service or remote lock. The simulated serial models state changes, not out-of-band provider discovery. Roll infrastructure forward with a new plan after reverting source. Never restore a state file for application rollback.
