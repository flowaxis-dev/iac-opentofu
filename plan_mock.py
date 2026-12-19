"""In-memory simulation only. No state access, plan execution or durable approvals."""
from dataclasses import dataclass
from hashlib import sha256


@dataclass(frozen=True)
class Context:
    repository_id: str
    revision: str
    run_attempt: str
    environment: str
    account: str
    region: str
    stack: str
    state_key: str
    state_version: str
    config_digest: str
    lock_digest: str
    artifact_digest: str
    executor: str


class MockApproval:
    def __init__(self, context, saved_plan, actions, expires):
        if not saved_plan or not actions or any(a not in ("create", "update", "no-op") for a in actions):
            raise ValueError("unsupported plan")
        if not all(vars(context).values()) or context.environment not in ("hom", "prod"):
            raise ValueError("incomplete context")
        self.binding = (context, sha256(saved_plan).digest())
        self.expires = expires
        self.used = False

    def consume(self, context, saved_plan, now):
        if self.used or now >= self.expires or self.binding != (context, sha256(saved_plan).digest()):
            raise ValueError("stale or mismatched approval")
        self.used = True
