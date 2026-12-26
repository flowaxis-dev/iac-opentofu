"""Real OpenTofu with its S3 backend against a local moto server. Synthetic account and credentials.

moto does not evaluate IAM here and proves nothing about OIDC, KMS or real S3 consistency.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from tests.test_deploy import ENCRYPTION, ONE, ROOT, SECRET
from tools import control, deploy
from tools.deploy import Tofu, variables

REPOSITORY = Path(__file__).resolve().parents[1]
PORT = 5055
ENDPOINT = f"http://localhost:{PORT}"
ACCOUNT = "123456789012"
BUCKET = f"fx-tofu-state-{ACCOUNT}-us-east-1"
FAKE = dict(AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_REGION="us-east-1",
            AWS_ENDPOINT_URL_S3=ENDPOINT, AWS_ENDPOINT_URL_STS=ENDPOINT, AWS_ENDPOINT_URL=ENDPOINT)


def http(method, path, body=None):
    request = urllib.request.Request(f"{ENDPOINT}/{path}", data=body, method=method, headers={
        "Content-Type": "application/octet-stream",
        "Authorization": "AWS4-HMAC-SHA256 Credential=test/20260101/us-east-1/s3/aws4_request, SignedHeaders=host, Signature=0"})
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


class StateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "GITHUB_"))}
        cls.enterClassContext(patch.dict(os.environ, {**clean, **FAKE}, clear=True))
        cls.enterClassContext(patch.object(deploy, "KEEP", deploy.KEEP + ("AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL_STS", "AWS_ENDPOINT_URL", "TF_CLI_CONFIG_FILE")))
        server = subprocess.Popen(["moto_server", "-H", "127.0.0.1", "-p", str(PORT)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(server.wait)
        cls.addClassCleanup(server.terminate)
        for _ in range(100):
            try:
                http("GET", "moto-api/")
                break
            except OSError:
                time.sleep(0.2)
        http("PUT", BUCKET)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.saved = self.base / "tofu.plan"
        self.repository = str(1000 + sum(self.id().encode()))
        self.key = control.state_key(self.repository)
        (self.base / "src/infra").mkdir(parents=True)
        self.write("a")

    def write(self, trigger):
        text = (ROOT % (ENCRYPTION, ONE % trigger)).replace('backend "local" {}', 'backend "s3" {}')
        (self.base / "src/infra/main.tf").write_text(text)

    def stage(self, name, **changes):
        env = {**dict(PREFIX="fx", ACCOUNT_ID=ACCOUNT, GITHUB_REPOSITORY_ID=self.repository, PASSPHRASE=SECRET, PROJECT="api", APP="api",
                   GITHUB_SHA="a" * 40, GITHUB_RUN_ID="1", INPUTS=json.dumps({"private": {"word": "private-word"}})), **changes}
        out = io.StringIO()
        with patch.dict(os.environ, env), redirect_stdout(out):
            deploy.main([name, str(self.base / "src"), "infra"])
        return out.getvalue()

    def registry(self, repository=None):
        return json.loads(http("GET", f"{BUCKET}/{control.registry_key(repository or self.repository)}") or "null")

    def state(self, suffix=""):
        return http("GET", f"{BUCKET}/{self.key}{suffix}")

    def session(self, number):
        backend = [f"bucket={BUCKET}", f"key={self.key}", "region=us-east-1", "encrypt=true", "use_lockfile=true"]
        values = variables(ACCOUNT, SECRET, json.dumps({"private": {"word": "private-word"}}), "")
        tofu = Tofu(self.base / "src/infra", backend, values, self.base / f"data{number}", wait="1s")
        tofu.init()
        return tofu

    def test_plan_deploy_register_and_destroy(self):
        self.assertIn("terraform_data.one", self.stage("plan"))
        self.assertIsNone(self.state())
        self.assertIn("Applied", self.stage("deploy"))
        after = self.state()
        self.assertIn(b"encrypted_data", after)
        self.assertNotIn(b"private-word", after)
        self.assertIsNone(self.state(".tflock"))
        self.stage("register")
        self.assertEqual([r["address"] for r in self.registry()["resources"]], ["terraform_data.one"])
        self.assertNotIn("private-word", json.dumps(self.registry()))
        self.assertIn("DESTROYS", self.stage("plan", DESTROY="true"))
        self.assertEqual(self.state(), after)
        with self.assertRaisesRegex(ValueError, "new ZIP"):
            self.stage("deploy", DESTROY="true", ARTIFACT="{}")
        self.assertIn("Destroyed", self.stage("deploy", DESTROY="true"))
        self.stage("register")
        self.assertEqual(self.registry()["resources"], [])
        self.assertIn("Nothing to destroy", self.stage("deploy", DESTROY="true"))

    def test_real_provider_tags_everything_and_respects_other_repositories(self):
        """The AWS provider against moto, which is too shallow for a whole Lambda function."""
        root = self.base / "src/infra"
        shutil.copy(REPOSITORY / "examples/aws-lambda/infra/.terraform.lock.hcl", root)
        body = """
provider "aws" {
  allowed_account_ids = [var.target_account]
}
resource "aws_cloudwatch_log_group" "one" {
  name = "/aws/lambda/api"
  tags = { team = "a" }
}
resource "aws_sns_topic" "one" {
  name = "fx-api"
}
"""
        text = (ROOT % (ENCRYPTION, body)).replace('backend "local" {}', """backend "s3" {}
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 5.100.0"
    }
  }""")
        (root / "main.tf").write_text(text)
        self.stage("deploy")
        self.stage("register")
        self.assertIn({"address": "aws_sns_topic.one", "type": "aws_sns_topic", "name": "fx-api", "id": f"arn:aws:sns:us-east-1:{ACCOUNT}:fx-api",
                       "arn": f"arn:aws:sns:us-east-1:{ACCOUNT}:fx-api"}, self.registry()["resources"])
        state = self.session(1).state()
        tags = {r["type"]: r["instances"][0]["attributes"]["tags_all"] for r in state["resources"]}
        self.assertEqual(tags, {"aws_sns_topic": {control.TAG: f"repository_id:{self.repository}"},
                                "aws_cloudwatch_log_group": {"team": "a", control.TAG: f"repository_id:{self.repository}"}})
        # Another repository with the same root wants the same names.
        owner, self.repository = self.repository, "77"
        with self.assertRaisesRegex(ValueError, "nothing was changed"):
            self.stage("deploy")
        self.assertIsNone(http("GET", f"{BUCKET}/{control.state_key('77')}"))
        self.repository = owner
        # A root cannot replace the tag with the one of another repository.
        (root / "main.tf").write_text(text.replace('team = "a"', '"flowaxis:repo" = "repository_id:77"'))
        with self.assertRaisesRegex(ValueError, "nothing was changed"):
            self.stage("deploy")
        self.assertIn("Destroyed", self.stage("deploy", DESTROY="true"))

    def test_held_lock_blocks_apply(self):
        self.session(9).plan(self.saved)
        lock = json.dumps({"ID": "other", "Operation": "OperationTypeApply", "Who": "other", "Version": "1.11.8",
                           "Created": "2026-01-01T00:00:00Z", "Info": "", "Path": ""}).encode()
        http("PUT", f"{BUCKET}/{self.key}.tflock", lock)
        with redirect_stdout(io.StringIO()) as out, self.assertRaisesRegex(ValueError, "apply failed"):
            self.session(0).apply(self.saved)
        self.assertIn("lock", out.getvalue().lower())
        self.assertIsNone(self.state())
        self.assertEqual(self.state(".tflock"), lock)

    def test_parallel_applies_have_one_winner(self):
        self.session(9).plan(self.saved)
        sessions = [self.session(n) for n in range(3)]

        def attempt(tofu):
            try:
                tofu.apply(self.saved)
                return True
            except ValueError:
                return False

        with redirect_stdout(io.StringIO()), ThreadPoolExecutor(3) as pool:
            self.assertEqual(sum(pool.map(attempt, sessions)), 1)
        self.assertIsNone(self.state(".tflock"))


if __name__ == "__main__":
    unittest.main()
