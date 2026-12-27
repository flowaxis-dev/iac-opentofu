"""Plan, apply or destroy one OpenTofu root with a remote backend.

Raw OpenTofu output is never logged: only diagnostics summaries, resource addresses and actions are
printed. Every plan passes the rules in tools/control.py before it is applied.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from tools import control, site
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
    reserved = {"target_account", "encryption_passphrase", "artifact", "site_access_control"} & set(values)
    if reserved:
        raise ValueError("TOFU_INPUTS sets reserved names: " + ", ".join(sorted(reserved)))
    values.update(target_account=account, encryption_passphrase=passphrase)
    if artifact:
        values["artifact"] = json.loads(artifact)
    return {f"TF_VAR_{k}": v if isinstance(v, str) else json.dumps(v) for k, v in values.items()}


def receipt(state, bucket, app):
    """The published ZIP that is live now, so that only lambda-deploy and site-deploy publish a new one."""
    found = {}
    for item in state.get("resources", []):
        if item["mode"] == "managed" and item["type"] == "aws_lambda_function":
            for instance in item["instances"]:
                values = instance.get("attributes") or {}
                if values.get("s3_bucket") == bucket and values.get("s3_object_version"):
                    found[values.get("function_name")] = {
                        "bucket": bucket, "key": values["s3_key"], "version_id": values["s3_object_version"],
                        "sha256_base64": values["source_code_hash"]}
    if app in found:
        return found[app]
    same = {json.dumps(item, sort_keys=True) for item in found.values()}
    if len(same) > 1:
        raise ValueError("the state has several ZIPs and none is of the function " + app)
    return json.loads(same.pop()) if same else None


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
        control.check_providers(control.locked(self.root))
        self.run("init", "-json", "-input=false", "-lockfile=readonly",
                 *(f"-backend-config={item}" for item in self.backend))
        control.check_providers(control.installed(Path(self.env["TF_DATA_DIR"])))
        # Without a backend block OpenTofu only warns and keeps the state on the runner.
        chosen = Path(self.env["TF_DATA_DIR"]) / "terraform.tfstate"
        found = json.loads(chosen.read_text(encoding="utf-8")).get("backend") or {} if chosen.exists() else {}
        if found.get("type") != self.kind:
            raise ValueError(f'the root must declare backend "{self.kind}" {{}}')
        if self.kind == "s3" and not (found.get("config") or {}).get("use_lockfile"):
            raise ValueError("the state lock is off")

    def state(self):
        text = self.run("state", "pull").stdout
        return json.loads(text) if text.strip() else {}

    def plan(self, output, destroy=False):
        """Save the plan and return it as JSON. It is read only, so it does not take the lock: apply does."""
        mode = ["-destroy"] if destroy else []
        self.run("plan", "-json", "-input=false", "-lock=false", *mode, f"-out={output}")
        if output.read_bytes()[:2] == b"PK":
            output.unlink()
            raise ValueError("the root must enforce plan encryption")
        return json.loads(self.run("show", "-json", str(output)).stdout)

    def apply(self, saved, destroy=False):
        """Apply exactly the saved plan. OpenTofu refuses it if the state changed in between."""
        self.run("apply", "-json", "-input=false", f"-lock-timeout={self.wait}", str(saved), seconds=2400)
        mode = ["-destroy"] if destroy else []
        done = self.run("plan", "-json", "-input=false", "-lock=false", *mode, "-detailed-exitcode", ok=(0, 2))
        if done.returncode:
            for item in messages(done.stdout):
                if item.get("type") == "planned_change":
                    print(f"still pending: {clean(item['change']['resource']['addr'])}")
            raise ValueError("destroyed, but something is left" if destroy else "applied, but the next plan is not empty")


def summary(found, destroy=False):
    lines = []
    if destroy:
        lines += ["**`infra.destroy` is true in pipeline.yaml: the terraform action DESTROYS everything below.**", ""]
    if not found:
        return "\n".join(lines + ["Nothing to destroy." if destroy else "No changes."])
    gone = destroys(found)
    if gone and not destroy:
        lines += [f"**This plan deletes or replaces {len(gone)} resource(s).**", ""]
    lines += ["| Resource | Action |", "|---|---|"]
    return "\n".join(lines + [f"| `{clean(address)}` | {'/'.join(actions)} |" for address, actions in found])


def publish(name, text):
    if os.environ.get(name):
        with open(os.environ[name], "a", encoding="utf-8") as stream:
            stream.write(text + "\n")


# Any receipt will do for a destroy: the variable only has to pass its validation.
NO_ARTIFACT = {"key": "none", "version_id": "none", "sha256_base64": "A" * 43 + "="}


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["plan", "deploy", "register"])
    parser.add_argument("checkout", type=Path)
    parser.add_argument("directory")
    args = parser.parse_args(arguments)
    environ = os.environ
    prefix, account, region = environ["PREFIX"], environ["ACCOUNT_ID"], environ["AWS_REGION"]
    repository, destroy = environ["GITHUB_REPOSITORY_ID"], environ.get("DESTROY") == "true"
    bucket, artifact = f"{prefix}-tofu-state-{account}-{region}", environ.get("ARTIFACT", "")
    artifacts = f"{prefix}-artifacts-{account}-{region}"
    static, rollback = environ.get("SERVICE") == "static-site", environ.get("ROLLBACK") == "true"
    if destroy and (artifact or rollback):
        raise ValueError("infra.destroy is true, so a new ZIP cannot be deployed")
    if rollback and (artifact or not static):
        raise ValueError("only a static site returns to its previous version, and without a new ZIP")
    if rollback and args.stage == "deploy":
        artifact = json.dumps(site.previous(control.read_own(bucket, repository), artifacts))
    backend = [f"bucket={bucket}", f"key={control.state_key(repository)}", f"region={region}", "encrypt=true", "use_lockfile=true"]
    values = variables(account, environ.get("PASSPHRASE", ""), environ.get("INPUTS", ""), artifact)
    values[f"TF_AWS_DEFAULT_TAGS_{control.TAG}"] = control.subject(repository)
    values[f"TF_AWS_DEFAULT_TAGS_{control.PREFIX_TAG}"] = prefix
    if static:
        values["TF_VAR_site_access_control"] = site.access_control(prefix)
    with tempfile.TemporaryDirectory() as folder:
        tofu = Tofu(target(args.checkout, args.directory), backend, values, Path(folder) / "data")
        tofu.init()
        state = tofu.state()
        if args.stage == "register":
            data = control.registry(state, repository, environ["PROJECT"], environ["GITHUB_SHA"], environ["GITHUB_RUN_ID"])
            versions = site.history(state, control.read_own(bucket, repository)) if static else None
            if versions:
                data["site"] = versions
            control.write_registry(bucket, data)
            print(f"registered {len(data['resources'])} resources")
            for text in control.enforce_tags(state, tofu.root):
                print(f"::warning::{clean(text)}")
            return
        if not artifact:
            current = (site.output(state).get("artifact") if static else receipt(state, artifacts, environ["APP"])) or ({"bucket": artifacts, **NO_ARTIFACT} if destroy else None)
            if current:
                tofu.env["TF_VAR_artifact"] = json.dumps(current)
            else:
                print("the state has no published ZIP yet: a root with the variable artifact needs lambda-deploy or site-deploy first")
        others, warnings = control.read_others(bucket, repository)
        for text in warnings:
            print(f"::warning::{clean(text)}")
        saved = Path(folder) / "tofu.plan"
        shown = tofu.plan(saved, destroy)
        found = changes(shown)
        print(summary(found, destroy))
        publish("GITHUB_STEP_SUMMARY", summary(found, destroy))
        problems = control.check_plan(shown, prefix, repository, others)
        if problems:
            for text in problems:
                print(f"refused: {clean(text)}")
                publish("GITHUB_STEP_SUMMARY", f"- **Refused:** {clean(text)}")
            raise ValueError("the plan reaches outside of this repository; nothing was changed")
        live, pending = None, False
        if static and not destroy:
            published = json.loads(tofu.env.get("TF_VAR_artifact", "{}"))
            live, pending = site.planned(shown, published)
        if args.stage == "plan" or not (found or live):
            return
        if live:
            files = site.unpack(published, folder, live["files"])
        elif static:
            print(f"deleted {site.empty(state)} files of the site")

        def upload():
            print(f"uploaded {site.upload(files, live['bucket'], live['release'], repository)} new files to {live['bucket']}")

        # The files come first, so that the switch only happens when the version is complete.
        if live and not pending:
            upload()
        if found:
            tofu.apply(saved, destroy)
        if live and pending:
            upload()
        if live:
            publish("GITHUB_STEP_SUMMARY", f"\nLive version: `{live['release']}`" + (" (rollback)" if rollback else ""))
        if not found:
            return
        done = "Destroyed. Nothing is left in the state." if destroy else "Applied. The next plan is empty."
        print(done)
        publish("GITHUB_STEP_SUMMARY", "\n" + done)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"deployment failed: {clean(error)}")
