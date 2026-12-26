"""Ownership rules that every plan has to pass before anything changes.

The rules live in the FlowAxis workflow, so a consumer cannot leave them out. They protect against
mistakes and collisions between repositories. They are not the last line: code of the root runs with
the credentials of the job, so the IAM policies of the central roles repeat the rules that matter.
"""
import json
import re
import subprocess
import tempfile

TAG = "flowaxis:repo"
APP_TAG = "flowaxis:app"  # on a runtime role, the runtime ceiling opens the resources with this name
HOSTS = ("registry.opentofu.org", "registry.terraform.io")
# Providers that start programs, read local files or call other hosts would escape these rules.
PROVIDERS = frozenset(f"{host}/hashicorp/{name}" for host in HOSTS for name in ("aws", "archive", "random"))
REFUSED_TYPES = ("aws_iam_openid_connect_provider",)
ALEXA = "alexa-connectedhome.amazon.com"  # IAM has no condition for the skill ID when a permission is added
# Attribute with the name that is unique in the account, for each type that has one.
NAMES = {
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


def targets(kind, change):
    """(type, value) for the resource itself and for the resources that it changes or uses."""
    found = set()
    for values in (change.get("before") or {}, change.get("after") or {}):
        found |= {(kind, values.get(key)) for key in ("id", "arn", NAMES.get(kind, "id"))}
        found |= {(parent, values.get(key)) for key, parent in REFERENCES.items()}
    found.add((kind, (change.get("importing") or {}).get("id")))
    return {(parent, value) for parent, value in found if isinstance(value, str) and value}


def check_plan(shown, prefix, repository_id, others):
    """Refuse a plan that reaches outside of its repository. others maps repository IDs to registries."""
    problems = [f"{address}: provisioners are not allowed" for address in
                provisioners(shown.get("configuration", {}).get("root_module", {}))]
    owners, apps = {}, {}
    for owner, registry in others.items():
        for item in registry["resources"]:
            for key in ("id", "arn", "name"):
                if item.get(key):
                    owners[item["type"], item[key]] = owner
            if item.get("app"):
                apps[item["app"]] = owner
    pipeline, own = protected(prefix), subject(repository_id)
    for item in shown.get("resource_changes", []):
        address, kind, change = item["address"], item["type"], item["change"]
        actions = change["actions"]
        if actions == ["read"] or (actions == ["no-op"] and not change.get("importing")):
            continue
        if kind in REFUSED_TYPES:
            problems.append(f"{address}: {kind} belongs to the access stack")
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
            elif tags.get(TAG) != own:
                problems.append(f"{address}: the tag {TAG} must be {own}")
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
                     "name": values.get(NAMES.get(item["type"], ""))}
            if item["type"] == "aws_iam_role":
                entry["app"] = (values.get("tags_all") or {}).get(APP_TAG)
            resources.append({k: v for k, v in entry.items() if v})
    return {"repository_id": repository_id, "project": project, "commit": commit, "run": run,
            "resources": sorted(resources, key=lambda r: r["address"])}


def aws(*arguments):
    return subprocess.run(["aws", "s3api", *arguments, "--output", "json"], capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)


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


def write_registry(bucket, data, call=aws):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8") as body:
        json.dump(data, body, indent=2)
        body.flush()
        done = call("put-object", "--bucket", bucket, "--key", registry_key(data["repository_id"]), "--body", body.name,
                    "--content-type", "application/json")
    if done.returncode:
        raise failure("writing the registry", done)
