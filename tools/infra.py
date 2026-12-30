"""Check any OpenTofu directory on a disposable runner without cloud credentials.

Raw provider output is never logged. Failures report the stage, location and summary only.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from tools.validate import check_sources

TESTS = ("*.tftest.hcl", "*.tftest.json", "*.tofutest.hcl", "*.tofutest.json")


def clean(value):
    """Keep consumer text on one line so it cannot start a workflow command."""
    return " ".join(str(value).split()).replace("%", "%25")[:300]


def report(diagnostic):
    where = diagnostic.get("range") or {}
    line = (where.get("start") or {}).get("line", "?")
    print(f"{clean(diagnostic.get('severity', 'error'))}: "
          f"{clean(where.get('filename', '-'))}:{clean(line)}: {clean(diagnostic.get('summary', ''))}")


def messages(text):
    for raw in text.splitlines():
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict):
            yield item


def target(checkout, directory):
    base = checkout.resolve()
    root = base / directory
    if Path(directory).is_absolute() or ".." in Path(directory).parts or root.resolve() != root:
        raise ValueError("working directory must stay inside the checkout")
    return root


def refuse_credentials(checkout):
    """Providers run as this user, so the job must not offer them a token to take."""
    if os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"):
        raise ValueError("this job has id-token: write; run the check in a job without it")
    found = subprocess.run(["git", "config", "--name-only", "--get-regexp", r"^http\..*extraheader$"],
                           cwd=checkout, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    if found.returncode == 0:
        raise ValueError("the checkout keeps a token; set persist-credentials: false in actions/checkout")
    if found.returncode != 1:
        raise ValueError("the git configuration of the checkout cannot be read")


def run(root):
    check_sources(root)
    tested = any(any(folder.glob(p)) for folder in (root, root / "tests") for p in TESTS)
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP", "TF_PLUGIN_CACHE_DIR")
           if k in os.environ}
    with tempfile.TemporaryDirectory() as tmp:
        env.update(TF_DATA_DIR=tmp, HOME=tmp, USERPROFILE=tmp, CHECKPOINT_DISABLE="1",
                   TF_IN_AUTOMATION="1")

        def tofu(arguments, seconds):
            done = subprocess.run(["tofu", *arguments], cwd=root, timeout=seconds, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")
            return done.returncode, done.stdout

        code, out = tofu(["fmt", "-recursive", "-check"], 90)
        if code:
            for name in out.splitlines():
                print(f"needs tofu fmt: {clean(name)}")
            raise ValueError("fmt failed")
        print("tofu fmt passed")

        code, _ = tofu(["init", "-backend=false", "-input=false", "-lockfile=readonly"], 300)
        if code:
            print("possible causes: .terraform.lock.hcl missing or without hashes of the runner "
                  "(tofu providers lock -platform=linux_amd64 -platform=linux_arm64), required_version excluding 1.11.8, "
                  "or an unreachable or private provider registry or module")
            raise ValueError("init failed")
        print("tofu init passed")

        code, out = tofu(["validate", "-json"], 120)
        for result in messages(" ".join(out.splitlines())):
            for diagnostic in result.get("diagnostics", []):
                report(diagnostic)
        if code:
            raise ValueError("validate failed")
        print("tofu validate passed")

        if not tested:
            print("::warning::offline plan NOT exercised: no OpenTofu test files")
            return
        code, out = tofu(["test", "-json"], 300)
        runs = 0
        for item in messages(out):
            if item.get("type") == "diagnostic":
                report(item.get("diagnostic", {}))
            elif item.get("type") == "test_run":
                result = item.get("test_run", {})
                if result.get("status") in ("pass", "fail", "error", "skip"):
                    runs += 1
                    print(f"{result['status']}: {clean(result.get('path'))} {clean(result.get('run'))}")
        if code or not runs:
            raise ValueError("test failed")
        print(f"tofu test passed ({runs} runs)")


if __name__ == "__main__":
    try:
        root = target(Path(sys.argv[1]), sys.argv[2])
        refuse_credentials(Path(sys.argv[1]))
        run(root)
    except Exception as error:
        sys.exit(f"infrastructure check failed: {clean(error)}")
