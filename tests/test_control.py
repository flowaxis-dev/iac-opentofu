import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from tools import control

OWN, OTHER = "123", "1234"
TAGS = {control.TAG: "repository_id:123"}


def change(address, actions=("create",), before=None, after=None, unknown=None, **more):
    return {"address": address, "type": address.split(".")[-2],
            "change": {"actions": list(actions), "before": before, "after": after, "after_unknown": unknown or {}, **more}}


class PlanRules(unittest.TestCase):
    def check(self, *items, others=None, configuration=None):
        shown = {"resource_changes": list(items), "configuration": {"root_module": configuration or {}}}
        return control.check_plan(shown, "fx", OWN, others or {})

    def refused(self, text, *items, **options):
        self.assertIn(text, "\n".join(self.check(*items, **options)))

    def test_own_tagged_resources_pass(self):
        self.assertEqual(self.check(
            change("aws_sqs_queue.q", after={"name": "fx-api", "tags_all": TAGS}),
            change("aws_lambda_alias.live", after={"name": "live", "function_name": "api"}),
            change("aws_iam_role.runtime", after={"name": "fx-api-runtime", "tags_all": TAGS,
                                                  "permissions_boundary": "arn:aws:iam::111111111111:policy/fx-runtime-ceiling"})), [])

    def test_the_repository_tag_is_required(self):
        for tags in ({}, None, {control.TAG: "repository_id:1234"}):
            self.refused("must be repository_id:123", change("aws_sqs_queue.q", after={"name": "q", "tags_all": tags}))
        self.refused("must be", change("aws_sqs_queue.q", ("update",), after={"tags_all": {}}))
        self.refused("only known after apply", change("aws_sqs_queue.q", after={"name": "q"}, unknown={"tags_all": True}))
        self.assertEqual(self.check(change("aws_sqs_queue.q", ("delete",), before={"name": "q", "tags_all": {}})), [])

    def test_an_alexa_permission_names_the_skill(self):
        def permission(actions=("create",), unknown=None, **more):
            return change("aws_lambda_permission.alexa", actions, after={"function_name": "api", "principal": control.ALEXA, **more}, unknown=unknown)
        skill = "amzn1.ask.skill.00000000-0000-0000-0000-000000000000"
        self.assertEqual(self.check(permission(event_source_token=skill), permission(("delete", "create"), event_source_token=skill)), [])
        for item in (permission(), permission(event_source_token=None), permission(event_source_token=""), permission(("create", "delete"))):
            self.refused("must have the skill ID", item)
        self.refused("only known after apply", permission(unknown={"event_source_token": True}))
        # Other services have no token, and what already exists or goes away is not in question.
        self.assertEqual(self.check(change("aws_lambda_permission.p", after={"function_name": "api", "principal": "events.amazonaws.com"}),
                                    permission(("no-op",)),
                                    change("aws_lambda_permission.p", ("delete",), before={"function_name": "api", "principal": control.ALEXA})), [])

    def test_provisioners_at_any_depth(self):
        module = {"resources": [{"address": "terraform_data.x", "provisioners": [{"type": "local-exec"}]}]}
        self.refused("module.a.module.b.terraform_data.x: provisioners",
                     configuration={"module_calls": {"a": {"module": {"module_calls": {"b": {"module": module}}}}}})

    def test_the_pipeline_is_out_of_reach(self):
        bucket = "fx-tofu-state-111111111111-us-east-1"
        for item in (change("aws_s3_bucket.b", after={"bucket": bucket, "tags_all": TAGS}),
                     change("aws_s3_bucket_policy.b", after={"bucket": bucket}),
                     change("aws_s3_object.b", ("delete",), before={"bucket": bucket, "id": "x"}),
                     change("aws_iam_role_policy.r", after={"role": "fx-apply"}),
                     change("aws_iam_role_policy.r", after={"role": "fx-old-plan"}),
                     change("aws_iam_role.r", ("no-op",), before={"id": "fx-iam-executor"}, after={}, importing={"id": "fx-iam-executor"}),
                     change("aws_iam_policy.p", ("update",), before={"arn": "arn:aws:iam::111111111111:policy/fx-runtime-ceiling"}, after={"tags_all": TAGS}),
                     change("aws_lambda_function.f", after={"role": "arn:aws:iam::111111111111:role/fx-cfn-exec", "tags_all": TAGS})):
            self.refused("belongs to the pipeline", item)
        self.refused("access stack", change("aws_iam_openid_connect_provider.p", after={"tags_all": TAGS}))

    def test_another_repository_is_out_of_reach(self):
        state = {"resources": [
            {"mode": "managed", "type": "aws_lambda_function", "name": "f", "instances": [{"attributes": {
                "id": "billing", "function_name": "billing", "arn": "arn:aws:lambda:us-east-1:111111111111:function:billing"}}]},
            {"mode": "managed", "type": "aws_iam_role_policy", "name": "logs", "instances": [{"attributes": {"id": "billing-r:logs", "name": "logs"}}]}]}
        others = {OTHER: control.registry(state, OTHER, "billing", "c", "r")}
        for item in (change("aws_lambda_function.f", after={"function_name": "billing", "tags_all": TAGS}),
                     change("aws_lambda_permission.p", after={"function_name": "billing"}),
                     change("aws_lambda_function.f", ("no-op",), before={"id": "billing"}, after={"id": "billing"}, importing={"id": "billing"}),
                     change("aws_lambda_function.f", ("delete",), before={"id": "billing"})):
            self.refused("belongs to repository 1234", item, others=others)
        # The same name in another type, or in a role of one's own, is no conflict.
        self.assertEqual(self.check(change("aws_sqs_queue.q", after={"name": "billing", "tags_all": TAGS}),
                                    change("aws_iam_role_policy.logs", after={"name": "logs", "role": "fx-api-runtime"}), others=others), [])

    def test_the_reach_of_another_application_is_refused(self):
        def role(app, **more):
            return {"name": f"fx-{app}-runtime", "tags_all": {**TAGS, control.APP_TAG: app}, **more}
        state = {"resources": [{"mode": "managed", "type": "aws_iam_role", "name": "r", "instances": [{"attributes": role("billing", id="fx-billing-runtime")}]}]}
        others = {OTHER: control.registry(state, OTHER, "billing", "c", "r")}
        self.assertEqual(others[OTHER]["resources"][0]["app"], "billing")
        for actions in (("create",), ("update",)):
            self.refused("flowaxis:app billing belongs to repository 1234",
                         change("aws_iam_role.r", actions, after={**role("billing"), "name": "fx-api-runtime"}), others=others)
        self.assertEqual(self.check(change("aws_iam_role.r", after=role("api")), others=others), [])


class RegistryTests(unittest.TestCase):
    def test_registry_has_names_and_no_values(self):
        data = control.registry({"resources": [
            {"mode": "data", "type": "aws_region", "name": "x", "instances": [{}]},
            {"module": 'module.a["k"]', "mode": "managed", "type": "aws_ssm_parameter", "name": "p", "instances": [
                {"index_key": "one", "attributes": {"id": "/fx/p", "name": "/fx/p", "value": "secret-word"}}]}]}, OWN, "api", "abc", "9")
        self.assertEqual(data["resources"], [{"address": 'module.a["k"].aws_ssm_parameter.p["one"]', "type": "aws_ssm_parameter",
                                              "id": "/fx/p", "name": "/fx/p"}])
        self.assertNotIn("secret-word", json.dumps(data))
        self.assertEqual((data["repository_id"], data["project"], data["commit"], data["run"]), (OWN, "api", "abc", "9"))

    def test_only_other_registries_are_read(self):
        files = {"repository_id:123.json": "x", "repository_id:123.resources.json": "x", "repository_id:7.json": "x",
                 "repository_id:7.resources.json": '{"resources": [{"type": "aws_sqs_queue", "id": "q"}]}',
                 "repository_id:8.resources.json": "[]", "repository_id:9.resources.json": '{"resources": [{}]}'}
        read = []

        def call(operation, *arguments):
            if operation == "list-objects-v2":
                return subprocess.CompletedProcess([], 0, json.dumps({"Contents": [{"Key": k} for k in files]}), "")
            read.append(arguments[3])
            Path(arguments[-1]).write_text(files[arguments[3]])
            return subprocess.CompletedProcess([], 0, "{}", "")
        found, warnings = control.read_others("state", OWN, call)
        self.assertEqual((list(found), len(warnings), len(read)), (["7"], 2, 3))

        def denied(*_):
            return subprocess.CompletedProcess([], 254, "", "AccessDenied")
        for action in (lambda: control.read_others("state", OWN, denied),
                       lambda: control.write_registry("state", {"repository_id": OWN}, denied)):
            with self.assertRaisesRegex(ValueError, "AccessDenied"):
                action()

    def test_repository_id(self):
        self.assertEqual(control.state_key("123"), "repository_id:123.json")
        for bad in ("", "0", "12*", "1/2", "a", "1\n"):
            with self.assertRaises(ValueError):
                control.subject(bad)

    def test_providers(self):
        control.check_providers(["registry.opentofu.org/hashicorp/aws", "registry.terraform.io/hashicorp/random"])
        for name in ("registry.opentofu.org/hashicorp/null", "registry.opentofu.org/hashicorp/local", "example.com/hashicorp/aws",
                     "registry.opentofu.org/other/aws"):
            with self.assertRaises(ValueError):
                control.check_providers([name])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "providers/registry.opentofu.org/hashicorp/http/1.0.0").mkdir(parents=True)
            self.assertEqual(control.installed(Path(tmp)), ["registry.opentofu.org/hashicorp/http"])


if __name__ == "__main__":
    unittest.main()
