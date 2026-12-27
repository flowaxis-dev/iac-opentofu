import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from tools import control

OWN, OTHER = "123", "1234"
TAGS = {control.TAG: "repository_id:123", control.PREFIX_TAG: "fx"}
INVOKE = "arn:aws:execute-api:us-east-1:111111111111:%s/*"


def change(address, actions=("create",), before=None, after=None, unknown=None, **more):
    return {"address": address, "type": address.split(".")[-2],
            "change": {"actions": list(actions), "before": before, "after": after, "after_unknown": unknown or {}, **more}}


class PlanCase(unittest.TestCase):
    def check(self, *items, others=None, configuration=None):
        shown = {"resource_changes": list(items), "configuration": {"root_module": configuration or {}}}
        return control.check_plan(shown, "fx", OWN, others or {})

    def refused(self, text, *items, **options):
        self.assertIn(text, "\n".join(self.check(*items, **options)))


class PlanRules(PlanCase):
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
        for tags in ({control.TAG: TAGS[control.TAG]}, {**TAGS, control.PREFIX_TAG: "other"}):
            self.refused("flowaxis:prefix must be fx", change("aws_sqs_queue.q", after={"name": "q", "tags_all": tags}))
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
        for kind in ("cache_policy", "origin_access_control", "origin_request_policy", "response_headers_policy"):
            self.refused("has no owner tag", change(f"aws_cloudfront_{kind}.p", after={"name": "fx-web"}))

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


class ScopedIds(PlanCase):
    """Types whose ID is only unique inside another resource."""
    STAGE = "arn:aws:apigateway:us-east-1::/apis/%s/stages/$default"
    WAYS = (("update",), ("delete",), ("delete", "create"), ("forget",))

    def others(self, kind, *instances):
        state = {"resources": [{"mode": "managed", "type": kind, "name": "x", "instances": [{"attributes": values} for values in instances]}]}
        return {OTHER: control.registry(state, OTHER, "billing", "c", "r")}

    def test_edge_functions_belong_to_one_repository(self):
        item = change("aws_cloudfront_function.router", after={"name": "fx-web-router", "tags_all": TAGS})
        self.assertEqual(self.check(item), [])
        self.refused("belongs to repository 1234", item, others=self.others("aws_cloudfront_function", {"name": "fx-web-router"}))

    def changes(self, kind, values):
        values = {**values, "tags_all": TAGS} if kind == "aws_apigatewayv2_stage" else values
        for actions in self.WAYS:
            yield change(f"{kind}.x", actions, before=values, after=values if set(actions) & {"update", "create"} else None)
        yield change(f"{kind}.x", ("no-op",), before=values, after=values, importing={"id": values["id"]})

    def stage(self, api):
        return {"id": "$default", "name": "$default", "api_id": api, "arn": self.STAGE % api}

    def permission(self, function, **more):
        return {"id": "AllowHttpApi", "statement_id": "AllowHttpApi", "function_name": function, "qualifier": "", **more}

    def test_the_same_id_in_another_place_is_no_conflict(self):
        for kind, other, own in (
                ("aws_apigatewayv2_stage", self.stage("other1"), self.stage("mine1")),
                ("aws_lambda_permission", self.permission("billing"), self.permission("api")),
                ("aws_lambda_permission", self.permission("api", qualifier="blue"), self.permission("api", qualifier="live")),
                ("aws_cloudwatch_log_metric_filter", {"id": "errors", "name": "errors", "log_group_name": "/a"},
                 {"id": "errors", "name": "errors", "log_group_name": "/b"}),
                ("aws_s3_object", {"id": "index.html", "key": "index.html", "bucket": "a"}, {"id": "index.html", "key": "index.html", "bucket": "b"}),
                ("aws_appautoscaling_policy", {"id": "cpu", "name": "cpu", "service_namespace": "ecs", "resource_id": "service/a", "scalable_dimension": "d"},
                 {"id": "cpu", "name": "cpu", "service_namespace": "ecs", "resource_id": "service/b", "scalable_dimension": "d"})):
            for item in self.changes(kind, own):
                self.assertEqual(self.check(item, others=self.others(kind, other)), [], item)

    def test_the_item_of_another_repository_stays_out_of_reach(self):
        # The parent is in no registry here, so only the key of the item itself can refuse the change.
        for kind, values in [("aws_apigatewayv2_stage", {k: v for k, v in self.stage("other1").items() if k != "arn"}),
                             ("aws_lambda_permission", self.permission("billing"))] + [
                (kind, {"id": "x", **{name: name for name in names}}) for kind, names in control.SCOPED.items()]:
            for item in self.changes(kind, values):
                self.refused("belongs to repository 1234", item, others=self.others(kind, values))

    def test_a_function_by_any_of_its_names(self):
        arn = "arn:aws:lambda:us-east-1:111111111111:function:billing"
        for one, two in ((arn, "billing"), ("billing", arn), (arn + ":live", "billing"), ("111111111111:function:billing", arn)):
            for item in self.changes("aws_lambda_permission", self.permission(one)):
                self.refused("belongs to repository 1234", item, others=self.others("aws_lambda_permission", self.permission(two)))
        function = {OTHER: {"resources": [{"type": "aws_lambda_function", "id": "billing", "name": "billing", "arn": arn}]}}
        for name in ("billing", arn, arn + ":live", "111111111111:function:billing"):
            self.refused("billing belongs to repository 1234", change("aws_lambda_permission.p", after={"function_name": name}), others=function)

    def test_registries_written_before_the_key(self):
        def old(kind, **values):
            return {OTHER: {"resources": [{"type": kind, **values}]}}
        stage, permission = "aws_apigatewayv2_stage", "aws_lambda_permission"
        for item in self.changes(stage, self.stage("mine1")):
            self.assertEqual(self.check(item, others=old(stage, id="$default", arn=self.STAGE % "other1")), [])
            self.refused("belongs to repository 1234", item, others=old(stage, id="$default", arn=self.STAGE % "mine1"))
        for item in self.changes(permission, self.permission("api")):
            self.assertEqual(self.check(item, others=old(permission, id="AllowHttpApi")), [])
        # Neither an ARN nor a parent that is checked says whose it is, so the ID still decides.
        hook = {"id": "drain", "name": "drain", "autoscaling_group_name": "a"}
        for item in self.changes("aws_autoscaling_lifecycle_hook", hook):
            self.refused("belongs to repository 1234", item, others=old("aws_autoscaling_lifecycle_hook", id="drain"))

    def test_values_outside_of_aws_have_no_owner(self):
        password = {"id": "none"}  # the same in every random_password
        for item in self.changes("random_password", password):
            self.assertEqual(self.check(item, others=self.others("random_password", password)), [])


class SharedUse(PlanCase):
    """Using a resource of another repository, and adding to it, without changing it."""
    ARN = "arn:aws:sns:us-east-1:111111111111:fx-shared"
    OTHERS = {OTHER: {"resources": [
        {"type": "aws_apigatewayv2_api", "id": "shared1", "name": "fx-shared"}, {"type": "aws_api_gateway_rest_api", "id": "rest1"},
        {"type": "aws_apigatewayv2_route", "id": "route1"}, {"type": "aws_apigatewayv2_integration", "id": "int1"},
        {"type": "aws_apigatewayv2_api_mapping", "id": "map1"}, {"type": "aws_sns_topic", "id": ARN, "arn": ARN, "name": "fx-shared"},
        {"type": "aws_sns_topic_subscription", "id": ARN + ":1", "arn": ARN + ":1"},
        {"type": "aws_cloudwatch_event_bus", "id": "fx-shared", "name": "fx-shared"}]}}

    def policy(self, resource=None, action="execute-api:Invoke", **statement):
        statement = {"Effect": "Allow", "Action": action, "Resource": resource, **statement}
        return json.dumps({"Statement": {k: v for k, v in statement.items() if v is not None}})

    def role_policy(self, document, actions=("create",)):
        return change("aws_iam_role_policy.p", actions, after={"role": "fx-api-runtime", "policy": document})

    def test_additions_to_a_shared_resource(self):
        self.assertEqual(self.check(
            change("aws_apigatewayv2_integration.i", after={"api_id": "shared1"}),
            change("aws_apigatewayv2_route.r", after={"api_id": "shared1", "route_key": "GET /a"}),
            change("aws_apigatewayv2_route.r", ("delete",), before={"api_id": "shared1", "id": "mine"}),
            change("aws_apigatewayv2_api_mapping.m", after={"api_id": "shared1", "domain_name": "api.example.com"}),
            change("aws_sns_topic_subscription.s", after={"topic_arn": self.ARN, "protocol": "sqs"}),
            change("aws_cloudwatch_event_rule.r", after={"name": "fx-api", "event_bus_name": "fx-shared", "tags_all": TAGS}),
            change("aws_lambda_event_source_mapping.m", after={"function_name": "api", "event_source_arn": self.ARN, "tags_all": TAGS}),
            others=self.OTHERS), [])

    def test_what_another_repository_added_stays_its_own(self):
        for kind, values in (("route", {"api_id": "shared1", "id": "route1"}), ("integration", {"api_id": "shared1", "id": "int1"}),
                             ("api_mapping", {"api_id": "shared1", "id": "map1"})):
            for actions in (("update",), ("delete",), ("delete", "create")):
                self.refused("belongs to repository 1234", change(f"aws_apigatewayv2_{kind}.x", actions, before=values, after=values), others=self.OTHERS)
            self.refused("belongs to repository 1234", change(f"aws_apigatewayv2_{kind}.x", ("no-op",), before=values, after=values,
                                                              importing={"id": "shared1/" + values["id"]}), others=self.OTHERS)
        self.refused("belongs to repository 1234", change("aws_sns_topic_subscription.s", ("delete",), before={
            "topic_arn": self.ARN, "arn": self.ARN + ":1"}), others=self.OTHERS)

    def test_the_shared_resource_itself_stays_out_of_reach(self):
        for item in (change("aws_apigatewayv2_api.a", ("update",), before={"id": "shared1"}, after={"id": "shared1", "tags_all": TAGS}),
                     change("aws_apigatewayv2_api.a", ("delete",), before={"id": "shared1"}),
                     change("aws_apigatewayv2_stage.s", after={"api_id": "shared1", "tags_all": TAGS}),
                     change("aws_apigatewayv2_authorizer.a", after={"api_id": "shared1"}),
                     change("aws_api_gateway_resource.r", after={"rest_api_id": "rest1"}),
                     change("aws_sns_topic_policy.p", after={"arn": self.ARN}),
                     change("aws_cloudwatch_event_bus_policy.p", after={"event_bus_name": "fx-shared"}),
                     change("aws_cloudwatch_event_permission.p", after={"event_bus_name": "fx-shared"})):
            self.refused("belongs to repository 1234", item, others=self.OTHERS)

    def test_calls_to_an_api_of_the_prefix(self):
        mine = change("aws_apigatewayv2_api.a", ("no-op",), before={"id": "mine1"}, after={"id": "mine1"})
        for document in (self.policy(INVOKE % "shared1"), self.policy([INVOKE % "rest1", INVOKE % "mine1"], ["execute-api:*", "sqs:SendMessage"]),
                         self.policy("arn:aws:s3:::fx-api/*", "*"), self.policy("*", "sqs:SendMessage"),
                         self.policy("*", None, NotAction="execute-api:*"), self.policy("*", Effect="Deny")):
            self.assertEqual(self.check(mine, self.role_policy(document), others=self.OTHERS), [], document)
        self.assertEqual(self.check(change("aws_iam_role_policy.p", after={"role": "r"}, unknown={"policy": True})), [])

    def test_calls_to_any_other_api_are_refused(self):
        for document in (self.policy(INVOKE % "foreign"), self.policy(INVOKE % "*"), self.policy(INVOKE % "shared*"), self.policy("*"),
                         self.policy(INVOKE % "${aws:PrincipalTag/x}"), self.policy("arn:aws:execute-api:*"), self.policy("arn:aws:*:*:*:shared*"),
                         self.policy([INVOKE % "shared1", INVOKE % "foreign"]), self.policy("*", "Execute-API:Inv*"), self.policy("*", "*"),
                         self.policy("*", None, NotAction="iam:*"), self.policy(NotResource=INVOKE % "shared1")):
            for actions in (("create",), ("update",), ("no-op",)):
                self.refused("no API in the registries of this prefix", self.role_policy(document, actions), others=self.OTHERS)
            self.refused("no API", change("aws_iam_policy.p", after={"name": "fx-p", "policy": document, "tags_all": TAGS}), others=self.OTHERS)
            self.refused("no API", change("aws_iam_role.r", after={"name": "fx-r", "tags_all": TAGS, "inline_policy": [{"policy": document}]}),
                         others=self.OTHERS)
        # Reading an API as data does not make it one of the prefix. A policy on its way out does not matter.
        data = {**change("aws_apigatewayv2_api.d", ("read",), after={"id": "foreign"}), "mode": "data"}
        self.refused("no API", data, self.role_policy(self.policy(INVOKE % "foreign")))
        self.assertEqual(self.check(change("aws_iam_role_policy.p", ("delete",), before={"role": "r", "policy": self.policy("*")})), [])
        self.refused("cannot be read", self.role_policy("[]"))

    def test_managed_policies_that_open_every_api(self):
        head = "arn:aws:iam::aws:policy/"
        for item in (change("aws_iam_role_policy_attachment.a", after={"role": "r", "policy_arn": head + "AdministratorAccess"}),
                     change("aws_iam_role_policy_attachments_exclusive.a", after={"policy_arns": [head + "PowerUserAccess"]}),
                     change("aws_iam_role.r", after={"name": "r", "tags_all": TAGS, "managed_policy_arns": [head + "AmazonAPIGatewayInvokeFullAccess"]})):
            self.refused("opens the APIs of every prefix", item)
        self.assertEqual(self.check(change("aws_iam_role_policy_attachment.a", after={"role": "r", "policy_arn": head + "AWSXRayDaemonWriteAccess"})), [])


class Retention(PlanCase):
    ANCHOR = "arn:aws:rolesanywhere:us-east-1:111111111111:trust-anchor/00000000-0000-0000-0000-000000000001"
    FOREIGN = ANCHOR[:-1] + "2"
    LOCK = "aws_s3_bucket_object_lock_configuration.b"

    def check(self, *items, others=None, configuration=None):
        owners = {self.ANCHOR: TAGS[control.TAG], self.FOREIGN: "repository_id:1234"}
        return control.check_plan({"resource_changes": list(items)}, "fx", OWN, others or {}, owners.get)

    def test_only_a_retention_that_can_be_undone(self):
        def lock(mode):
            return {"rule": [{"default_retention": [{"mode": mode, "days": 30}]}]}
        self.assertEqual(self.check(change(self.LOCK, after={"bucket": "fx-b", **lock("GOVERNANCE")}),
                                    change("aws_s3_bucket.b", after={"bucket": "fx-b", "tags_all": TAGS}, unknown={"object_lock_configuration": True})), [])
        for actions in (("create",), ("update",), ("no-op",)):
            self.refused("COMPLIANCE cannot be undone", change(self.LOCK, actions, after=lock("COMPLIANCE")))
        self.refused("COMPLIANCE cannot be undone", change("aws_s3_bucket.b", after={"tags_all": TAGS, "object_lock_configuration": [lock("COMPLIANCE")]}))
        for unknown in ({"rule": True}, {"rule": [{"default_retention": [{"mode": True}]}]}):
            self.refused("only known after apply", change(self.LOCK, after=lock(None), unknown=unknown))
        self.refused("only known after apply", change("aws_s3_bucket.b", after={"tags_all": TAGS, "object_lock_configuration": [lock(None)]},
                                                      unknown={"object_lock_configuration": [{"rule": [{"default_retention": [{"mode": True}]}]}]}))

    def test_types_that_stay_with_the_administrator(self):
        self.refused("an administrator creates it", change("aws_rolesanywhere_trust_anchor.a", after={"tags_all": TAGS}))
        for kind in ("public_access_block", "ownership_controls", "acl"):
            self.refused("New buckets already block public access", change(f"aws_s3_bucket_{kind}.b", after={"bucket": "fx-b"}))

    def role(self, condition, actions=("create",), principal=None, **more):
        document = {"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Condition": condition,
                                   "Principal": principal or {"Service": control.ROLES_ANYWHERE}}]}
        return change("aws_iam_role.w", actions, after={"name": "fx-w", "tags_all": TAGS, "assume_role_policy": json.dumps(document)}, **more)

    def test_a_machine_enters_with_its_own_anchor_and_certificate(self):
        name = {"aws:PrincipalTag/x509Subject/CN": "backup"}
        self.assertEqual(self.check(self.role({"ArnEquals": {"aws:SourceArn": self.ANCHOR}, "StringEquals": name}),
                                    self.role({"StringEquals": {"AWS:sourcearn": [self.ANCHOR], **name}}),
                                    self.role({}, principal={"Service": "lambda.amazonaws.com"})), [])
        for condition in ({}, {"StringEquals": name}, {"ArnLike": {"aws:SourceArn": self.ANCHOR[:-1] + "*"}, "StringEquals": name},
                          {"ArnEqualsIfExists": {"aws:SourceArn": self.ANCHOR}, "StringEquals": name},
                          {"ArnNotEquals": {"aws:SourceArn": self.ANCHOR}, "StringEquals": name},
                          {"ArnEquals": {"aws:SourceArn": []}, "StringEquals": name},
                          {"ArnLike": {"aws:SourceArn": [self.ANCHOR, "*"]}, "StringEquals": name}):
            for actions in (("create",), ("update",), ("no-op",)):
                self.refused("needs aws:SourceArn", self.role(condition, actions))
        for condition in ({}, {"StringLike": {"aws:PrincipalTag/x509Subject/CN": "*"}}, {"StringEqualsIfExists": name}, {"StringNotEquals": name}):
            self.refused("condition on the certificate", self.role({"ArnEquals": {"aws:SourceArn": self.ANCHOR}, **condition}))
        for arn, text in ((self.FOREIGN, "it has repository_id:1234"), (self.ANCHOR[:-1] + "3", "none that can be read")):
            self.refused(text, self.role({"ArnEquals": {"aws:SourceArn": [self.ANCHOR, arn]}, "StringEquals": name}))
        self.refused("needs aws:SourceArn", self.role({}, principal={"Service": ["lambda.amazonaws.com", "RolesAnywhere.amazonaws.com"]}))
        self.refused("cannot be read", change("aws_iam_role.w", after={"tags_all": TAGS, "assume_role_policy": "[]"}))

    def test_a_profile_has_only_roles_of_its_root(self):
        head = "arn:aws:iam::111111111111:role/"
        mine = change("aws_iam_role.w", ("no-op",), before={"arn": head + "fx-w"}, after={"arn": head + "fx-w"})

        def profile(*arns, actions=("create",)):
            return change("aws_rolesanywhere_profile.p", actions, after={"name": "p", "role_arns": list(arns), "tags_all": TAGS})
        self.assertEqual(self.check(mine, profile(head + "fx-w")), [])
        self.assertEqual(self.check(change("aws_rolesanywhere_profile.p", after={"tags_all": TAGS}, unknown={"role_arns": True})), [])
        for name in ("fx-other", "fx-apply"):
            for actions in (("create",), ("no-op",)):
                self.refused("is no role of this root", mine, profile(head + "fx-w", head + name, actions=actions))
        data = {**change("aws_iam_role.d", ("read",), after={"arn": head + "fx-other"}), "mode": "data"}
        self.refused("is no role of this root", data, profile(head + "fx-other"))
        unknown = change("aws_iam_role.w", after={"tags_all": TAGS}, unknown={"assume_role_policy": True})
        self.refused("its trust anchor cannot be checked", unknown, profile())
        self.assertEqual(self.check(unknown), [])

    def test_the_anchor_is_checked_next_to_other_registries(self):
        name = {"aws:PrincipalTag/x509Subject/CN": "backup"}
        others = {OTHER: {"resources": [{"type": "aws_sqs_queue", "id": "other", "name": "other"}]}, "77": {"resources": []}}
        own = self.role({"ArnEquals": {"aws:SourceArn": self.ANCHOR}, "StringEquals": name})
        self.assertEqual(self.check(own, others=others), [])
        for arn, text in ((self.FOREIGN, "it has repository_id:1234"), (self.ANCHOR[:-1] + "3", "none that can be read")):
            self.refused(text, self.role({"ArnEquals": {"aws:SourceArn": arn}, "StringEquals": name}), others=others)
        self.refused("condition on the certificate", self.role({"ArnEquals": {"aws:SourceArn": self.ANCHOR}}), others=others)
        self.refused("COMPLIANCE cannot be undone",
                     change(self.LOCK, after={"rule": [{"default_retention": [{"mode": "COMPLIANCE"}]}]}), others=others)

    def test_the_owner_of_an_anchor(self):
        def answer(code, text):
            def call(*arguments, service):
                self.assertEqual((service, arguments), ("rolesanywhere", ("list-tags-for-resource", "--resource-arn", self.ANCHOR, "--region", "us-east-1")))
                return subprocess.CompletedProcess([], code, text, "AccessDenied")
            return call
        tags = json.dumps({"tags": [{"key": control.TAG, "value": "repository_id:123"}]})
        self.assertEqual(control.anchor_owner(self.ANCHOR, answer(0, tags)), "repository_id:123")
        self.assertIsNone(control.anchor_owner(self.ANCHOR, answer(0, '{"tags": []}')))
        self.assertIsNone(control.anchor_owner(self.ANCHOR, answer(254, "")))


class BucketTags(unittest.TestCase):
    STATE = {"resources": [{"mode": "managed", "type": "aws_s3_bucket", "name": "b", "instances": [{"attributes": {"bucket": "fx-b"}}, {}]},
                           {"mode": "data", "type": "aws_s3_bucket", "name": "d", "instances": [{"attributes": {"bucket": "fx-other"}}]}]}

    def run_with(self, version, code=0, state=None):
        called = []

        def call(*arguments):
            called.append(arguments)
            return subprocess.CompletedProcess([], code, "", "AccessDenied")
        with tempfile.TemporaryDirectory() as tmp:
            if version:
                (Path(tmp) / ".terraform.lock.hcl").write_text(
                    f'provider "registry.opentofu.org/hashicorp/aws" {{\n  version     = "{version}"\n  constraints = "~> 6.0"\n}}\n')
            return called, list(control.enforce_tags(state or self.STATE, Path(tmp), call))

    def test_only_own_buckets(self):
        for version in ("6.23.0", "6.75.0", "7.0.0"):
            self.assertEqual(self.run_with(version), ([("put-bucket-abac", "--bucket", "fx-b", "--abac-status", "Status=Enabled")], []))
        self.assertEqual(self.run_with("6.75.0", state={"version": 4}), ([], []))

    def test_an_older_provider_or_a_refusal_only_warns(self):
        for version in ("5.100.0", "6.22.9", None):
            called, warnings = self.run_with(version)
            self.assertEqual((called, len(warnings)), ([], 1))
        self.assertIn("AccessDenied", self.run_with("6.75.0", 254)[1][0])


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
