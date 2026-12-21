from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from plan_mock import Context, MockApproval
from tools.validate import validate


class PlanTests(unittest.TestCase):
    def test_exact_plan(self):
        ctx = Context("42", "commit", "run/1", "prod", "222222222222", "us-east-1",
                      "api", "42/prod/api", "1", "cfg", "locks", "zip", "runner")
        for action in ("delete", "replace", "unknown"):
            with self.assertRaises(ValueError):
                MockApproval(ctx, b"plan", [action], 10)
        approval = MockApproval(ctx, b"plan", ["update"], 10)
        for field in vars(ctx):
            with self.subTest(field=field), self.assertRaises(ValueError):
                approval.consume(replace(ctx, **{field: "changed"}), b"plan", 1)
        with self.assertRaises(ValueError):
            approval.consume(ctx, b"changed", 1)
        with self.assertRaises(ValueError):
            approval.consume(ctx, b"plan", 10)
        approval.consume(ctx, b"plan", 1)
        with self.assertRaises(ValueError):
            approval.consume(ctx, b"plan", 2)

    def test_empty_directory(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
            validate(Path(folder))

    def test_feature_validation(self):
        from unittest.mock import patch
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "main.tf").touch()
            with patch("tools.validate.subprocess.run") as run:
                validate(root)
                self.assertEqual([c.args[0][1] for c in run.call_args_list], ["fmt", "init", "validate"])
                self.assertIn("-backend=false", run.call_args_list[1].args[0])
                self.assertIn("-lockfile=readonly", run.call_args_list[1].args[0])
            with patch("tools.validate.subprocess.run", side_effect=subprocess.TimeoutExpired("tofu", 90)) as run:
                with self.assertRaises(subprocess.TimeoutExpired):
                    validate(root)
                run.assert_called_once()
            (root / "terraform.tfstate").touch()
            with self.assertRaises(ValueError):
                validate(root)
