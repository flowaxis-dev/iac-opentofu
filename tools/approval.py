"""Decide, without cloud credentials, whether a saved plan may reach the apply job.

A plan needs a person. Either the GitHub environment has required reviewers and pauses the apply job, or
someone starts the workflow by hand with the digest and the run of the plan they read. Anything else stops.
"""
import json
import os
import re
import subprocess
import sys

from tools.infra import clean


def api(path):
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    if done.returncode:
        if "HTTP 404" in done.stderr:
            return None
        raise ValueError("GitHub API request failed")
    return json.loads(done.stdout)


def reviewed(environment):
    """True only when the environment names at least one reviewer."""
    rules = (environment or {}).get("protection_rules") or []
    return any(rule.get("type") == "required_reviewers" and rule.get("reviewers") for rule in rules)


def decide(environ, get=api):
    """Return the outputs of the gate: ready, run and sha256."""
    repository, name = environ["GITHUB_REPOSITORY"], environ["ENVIRONMENT"]
    digest, run = environ.get("APPROVED_PLAN", ""), environ.get("APPROVED_RUN", "")
    if not digest and not run:
        ready = reviewed(get(f"repos/{repository}/environments/{name}"))
        return {"ready": ready, "run": environ["GITHUB_RUN_ID"], "sha256": environ["PLAN_SHA256"]}
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or not re.fullmatch(r"[1-9][0-9]{0,19}", run):
        raise ValueError("approved-plan needs a SHA-256 digest and approved-run a run ID")
    if environ["GITHUB_EVENT_NAME"] != "workflow_dispatch":
        raise ValueError("a plan is approved only by starting the workflow by hand")
    if run == environ["GITHUB_RUN_ID"]:
        raise ValueError("a run cannot approve its own plan")
    found = get(f"repos/{repository}/actions/runs/{run}")
    if not found or found.get("status") != "completed" or found.get("conclusion") != "success":
        raise ValueError("the planning run did not finish successfully")
    if found.get("head_sha") != environ["GITHUB_SHA"]:
        raise ValueError("the plan was made from another commit; plan again")
    if f"refs/heads/{found.get('head_branch')}" != environ["GITHUB_REF"]:
        raise ValueError("the plan was made from another branch")
    if found.get("event") not in ("push", "workflow_dispatch"):
        raise ValueError("the plan came from an event that cannot deploy")
    return {"ready": True, "run": run, "sha256": digest}


def main():
    result = decide(os.environ)
    if result["ready"]:
        text = f"Plan `{result['sha256']}` may continue to the apply job."
    else:
        text = ("Waiting for approval. Nothing was applied. Read the plan above, then start this workflow by hand "
                f"on the same branch with approved-run `{result['run']}` and approved-plan `{result['sha256']}`. "
                "The saved plan expires in one day.")
    print(text)
    for name, value in (("GITHUB_STEP_SUMMARY", text), ("GITHUB_OUTPUT", "\n".join(
            f"{k}={str(v).lower() if isinstance(v, bool) else v}" for k, v in result.items()))):
        if os.environ.get(name):
            with open(os.environ[name], "a", encoding="utf-8") as stream:
                stream.write(value + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"approval failed: {clean(error)}")
