"""Real OpenTofu with its S3 backend against a local moto server. Synthetic account and credentials.

moto does not evaluate IAM here and proves nothing about OIDC, KMS or real S3 consistency.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from tests.test_deploy import ENCRYPTION, ONE, ROOT, SECRET
from tools import deploy
from tools.deploy import Tofu, digest, variables

PORT = 5055
ENDPOINT = f"http://localhost:{PORT}"
BUCKET = "fx-tofu-state-123456789012-us-east-1"
FAKE = dict(AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_REGION="us-east-1",
            AWS_ENDPOINT_URL_S3=ENDPOINT, AWS_ENDPOINT_URL_STS=ENDPOINT)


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
        cls.enterClassContext(patch.object(deploy, "KEEP", deploy.KEEP + ("AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL_STS")))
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
        self.key = f"{self.id().rpartition('.')[2].replace('_', '-')}/tofu.tfstate"
        (self.base / "src/infra").mkdir(parents=True)
        self.write("a")

    def write(self, trigger):
        text = (ROOT % (ENCRYPTION, ONE % trigger)).replace('backend "local" {}', 'backend "s3" {}')
        (self.base / "src/infra/main.tf").write_text(text)

    def stage(self, name, **changes):
        env = dict(STATE_BUCKET=BUCKET, STATE_KEY=self.key, ACCOUNT_ID="123456789012", PASSPHRASE=SECRET,
                   INPUTS=json.dumps({"private": {"word": "private-word"}}), **changes)
        with patch.dict(os.environ, env), redirect_stdout(io.StringIO()):
            deploy.main([name, str(self.base / "src"), "infra", str(self.saved)])

    def state(self, suffix=""):
        return http("GET", f"{BUCKET}/{self.key}{suffix}")

    def session(self, number):
        backend = [f"bucket={BUCKET}", f"key={self.key}", "region=us-east-1", "encrypt=true", "use_lockfile=true"]
        values = variables("123456789012", SECRET, json.dumps({"private": {"word": "private-word"}}), "")
        tofu = Tofu(self.base / "src/infra", backend, values, self.base / f"data{number}", wait="1s")
        tofu.init()
        return tofu

    def test_plan_is_applied_once_with_encrypted_state(self):
        self.stage("plan", ARTIFACT='{"key": "a"}')
        self.assertIsNone(self.state())
        approved = digest(self.saved)
        self.stage("apply", PLAN_SHA256=approved)
        after = self.state()
        self.assertIn(b"encrypted_data", after)
        self.assertNotIn(b"private-word", after)
        self.assertIsNone(self.state(".tflock"))
        with self.assertRaisesRegex(ValueError, "apply failed"):
            self.stage("apply", PLAN_SHA256=approved)
        self.assertEqual(self.state(), after)

    def test_changed_receipt_is_refused(self):
        self.stage("plan", ARTIFACT='{"key": "a"}')
        approved = digest(self.saved)
        (self.base / "artifact.json").write_text('{"key": "b"}')
        with self.assertRaisesRegex(ValueError, "approved digest"):
            self.stage("apply", PLAN_SHA256=approved)
        self.assertIsNone(self.state())

    def test_held_lock_blocks_apply(self):
        self.stage("plan")
        lock = json.dumps({"ID": "other", "Operation": "OperationTypeApply", "Who": "other", "Version": "1.11.8",
                           "Created": "2026-01-01T00:00:00Z", "Info": "", "Path": ""}).encode()
        http("PUT", f"{BUCKET}/{self.key}.tflock", lock)
        with redirect_stdout(io.StringIO()) as out, self.assertRaisesRegex(ValueError, "apply failed"):
            self.session(0).apply(self.saved, digest(self.saved))
        self.assertIn("lock", out.getvalue().lower())
        self.assertIsNone(self.state())
        self.assertEqual(self.state(".tflock"), lock)

    def test_parallel_applies_have_one_winner(self):
        self.stage("plan")
        approved, sessions = digest(self.saved), [self.session(n) for n in range(3)]

        def attempt(tofu):
            try:
                tofu.apply(self.saved, approved)
                return True
            except ValueError:
                return False

        with redirect_stdout(io.StringIO()), ThreadPoolExecutor(3) as pool:
            self.assertEqual(sum(pool.map(attempt, sessions)), 1)
        self.assertIsNone(self.state(".tflock"))


if __name__ == "__main__":
    unittest.main()
