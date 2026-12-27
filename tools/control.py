"""Ownership rules that every plan has to pass before anything changes.

The rules live in the FlowAxis workflow, so a consumer cannot leave them out. They protect against
mistakes and collisions between repositories. They are not the last line: code of the root runs with
the credentials of the job, so the IAM policies of the central roles repeat the rules that matter.
"""
from fnmatch import fnmatchcase
import json
import re
import subprocess
import tempfile

TAG = "flowaxis:repo"
PREFIX_TAG = "flowaxis:prefix"  # the runtime ceiling opens what has it to every application of the prefix
APP_TAG = "flowaxis:app"  # on a runtime role, the runtime ceiling opens the logs and writable values with this name
HOSTS = ("registry.opentofu.org", "registry.terraform.io")
# Providers that start programs, read local files or call other hosts would escape these rules.
PROVIDERS = frozenset(f"{host}/hashicorp/{name}" for host in HOSTS for name in ("aws", "archive", "random"))
CLOSED = "is refused by the Apply role, because one action both closes and opens a bucket. New buckets already block public access"
SHARED = "has no owner tag, so the pipeline cannot create it. Use {}, as modules/static-site does"
REFUSED_TYPES = {
    "aws_cloudfront_cache_policy": SHARED.format("a managed cache policy"),
    "aws_cloudfront_origin_access_control": SHARED.format("the one of the prefix, from the variable site_access_control"),
    "aws_cloudfront_origin_request_policy": SHARED.format("a managed origin request policy"),
    "aws_cloudfront_response_headers_policy": SHARED.format("a managed response headers policy or a CloudFront function"),
    "aws_iam_openid_connect_provider": "belongs to the access stack",
    "aws_rolesanywhere_trust_anchor": "decides which certificates enter the account, so an administrator creates it with trust-anchor.yaml",
    "aws_s3_bucket_acl": CLOSED, "aws_s3_bucket_ownership_controls": CLOSED, "aws_s3_bucket_public_access_block": CLOSED,
}
ALEXA = "alexa-connectedhome.amazon.com"  # IAM has no condition for the skill ID when a permission is added
# Attribute with the name that is unique in the account, for each type that has one.
NAMES = {
    "aws_cloudfront_function": "name",
    "aws_cloudwatch_dashboard": "dashboard_name", "aws_cloudwatch_event_bus": "name", "aws_cloudwatch_log_group": "name",
    "aws_cloudwatch_metric_alarm": "alarm_name", "aws_dynamodb_table": "name", "aws_ecr_repository": "name",
    "aws_iam_policy": "name", "aws_iam_role": "name", "aws_lambda_function": "function_name",
    "aws_lambda_layer_version": "layer_name", "aws_s3_bucket": "bucket", "aws_scheduler_schedule_group": "name",
    "aws_secretsmanager_secret": "name", "aws_sfn_state_machine": "name", "aws_sns_topic": "name",
    "aws_sqs_queue": "name", "aws_ssm_parameter": "name",
}
# Attributes that point to a resource that may belong to another repository.
REFERENCES = {
    "api_id": "aws_apigatewayv2_api", "bucket": "aws_s3_bucket", "function_name": "aws_lambda_function",
    "log_group_name": "aws_cloudwatch_log_group", "policy_arn": "aws_iam_policy", "queue_url": "aws_sqs_queue",
    "rest_api_id": "aws_api_gateway_rest_api", "role": "aws_iam_role", "secret_arn": "aws_secretsmanager_secret",
    "secret_id": "aws_secretsmanager_secret", "table_name": "aws_dynamodb_table", "topic_arn": "aws_sns_topic",
    "user_pool_id": "aws_cognito_user_pool",
}
# The same, for types that name the other resource in an attribute of their own.
MORE_REFERENCES = {
    "aws_cloudwatch_event_bus_policy": {"event_bus_name": "aws_cloudwatch_event_bus"},
    "aws_cloudwatch_event_permission": {"event_bus_name": "aws_cloudwatch_event_bus"},
    "aws_sns_topic_policy": {"arn": "aws_sns_topic"},
}
# Types whose ID repeats: it is only unique together with these attributes. The last one may be empty.
SCOPED = {
    "aws_apigatewayv2_stage": ("api_id", "name"),
    "aws_appautoscaling_policy": ("service_namespace", "resource_id", "scalable_dimension", "name"),
    "aws_autoscaling_lifecycle_hook": ("autoscaling_group_name", "name"),
    "aws_autoscaling_policy": ("autoscaling_group_name", "name"),
    "aws_autoscaling_schedule": ("autoscaling_group_name", "scheduled_action_name"),
    "aws_cloudwatch_log_account_policy": ("policy_type", "policy_name"),
    "aws_cloudwatch_log_metric_filter": ("log_group_name", "name"),
    "aws_cloudwatch_log_stream": ("log_group_name", "name"),
    "aws_elastic_beanstalk_application_version": ("application", "name"),
    "aws_elastic_beanstalk_configuration_template": ("application", "name"),
    "aws_iam_group_membership": ("group", "name"),
    "aws_iam_policy_attachment": ("policy_arn", "name"),
    "aws_lambda_permission": ("function_name", "statement_id", "qualifier"),
    "aws_opensearchserverless_access_policy": ("type", "name"),
    "aws_opensearchserverless_lifecycle_policy": ("type", "name"),
    "aws_opensearchserverless_security_policy": ("type", "name"),
    "aws_s3_bucket_object": ("bucket", "key"), "aws_s3_object": ("bucket", "key"), "aws_s3_object_copy": ("bucket", "key"),
    "aws_service_discovery_instance": ("service_id", "instance_id"),
    "aws_ses_event_destination": ("configuration_set_name", "name"),
    "aws_ses_receipt_rule": ("rule_set_name", "name"),
}
# What a repository may add to a resource of another one. The item it adds is its own, by ID and ARN.
ADDITIONS = {
    "aws_apigatewayv2_api_mapping": "api_id", "aws_apigatewayv2_integration": "api_id", "aws_apigatewayv2_route": "api_id",
    "aws_sns_topic_subscription": "topic_arn",
}
APIS = ("aws_apigatewayv2_api", "aws_api_gateway_rest_api")
INVOKE = "execute-api:invoke"  # has neither a tag nor a name in the ARN, so IAM cannot limit it to the prefix
ROLES_ANYWHERE = "rolesanywhere.amazonaws.com"
ANCHOR = re.compile(r"arn:[a-z-]+:rolesanywhere:[a-z0-9-]+:[0-9]{12}:trust-anchor/[0-9a-f-]{36}")
EVERY_API = re.compile(r"arn:[^:]+:iam::aws:policy/(AdministratorAccess|AmazonAPIGatewayInvokeFullAccess|PowerUserAccess)")


def subject(repository_id):
    """The OIDC subject of the repository. IAM compares it with the keys and tags below."""
    if not re.fullmatch(r"[1-9][0-9]{0,19}", repository_id):
        raise ValueError("invalid repository ID")
    return f"repository_id:{repository_id}"


def state_key(repository_id):
    return subject(repository_id) + ".json"


def registry_key(repository_id):
    return subject(repository_id) + ".resources.json"


def check_providers(names):
    refused = sorted(set(names) - PROVIDERS)
    if refused:
        raise ValueError("provider not allowed: " + ", ".join(refused) + ". Use only hashicorp/aws, archive and random")


def locked(root):
    """Providers in the lock file. init uses -lockfile=readonly, so it cannot install any other."""
    path = root / ".terraform.lock.hcl"
    return re.findall(r'(?m)^\s*provider\s+"([^"]+)"', path.read_text(encoding="utf-8")) if path.exists() else []


def installed(data):
    return ["/".join(path.relative_to(data / "providers").parts) for path in (data / "providers").glob("*/*/*")]


def provisioners(module, where=""):
    for item in module.get("resources", []):
        if item.get("provisioners"):
            yield where + item["address"]
    for name, call in module.get("module_calls", {}).items():
        yield from provisioners(call.get("module", {}), f"{where}module.{name}.")


def protected(prefix):
    """Names of the pipeline itself, by type."""
    head = re.escape(prefix) + "-"
    return {
        "aws_s3_bucket": re.compile(rf"{head}(templates|tofu-state|artifacts)-[0-9]{{12}}-[a-z0-9-]+"),
        "aws_iam_role": re.compile(rf"{head}((.+-)?(publish|plan|apply)|mcp-proposer|workflow-(proposer|executor)|cfn-exec|"
                                   r"iam-(proposer|executor|exec-app|exec-roles)|layer-publisher|roles-.+)"),
        "aws_iam_policy": re.compile(rf"{head}(propose-changesets|pipeline-.+|roles-.+|(.+-)?(ceiling|boundary|guard))"),
    }


def function(name):
    """The bare name of a function, which may also be given as an ARN or with a qualifier."""
    return re.sub(r"^.*\bfunction:([^:]+).*$", r"\1", name) if isinstance(name, str) else name


def scoped(kind, values):
    """What identifies a resource whose ID repeats. None for other types, and while a part is unknown."""
    parts = [function(values.get(key)) if key == "function_name" else values.get(key) for key in SCOPED.get(kind, ())]
    return "|".join(part or "" for part in parts) if parts and all(parts[:-1]) else None


def claims(item):
    """The values by which a resource in a registry belongs to its repository."""
    kind = item["type"]
    if not kind.startswith("aws_"):
        return []  # random and archive have nothing in the account, and every random_password has the ID "none"
    if kind not in SCOPED:
        return [item.get(key) for key in ("id", "arn", "name")]
    # Registries from before v3.3 have no key. There the ARN, or the check of the parent, takes its place.
    known = item.get("key") or item.get("arn") or set(SCOPED[kind]) & set(REFERENCES)
    return [item.get("key"), item.get("arn")] if known else [item.get("id")]


def targets(kind, change):
    """(type, value) for the resource itself and for the resources that it changes or uses."""
    found = set()
    for values in (change.get("before") or {}, change.get("after") or {}):
        found |= {(kind, values.get(key)) for key in ("id", "arn", NAMES.get(kind, "id"))}
        found |= {(kind, scoped(kind, values)), ("aws_lambda_function", function(values.get("function_name")))}
        found |= {(parent, values.get(key)) for key, parent in REFERENCES.items() if ADDITIONS.get(kind) != key}
        found |= {(parent, values.get(key)) for key, parent in MORE_REFERENCES.get(kind, {}).items()}
    found.add((kind, (change.get("importing") or {}).get("id")))
    return {(parent, value) for parent, value in found if isinstance(value, str) and value}


def listed(value):
    return value if isinstance(value, list) else [] if value is None else [value]


def invoked(document):
    """What a policy lets its role call: API IDs, and whole ARNs where the ID is open."""
    for statement in listed(json.loads(document).get("Statement")):
        def names(key):
            return any(fnmatchcase(INVOKE, pattern.lower()) for pattern in listed(statement.get(key)))
        if statement.get("Effect") != "Allow" or not (names("Action") if "Action" in statement else not names("NotAction")):
            continue
        if "Resource" not in statement:
            yield "NotResource"
        for arn in listed(statement.get("Resource")):
            parts = (arn.split(":", 5) + ["*"] * 5)[:6]  # AWS completes a short ARN with wildcards
            if fnmatchcase("execute-api", parts[2]):
                api = parts[5].split("/")[0]
                yield api if re.fullmatch(r"[a-z0-9]+", api) else arn


def check_calls(kind, after, apis):
    """Refuse a policy that opens an API which is not known to belong to the prefix."""
    documents = [after.get("policy")] if kind in ("aws_iam_policy", "aws_iam_role_policy") else []
    managed = listed(after.get("policy_arn")) + listed(after.get("policy_arns"))
    if kind == "aws_iam_role":
        documents = [item.get("policy") for item in listed(after.get("inline_policy"))]
        managed = listed(after.get("managed_policy_arns"))
    for document in filter(None, documents):
        try:
            for api in invoked(document):
                if api not in apis:
                    yield (f"execute-api:Invoke on {api}, which is no API in the registries of this prefix. Name each API by its ID, "
                           "and run the pipeline of the repository that owns it first")
        except (ValueError, AttributeError, TypeError):
            yield "the policy cannot be read"
    if kind.startswith("aws_iam_"):
        yield from (f"{arn} opens the APIs of every prefix" for arn in managed if isinstance(arn, str) and EVERY_API.fullmatch(arn))


def blocks(values, *path):
    """Nested blocks at a path, in plan values or in after_unknown. True stands for a block that is unknown as a whole."""
    found = [values]
    for name in path:
        found = [item if item is True else item.get(name) for item in found if item is True or isinstance(item, dict)]
        found = [part for item in found for part in listed(item)]
    return found


def check_lock(kind, after, unknown):
    """IAM has no condition for the mode, and a bucket in COMPLIANCE keeps its objects until the account is closed."""
    path = {"aws_s3_bucket_object_lock_configuration": ("rule", "default_retention", "mode"),
            "aws_s3_bucket": ("object_lock_configuration", "rule", "default_retention", "mode")}.get(kind)
    if not path:
        return
    if any(str(mode).upper() == "COMPLIANCE" for mode in blocks(after, *path)):
        yield "COMPLIANCE cannot be undone by anybody, not even by the root user. Use GOVERNANCE"
    # The older attribute of aws_s3_bucket is computed: unknown as a whole, it only means that nobody set it.
    if True in blocks(unknown, *path) and not (kind == "aws_s3_bucket" and unknown.get(path[0]) is True):
        yield "the retention mode is only known after apply, so it cannot be checked"


def restricted(statement):
    """The values that a statement requires, by lower-case condition key. Operators that accept a missing key do not count."""
    found = {}
    for operator, keys in (statement.get("Condition") or {}).items():
        if operator.lower() in ("stringequals", "stringlike", "arnequals", "arnlike"):
            for key, values in keys.items():
                found.setdefault(key.lower(), []).append(listed(values))
    return found


def check_trust(document, repository_id, owner):
    """Without its own anchor and a certificate, a role would open to every machine of every anchor in the account."""
    for statement in listed(json.loads(document).get("Statement")):
        principal = statement.get("Principal")
        services = listed(principal.get("Service")) if isinstance(principal, dict) else []
        if statement.get("Effect") != "Allow" or ROLES_ANYWHERE not in [name.lower() for name in services]:
            continue
        conditions = restricted(statement)
        # Conditions with the same key in two operators must all hold, so one list of whole ARNs is enough.
        anchors = next((values for values in conditions.get("aws:sourcearn", []) if values and all(ANCHOR.fullmatch(v) for v in values)), [])
        if not anchors:
            yield "a trust in Roles Anywhere needs aws:SourceArn with the whole ARN of a trust anchor"
        for arn in anchors:
            found = owner(arn)
            if found != subject(repository_id):
                yield f"{arn} must have the tag {TAG} {subject(repository_id)}, and it has {found or 'none that can be read'}"
        if not any(key.startswith("aws:principaltag/x509") and values and all(re.search(r"[^*?]", v) for v in values)
                   for key, lists in conditions.items() for values in lists):
            yield "a trust in Roles Anywhere needs a condition on the certificate, such as aws:PrincipalTag/x509Subject/CN"


def check_plan(shown, prefix, repository_id, others, owner=None):
    """Refuse a plan that reaches outside of its repository. others maps repository IDs to registries, owner a trust anchor to its tag."""
    owner = owner or anchor_owner
    problems = [f"{address}: provisioners are not allowed" for address in
                provisioners(shown.get("configuration", {}).get("root_module", {}))]
    owners, apps, apis = {}, {}, set()
    for other, registry in others.items():
        for item in registry["resources"]:
            owners |= {(item["type"], value): other for value in claims(item) if value}
            if item["type"] in APIS:
                apis.add(item.get("id"))
            if item.get("app"):
                apps[item["app"]] = other
    pipeline, own = protected(prefix), subject(repository_id)
    changes = shown.get("resource_changes", [])
    roles, profiles = set(), False
    for item in changes:
        if item.get("mode") == "data":
            continue
        sides = [item["change"].get(side) or {} for side in ("before", "after")]
        if item["type"] in APIS:
            apis |= {side.get("id") for side in sides}
        if item["type"] == "aws_iam_role":
            roles |= {side.get("arn") for side in sides}
        profiles |= item["type"] == "aws_rolesanywhere_profile"
    for item in changes:
        address, kind, change = item["address"], item["type"], item["change"]
        actions = change["actions"]
        if actions == ["read"]:
            continue
        # Also without a change: on creation, a policy with the ID of a new API is only known after apply.
        problems += [f"{address}: {problem}" for problem in check_calls(kind, change.get("after") or {}, apis)]
        problems += [f"{address}: {problem}" for problem in check_lock(kind, change.get("after") or {}, change.get("after_unknown") or {})]
        if kind == "aws_iam_role":
            trust = (change.get("after") or {}).get("assume_role_policy")
            try:
                problems += [f"{address}: {problem}" for problem in (check_trust(trust, repository_id, owner) if trust else ())]
            except (ValueError, AttributeError, TypeError):
                problems.append(f"{address}: the trust policy cannot be read")
            if profiles and (change.get("after_unknown") or {}).get("assume_role_policy"):
                problems.append(f"{address}: the trust policy is only known after apply, so its trust anchor cannot be checked")
        if kind == "aws_rolesanywhere_profile":
            problems += [f"{address}: {arn} is no role of this root" for arn in listed((change.get("after") or {}).get("role_arns"))
                         if arn and arn not in roles]
        if actions == ["no-op"] and not change.get("importing"):
            continue
        if kind in REFUSED_TYPES:
            problems.append(f"{address}: {kind} {REFUSED_TYPES[kind]}")
        for parent, value in sorted(targets(kind, change)):
            # A runtime role has to name the ceiling, but only the pipeline's own policies are out of reach here.
            if parent in pipeline and pipeline[parent].fullmatch(re.split(r"[/:]", value)[-1]):
                problems.append(f"{address}: {value} belongs to the pipeline")
            if (parent, value) in owners:
                problems.append(f"{address}: {value} belongs to repository {owners[parent, value]}")
        after, unknown = change.get("after") or {}, change.get("after_unknown") or {}
        if kind == "aws_lambda_permission" and "create" in actions and after.get("principal") == ALEXA:
            if unknown.get("event_source_token"):
                problems.append(f"{address}: event_source_token is only known after apply, so the skill cannot be checked")
            elif not after.get("event_source_token"):
                problems.append(f"{address}: event_source_token must have the skill ID, or any Alexa skill could call the function")
        if {"create", "update"} & set(actions) and ("tags_all" in after or unknown.get("tags_all")):
            tags = after.get("tags_all") or {}
            if unknown.get("tags_all") is True:
                problems.append(f"{address}: the tags are only known after apply, so {TAG} cannot be checked")
            else:
                problems += [f"{address}: the tag {key} must be {value}" for key, value in ((TAG, own), (PREFIX_TAG, prefix))
                             if tags.get(key) != value]
            if kind == "aws_iam_role" and tags.get(APP_TAG) in apps:
                problems.append(f"{address}: {APP_TAG} {tags[APP_TAG]} belongs to repository {apps[tags[APP_TAG]]}")
    return list(dict.fromkeys(problems))


def registry(state, repository_id, project, commit, run):
    """What the repository owns, taken from its state. No attribute besides names leaves the state."""
    resources = []
    for item in state.get("resources", []):
        if item["mode"] != "managed":
            continue
        for instance in item["instances"]:
            values = instance.get("attributes") or {}
            address = ".".join(filter(None, (item.get("module"), item["type"], item["name"])))
            if "index_key" in instance:
                address += f"[{json.dumps(instance['index_key'])}]"
            entry = {"address": address, "type": item["type"], "id": values.get("id"), "arn": values.get("arn"),
                     "name": values.get(NAMES.get(item["type"], "")), "key": scoped(item["type"], values)}
            if item["type"] == "aws_iam_role":
                entry["app"] = (values.get("tags_all") or {}).get(APP_TAG)
            resources.append({k: v for k, v in entry.items() if v})
    return {"repository_id": repository_id, "project": project, "commit": commit, "run": run,
            "resources": sorted(resources, key=lambda r: r["address"])}


def aws(*arguments, service="s3api"):
    return subprocess.run(["aws", service, *arguments, "--output", "json"], capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)


def anchor_owner(arn, call=aws):
    """The repository in the tag of a trust anchor. The Apply role cannot change that tag."""
    done = call("list-tags-for-resource", "--resource-arn", arn, "--region", arn.split(":")[3], service="rolesanywhere")
    if done.returncode:
        return None
    return {item["key"]: item["value"] for item in json.loads(done.stdout or "{}").get("tags") or []}.get(TAG)


def buckets(state):
    for item in state.get("resources", []):
        if item["mode"] == "managed" and item["type"] == "aws_s3_bucket":
            yield from (values["bucket"] for values in (i.get("attributes") or {} for i in item["instances"]) if values.get("bucket"))


def reads_abac(root):
    """Whether the locked provider can tag a bucket with ABAC on. Before 6.23.0 it calls PutBucketTagging, which S3 then refuses."""
    path = root / ".terraform.lock.hcl"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    found = re.search(r'provider\s+"[^"]+/hashicorp/aws"\s*{\s*version\s*=\s*"(\d+)\.(\d+)\.', text)
    return bool(found) and (int(found[1]), int(found[2])) >= (6, 23)


def enforce_tags(state, root, call=aws):
    """Turn on ABAC in the buckets of the repository. S3 ignores the tag of the owner without it. Yields warnings, never fails."""
    names = sorted(set(buckets(state)))
    if names and not reads_abac(root):
        yield "IAM does not see who owns the buckets of this root: that needs the AWS provider 6.23 or newer in .terraform.lock.hcl"
        return
    for name in names:
        done = call("put-bucket-abac", "--bucket", name, "--abac-status", "Status=Enabled")
        if done.returncode:
            yield str(failure(f"turning on the tags of {name}", done))


def failure(action, done):
    return ValueError(f"{action} failed: " + " ".join(done.stderr.split())[:300])


def read_others(bucket, repository_id, call=aws):
    """Registries of the other repositories. A file that cannot be understood warns and claims nothing."""
    done = call("list-objects-v2", "--bucket", bucket, "--prefix", "repository_id:")
    if done.returncode:
        raise failure("reading the registries", done)
    found, warnings = {}, []
    for item in (json.loads(done.stdout or "{}") or {}).get("Contents") or []:
        match = re.fullmatch(r"repository_id:([1-9][0-9]*)\.resources\.json", item["Key"])
        if not match or match[1] == repository_id:
            continue
        with tempfile.NamedTemporaryFile() as body:
            done = call("get-object", "--bucket", bucket, "--key", item["Key"], body.name)
            if done.returncode:
                raise failure("reading a registry", done)
            try:
                data = json.loads(body.read())
                if not all(isinstance(r["type"], str) for r in data["resources"]):
                    raise ValueError
                found[match[1]] = data
            except (ValueError, KeyError, TypeError):
                warnings.append(f"the registry of repository {match[1]} is not valid and was ignored")
    return found, warnings


def read_own(bucket, repository_id, call=aws):
    """The registry that this repository wrote before, or an empty one."""
    with tempfile.NamedTemporaryFile() as body:
        done = call("get-object", "--bucket", bucket, "--key", registry_key(repository_id), body.name)
        if done.returncode and "NoSuchKey" not in done.stderr:
            raise failure("reading the registry of this repository", done)
        return {} if done.returncode else json.loads(body.read())


def write_registry(bucket, data, call=aws):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8") as body:
        json.dump(data, body, indent=2)
        body.flush()
        done = call("put-object", "--bucket", bucket, "--key", registry_key(data["repository_id"]), "--body", body.name,
                    "--content-type", "application/json")
    if done.returncode:
        raise failure("writing the registry", done)
