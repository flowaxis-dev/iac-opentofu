"""Real OpenTofu runs on a local backend. No provider, network or credentials."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

from tools.deploy import Tofu, changes, destroys, receipt, summary, variables

SECRET = "synthetic-passphrase-for-offline-tests"
ENCRYPTION = """
  encryption {
    key_provider "pbkdf2" "main" {
      passphrase = var.encryption_passphrase
    }
    method "aes_gcm" "main" {
      keys = key_provider.pbkdf2.main
    }
    state {
      method = method.aes_gcm.main
    }
    plan {
      method   = method.aes_gcm.main
      enforced = true
    }
  }
"""
ROOT = """
terraform {
  backend "local" {}
%s
}
variable "encryption_passphrase" {
  type      = string
  sensitive = true
  ephemeral = true
}
variable "target_account" { type = string }
variable "private" {
  type      = object({ word = string })
  sensitive = true
}
%s
"""
ONE = 'resource "terraform_data" "one" {\n  input            = var.private.word\n  triggers_replace = "%s"\n}'


class DeployTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.base, self.root, self.saved = base, base / "root", base / "tofu.plan"
        self.root.mkdir()
        self.out = io.StringIO()
        self.write(ONE % "a")

    def write(self, body, encryption=ENCRYPTION):
        (self.root / "main.tf").write_text(ROOT % (encryption, body))

    def tofu(self, word="private-word"):
        values = variables("111111111111", SECRET, json.dumps({"private": {"word": word}}), "")
        tofu = Tofu(self.root, [f"path={self.base / 'state'}"], values, self.base / "data", kind="local")
        with redirect_stdout(self.out):
            tofu.init()
        return tofu

    def call(self, function, *arguments):
        with redirect_stdout(self.out):
            return function(*arguments)

    def deploy(self, destroy=False):
        tofu = self.tofu()
        found = changes(self.call(tofu.plan, self.saved, destroy))
        self.call(tofu.apply, self.saved, destroy)
        return found

    def test_saved_plan_is_applied_and_converges(self):
        self.assertEqual(self.deploy(), [("terraform_data.one", ["create"])])
        self.assertEqual(changes(self.call(self.tofu().plan, self.saved)), [])
        self.assertNotIn(b"private-word", (self.base / "state").read_bytes())
        self.assertNotIn("private-word", self.out.getvalue())

    def test_destroy_leaves_nothing(self):
        self.deploy()
        self.assertEqual(self.deploy(destroy=True), [("terraform_data.one", ["delete"])])
        self.assertFalse(self.tofu().state().get("resources"))
        self.assertEqual(changes(self.call(self.tofu().plan, self.saved, True)), [])

    def test_replacement_is_announced(self):
        self.deploy()
        self.write(ONE % "b")
        found = changes(self.call(self.tofu().plan, self.saved))
        self.assertEqual(destroys(found), ["terraform_data.one"])
        self.assertIn("deletes or replaces 1 resource", summary(found))

    def test_stale_plan_is_refused(self):
        self.call(self.tofu().plan, self.saved)
        stale = self.base / "stale.plan"
        self.saved.rename(stale)
        self.deploy()
        before = (self.base / "state").read_bytes()
        with self.assertRaisesRegex(ValueError, "apply failed"):
            self.call(self.tofu().apply, stale)
        self.assertEqual((self.base / "state").read_bytes(), before)

    def test_plan_without_encryption_is_refused(self):
        self.write(ONE % "a", encryption="")
        with self.assertRaisesRegex(ValueError, "encryption"):
            self.call(self.tofu().plan, self.saved)
        self.assertFalse(self.saved.exists())

    def test_perpetual_difference_is_reported(self):
        self.write('resource "terraform_data" "one" {\n  input = timestamp()\n}')
        tofu = self.tofu()
        self.call(tofu.plan, self.saved)
        with self.assertRaisesRegex(ValueError, "next plan is not empty"):
            self.call(tofu.apply, self.saved)
        self.assertIn("still pending: terraform_data.one", self.out.getvalue())

    def test_failure_reports_the_summary_only(self):
        self.write('resource "terraform_data" "one" {\n  input = file("missing")\n}')
        with self.assertRaisesRegex(ValueError, "plan failed"):
            self.call(self.tofu().plan, self.saved)
        self.assertIn("main.tf", self.out.getvalue())

    def test_missing_backend_block_is_refused(self):
        self.write(ONE % "a")
        text = (self.root / "main.tf").read_text().replace('backend "local" {}', "")
        (self.root / "main.tf").write_text(text)
        with self.assertRaisesRegex(ValueError, "must declare backend"):
            self.tofu()

    def test_receipt_comes_from_the_state(self):
        def function(name, key, bucket="artifacts"):
            return {"mode": "managed", "type": "aws_lambda_function", "instances": [{"attributes": {
                "function_name": name, "s3_bucket": bucket, "s3_key": key, "s3_object_version": "v", "source_code_hash": "h"}}]}
        self.assertIsNone(receipt({}, "artifacts", "api"))
        self.assertIsNone(receipt({"resources": [function("api", "a", "other")]}, "artifacts", "api"))
        self.assertEqual(receipt({"resources": [function("api", "a")]}, "artifacts", "api"),
                         {"bucket": "artifacts", "key": "a", "version_id": "v", "sha256_base64": "h"})
        two = {"resources": [function("api", "a"), function("job", "b")]}
        self.assertEqual(receipt(two, "artifacts", "job")["key"], "b")
        with self.assertRaisesRegex(ValueError, "several ZIPs"):
            receipt(two, "artifacts", "third")

    def test_provider_outside_the_list_is_refused_before_init(self):
        (self.root / ".terraform.lock.hcl").write_text('provider "registry.opentofu.org/hashicorp/external" {\n}\n')
        with self.assertRaisesRegex(ValueError, "hashicorp/external"):
            self.tofu()

    def test_variables(self):
        values = variables("111111111111", SECRET, '{"count": 1}', '{"key": "a"}')
        self.assertEqual(values["TF_VAR_count"], "1")
        self.assertEqual(json.loads(values["TF_VAR_artifact"]), {"key": "a"})
        for passphrase, inputs in (("short", ""), (SECRET, "[]"), (SECRET, '{"target_account": "2"}')):
            with self.assertRaises(ValueError):
                variables("111111111111", passphrase, inputs, "")

    def test_reads_and_outputs(self):
        found = changes({"resource_changes": [
            {"address": "data.x.y", "change": {"actions": ["read"]}},
            {"address": "a.b", "change": {"actions": ["delete", "create"]}}],
            "output_changes": {"o": {"actions": ["delete"]}, "same": {"actions": ["no-op"]}}})
        self.assertEqual([a for a, _ in found], ["a.b", "output.o"])
        self.assertEqual(destroys(found), ["a.b"])
        self.assertIn("| `a.b` | delete/create |", summary(found))
        self.assertIn("infra.destroy", summary(found, True).splitlines()[0])
        self.assertIn("Nothing to destroy", summary([], True))

    def test_apply_requires_the_newest_commit(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/deploy.yml"
        step = workflow.read_text(encoding="utf-8").split("- name: Require the newest commit of the branch\n")[1]
        script = textwrap.dedent(step.split("run: |\n")[1].split("      - uses:")[0])
        with tempfile.TemporaryDirectory() as folder:
            gh = Path(folder) / "gh"
            gh.write_text('#!/bin/sh\n[ "$2" = repos/o/r/git/ref/heads/main ] && echo "$NEWEST"\n', encoding="utf-8")
            gh.chmod(0o755)
            for ref, newest, code in (("refs/heads/main", "a" * 40, 0), ("refs/heads/main", "b" * 40, 1),
                                      ("refs/heads/main", "", 1), ("refs/tags/v1", "a" * 40, 1)):
                env = {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}", "NEWEST": newest, "GITHUB_REF": ref,
                       "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": "a" * 40}
                done = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True)
                self.assertEqual(done.returncode, code, (ref, newest))


if __name__ == "__main__":
    unittest.main()
