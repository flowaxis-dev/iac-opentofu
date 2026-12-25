"""Plan and apply one OpenTofu root with a remote backend.

The plan is saved, inspected and handed to a separate job. Raw OpenTofu output is never logged:
only diagnostics summaries, resource addresses and actions are printed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from tools.infra import clean, messages, report, target
from tools.validate import check_sources

KEEP = ("PATH", "HOME", "SystemRoot", "TEMP", "TMP", "TF_PLUGIN_CACHE_DIR", "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION", "AWS_DEFAULT_REGION")


def variables(account, passphrase, inputs, artifact):
    """Return TF_VAR_* values. OpenTofu ignores the ones a root does not declare."""
    if len(passphrase) < 32:
        raise ValueError("TOFU_ENCRYPTION_PASSPHRASE needs at least 32 characters")
    values = json.loads(inputs or "{}")
    if not isinstance(values, dict):
        raise ValueError("TOFU_INPUTS must be a JSON object")
    reserved = {"target_account", "encryption_passphrase", "artifact"} & set(values)
    if reserved:
        raise ValueError("TOFU_INPUTS sets reserved names: " + ", ".join(sorted(reserved)))
    values.update(target_account=account, encryption_passphrase=passphrase)
    if artifact:
        values["artifact"] = json.loads(artifact)
    return {f"TF_VAR_{k}": v if isinstance(v, str) else json.dumps(v) for k, v in values.items()}


def receipt(saved):
    """The artifact receipt travels beside the plan, so an approved run does not publish again."""
    return saved.with_name("artifact.json")


def digest(saved):
    """What a person approves: the encrypted plan and its artifact receipt."""
    parts = [hashlib.sha256(path.read_bytes()).hexdigest() for path in (saved, receipt(saved)) if path.exists()]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def changes(shown):
    """List (address, actions) for everything the plan would change, outputs included."""
    found = [(item["address"], item["change"]["actions"]) for item in shown.get("resource_changes", [])]
    found += [(f"output.{name}", item["actions"]) for name, item in shown.get("output_changes", {}).items()]
    return [(address, actions) for address, actions in found if actions not in (["no-op"], ["read"])]


def destroys(found):
    return [address for address, actions in found if "delete" in actions and not address.startswith("output.")]


class Tofu:
    def __init__(self, root, backend, values, data, kind="s3", wait="60s"):
        self.kind, self.wait = kind, wait
        self.root = root
        self.backend = backend
        self.env = {k: os.environ[k] for k in KEEP if k in os.environ}
        self.env.update(values, TF_DATA_DIR=str(data), CHECKPOINT_DISABLE="1", TF_IN_AUTOMATION="1")

    def run(self, stage, *arguments, ok=(0,), seconds=1200):
        done = subprocess.run(["tofu", stage, *arguments], cwd=self.root, env=self.env, timeout=seconds,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        if done.returncode not in ok:
            for item in messages(done.stdout):
                if "diagnostic" in item:
                    report(item["diagnostic"])
            raise ValueError(f"{stage} failed")
        return done

    def init(self):
        check_sources(self.root)
        self.run("init", "-json", "-input=false", "-lockfile=readonly",
                 *(f"-backend-config={item}" for item in self.backend))
        # Without a backend block OpenTofu only warns and keeps the state on the runner.
        chosen = Path(self.env["TF_DATA_DIR"]) / "terraform.tfstate"
        found = json.loads(chosen.read_text(encoding="utf-8")).get("backend") or {} if chosen.exists() else {}
        if found.get("type") != self.kind:
            raise ValueError(f'the root must declare backend "{self.kind}" {{}}')
        if self.kind == "s3" and not (found.get("config") or {}).get("use_lockfile"):
            raise ValueError("the state lock is off")

    def plan(self, output, allow_destroy):
        # Read only: the Plan role cannot write the lock. Apply takes it and refuses a stale plan.
        self.run("plan", "-json", "-input=false", "-lock=false", f"-out={output}")
        if output.read_bytes()[:2] == b"PK":
            output.unlink()
            raise ValueError("the root must enforce plan encryption")
        found = changes(json.loads(self.run("show", "-json", str(output)).stdout))
        blocked = destroys(found)
        if blocked and not allow_destroy:
            output.unlink()
            for address in blocked:
                print(f"would destroy or replace: {clean(address)}")
            raise ValueError("the plan destroys resources and allow-destroy is false")
        return found

    def apply(self, saved, expected):
        if digest(saved) != expected:
            raise ValueError("the saved plan does not match the approved digest")
        self.run("apply", "-json", "-input=false", f"-lock-timeout={self.wait}", str(saved), seconds=2400)
        done = self.run("plan", "-json", "-input=false", "-lock=false", "-detailed-exitcode", ok=(0, 2))
        if done.returncode:
            for item in messages(done.stdout):
                if item.get("type") == "planned_change":
                    print(f"still pending: {clean(item['change']['resource']['addr'])}")
            raise ValueError("applied, but the next plan is not empty")


def summary(found):
    if not found:
        return "No changes."
    rows = ["| Resource | Action |", "|---|---|"]
    return "\n".join(rows + [f"| `{clean(address)}` | {'/'.join(actions)} |" for address, actions in found])


def publish(name, text):
    if os.environ.get(name):
        with open(os.environ[name], "a", encoding="utf-8") as stream:
            stream.write(text + "\n")


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["plan", "apply"])
    parser.add_argument("checkout", type=Path)
    parser.add_argument("directory")
    parser.add_argument("saved", type=Path)
    args = parser.parse_args(arguments)
    environ = os.environ
    backend = [f"bucket={environ['STATE_BUCKET']}", f"key={environ['STATE_KEY']}",
               f"region={environ['AWS_REGION']}", "encrypt=true", "use_lockfile=true"]
    saved, artifact = args.saved.resolve(), environ.get("ARTIFACT", "")
    if args.stage == "plan" and artifact:
        receipt(saved).write_text(artifact, encoding="utf-8")
    elif args.stage == "apply":
        if digest(saved) != environ["PLAN_SHA256"]:
            raise ValueError("the saved plan does not match the approved digest")
        artifact = receipt(saved).read_text(encoding="utf-8") if receipt(saved).exists() else ""
    values = variables(environ["ACCOUNT_ID"], environ.get("PASSPHRASE", ""),
                       environ.get("INPUTS", ""), artifact)
    with tempfile.TemporaryDirectory() as data:
        tofu = Tofu(target(args.checkout, args.directory), backend, values, data)
        tofu.init()
        if args.stage == "plan":
            found = tofu.plan(saved, environ.get("ALLOW_DESTROY") == "true")
            print(summary(found))
            publish("GITHUB_STEP_SUMMARY", summary(found))
            publish("GITHUB_OUTPUT", f"changes={'true' if found else 'false'}\nsha256={digest(saved)}")
        else:
            tofu.apply(saved, environ["PLAN_SHA256"])
            print("applied; the next plan is empty")
            publish("GITHUB_STEP_SUMMARY", "Applied. The next plan is empty.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"deployment failed: {clean(error)}")
