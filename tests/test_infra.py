import json
from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.infra import run, target


class InfraTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "main.tf").touch()

    def execute(self, replies):
        calls, out = [], io.StringIO()

        def fake(command, **kwargs):
            calls.append(command[1])
            code, stdout = replies.get(command[1], (0, ""))
            return subprocess.CompletedProcess(command, code, stdout, "secret provider output")

        with patch("tools.infra.subprocess.run", side_effect=fake), redirect_stdout(out):
            try:
                run(self.root)
                failed = None
            except ValueError as error:
                failed = str(error)
        self.assertNotIn("secret", out.getvalue())
        return calls, out.getvalue(), failed

    def test_without_tests_the_plan_is_reported_as_skipped(self):
        calls, out, failed = self.execute({})
        self.assertEqual((calls, failed), (["fmt", "init", "validate"], None))
        self.assertIn("NOT exercised", out)

    def test_mock_plan_reports_runs(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "a.tftest.hcl").touch()
        line = json.dumps({"type": "test_run",
                           "test_run": {"path": "tests/a.tftest.hcl", "run": "plan", "status": "pass"}})
        calls, out, failed = self.execute({"test": (0, line)})
        self.assertEqual((calls, failed), (["fmt", "init", "validate", "test"], None))
        self.assertIn("1 runs", out)
        self.assertEqual(self.execute({"test": (0, "")})[2], "test failed")

    def test_failure_shows_location_and_summary_only(self):
        result = json.dumps({"diagnostics": [{"severity": "error", "summary": "Missing argument\n::set-env",
                                              "detail": "secret",
                                              "range": {"filename": "main.tf", "start": {"line": 3}}}]}, indent=2)
        calls, out, failed = self.execute({"validate": (1, result)})
        self.assertEqual((calls[-1], failed), ("validate", "validate failed"))
        self.assertIn("error: main.tf:3: Missing argument ::set-env\n", out)

    def test_init_failure_lists_causes(self):
        calls, out, failed = self.execute({"init": (1, "secret")})
        self.assertEqual((calls, failed), (["fmt", "init"], "init failed"))
        for cause in ("lock.hcl", "required_version", "registry or module"):
            self.assertIn(cause, out)

    def test_directory_stays_in_checkout(self):
        self.assertEqual(target(self.root, "."), self.root)
        for bad in ("..", "a/../..", str(self.root.parent)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                target(self.root, bad)

    def test_every_workflow_takes_the_runner_from_a_closed_list(self):
        """A free label could send a job with credentials to a self-hosted machine."""
        expression = """${{ contains(fromJSON('["ubuntu-24.04", "ubuntu-24.04-arm"]'), inputs.runner) && inputs.runner || '' }}"""
        for name in ("deploy", "infra", "plan"):
            text = (Path(__file__).resolve().parents[1] / f".github/workflows/{name}.yml").read_text(encoding="utf-8")
            self.assertRegex(text, r"\n      runner:\n        description: .+\n        type: string\n        default: ubuntu-24\.04\n")
            self.assertEqual([line.split(": ", 1)[1] for line in text.splitlines() if "runs-on:" in line], [expression], name)
