# iac-opentofu
OpenTofu infrastructure workflows

With OpenTofu 1.11.8 on PATH run `python tools/validate.py examples/basic/infra` and
`python -m unittest discover -s tests`. Use a disposable runner without credentials.
The fixture has no providers or remote modules. Backend-free validation does not prevent downloads or code execution with other inputs.
The mock consumes a synthetic approval in one process. It trusts simulated actions and time, provides no persistent replay protection and never runs plan or apply.
