from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
from threading import Barrier
import unittest

from plan_mock import Context, MockState, saved_plan


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.state = MockState(self.path)
        self.addCleanup(self.state.close)
        self.ctx = Context("42", "commit", "1/1", "prod", "222222222222", "us-east-1",
                           "api", "42/prod/api", "0", "cfg", "locks", "zip", "runner")
        self.data = self.state.plan(self.ctx, ["create"])

    def test_drift_and_expiry(self):
        with self.assertRaises(ValueError):
            self.state.apply("ticket", self.ctx, self.data, 1)
        self.state.approve("ticket", self.ctx, self.data, 10)
        for field in vars(self.ctx):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.state.apply("ticket", replace(self.ctx, **{field: "1"}), self.data, 1)
        for data, now in [(self.data, 10), (self.data + b" ", 1)]:
            with self.assertRaises(ValueError):
                self.state.apply("ticket", self.ctx, data, now)
        for action in ("delete", "replace", "unknown"):
            with self.assertRaises(ValueError):
                self.state.approve("other", self.ctx, saved_plan(self.ctx, [action]), 20)
        with self.assertRaises(ValueError):
            self.state.approve("other", self.ctx, self.data, 20)

    def test_concurrent_apply_and_reopen(self):
        self.state.approve("ticket", self.ctx, self.data, 10)
        barrier = Barrier(2)

        def attempt(_):
            state = MockState(self.path)
            try:
                barrier.wait(timeout=5)
                return state.apply("ticket", self.ctx, self.data, 1)
            except ValueError:
                return "rejected"
            finally:
                state.close()

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(attempt, range(2)), ["1", "rejected"])
        reopened = MockState(self.path)
        self.addCleanup(reopened.close)
        reopened.verify(replace(self.ctx, state_version="1"), self.data)
        with self.assertRaises(ValueError):
            reopened.apply("ticket", self.ctx, self.data, 1)
        with self.assertRaises(ValueError):
            reopened.approve("ticket", replace(self.ctx, state_version="1"),
                             saved_plan(replace(self.ctx, state_version="1"), ["update"]), 10)

    def test_isolation(self):
        for change in (dict(account="111111111111"), dict(state_key="other"), dict(stack="other")):
            with self.assertRaises(ValueError):
                self.state.plan(replace(self.ctx, **change), ["create"])
        sandbox = replace(self.ctx, environment="sandbox", state_key="42/sandbox/api")
        self.state.plan(sandbox, ["create"])
        other = replace(self.ctx, run_attempt="2/1")
        data = self.state.plan(other, ["no-op"])
        self.state.approve("old", self.ctx, self.data, 10)
        self.state.approve("new", other, data, 10)
        self.state.apply("new", other, data, 1)
        with self.assertRaises(ValueError):
            self.state.apply("old", self.ctx, self.data, 2)
        self.state.plan(sandbox, ["update"])
