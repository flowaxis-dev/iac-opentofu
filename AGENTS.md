# Engineering rules

Read roadmap.md and docs/progress.md before changes. Follow the FlowAxis Core contract.
Keep tests offline with synthetic identifiers. Never commit credentials, plans or state.
Use feature branches and reviewed PRs into release branches. Preserve protections.
Real operations, permissions changes and publication need separate authorization.
Update progress and roadmap with test scope and outstanding risks.
Keep Feature validation (`infra.yml` and `.github/actions/infra`) backend-free. Only `deploy.yml` may use a backend and credentials. Do not log raw provider output or accept existing state.
Keep synthetic state in temporary directories. Require concurrent replay and stale serial tests for changes to saved-plan approval.
Preserve the flowaxis-merge result check and the read-only review workflow. Pin shared cross-repository workflows by commit.
