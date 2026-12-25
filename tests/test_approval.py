import unittest

from tools.approval import decide, reviewed

SHA, PLAN = "a" * 40, "b" * 64
REVIEWED = {"protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User"}]}]}
RUN = {"status": "completed", "conclusion": "success", "head_sha": SHA, "head_branch": "main", "event": "push"}


def environ(**changes):
    return {"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "20", "GITHUB_SHA": SHA, "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "push", "ENVIRONMENT": "prod", "PLAN_SHA256": PLAN, **changes}


def approved(**changes):
    return environ(GITHUB_EVENT_NAME="workflow_dispatch", PLAN_SHA256="", APPROVED_PLAN=PLAN, APPROVED_RUN="10", **changes)


class ApprovalTests(unittest.TestCase):
    def test_reviewers_let_the_same_run_continue(self):
        paths = []
        self.assertEqual(decide(environ(), lambda path: paths.append(path) or REVIEWED),
                         {"ready": True, "run": "20", "sha256": PLAN})
        self.assertEqual(paths, ["repos/o/r/environments/prod"])

    def test_no_reviewer_waits(self):
        for found in (None, {}, {"protection_rules": []}, {"protection_rules": [{"type": "wait_timer"}]},
                      {"protection_rules": [{"type": "required_reviewers", "reviewers": []}]}):
            with self.subTest(found=found):
                self.assertFalse(reviewed(found))
                self.assertFalse(decide(environ(), lambda path: found)["ready"])

    def test_manual_run_brings_the_plan(self):
        paths = []
        self.assertEqual(decide(approved(), lambda path: paths.append(path) or RUN),
                         {"ready": True, "run": "10", "sha256": PLAN})
        self.assertEqual(paths, ["repos/o/r/actions/runs/10"])

    def test_approval_is_refused(self):
        for values in (approved() | {"GITHUB_EVENT_NAME": "push"}, approved() | {"APPROVED_PLAN": ""},
                       approved() | {"APPROVED_RUN": ""}, approved() | {"APPROVED_PLAN": "B" * 64},
                       approved() | {"APPROVED_RUN": "10/../11"}, approved() | {"APPROVED_RUN": "20"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                decide(values, lambda path: RUN)
        for change in ({"conclusion": "failure"}, {"status": "in_progress"}, {"head_sha": "c" * 40},
                       {"head_branch": "other"}, {"event": "pull_request"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                decide(approved(), lambda path: RUN | change)
        with self.assertRaises(ValueError):
            decide(approved(), lambda path: None)


if __name__ == "__main__":
    unittest.main()
