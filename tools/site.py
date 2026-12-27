"""Move the files of a published static site from its ZIP to the bucket of the site.

Each version has its own directory, releases/<release>/, and is complete before the edge function of the static-site
module points to it. Files with a hash in their name go to shared/ once for all versions, so a page that
was opened before a switch still finds them. Nothing is ever overwritten.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tempfile
import urllib.parse
import zipfile

from tools import control

SEGMENT = r"[A-Za-z0-9_~@-][A-Za-z0-9._~@-]*"
NAME = re.compile(rf"(?:\.well-known/)?{SEGMENT}(?:/{SEGMENT})*")  # the same as in runtime-node and cloud-aws
MAX_FILES, MAX_BYTES = 5000, 250 * 1024 ** 2
# The same rule as in modules/static-site/router.js.tftpl.
HASHED = re.compile(r"[.-]([A-Z0-9]{8}|[0-9a-f]{16,20})\.(avif|css|gif|jpeg|jpg|js|mjs|otf|png|svg|ttf|wasm|webp|woff|woff2)")
FOREVER = "public, max-age=31536000, immutable"
REVALIDATE = "public, max-age=0, s-maxage=31536000, must-revalidate"  # the address at the edge has the release
TYPES = {
    "avif": "image/avif", "css": "text/css; charset=utf-8", "gif": "image/gif", "html": "text/html; charset=utf-8",
    "ico": "image/x-icon", "jpeg": "image/jpeg", "jpg": "image/jpeg", "js": "text/javascript; charset=utf-8",
    "json": "application/json", "map": "application/json", "mjs": "text/javascript; charset=utf-8", "mp4": "video/mp4",
    "otf": "font/otf", "pdf": "application/pdf", "png": "image/png", "svg": "image/svg+xml", "ttf": "font/ttf",
    "txt": "text/plain; charset=utf-8", "wasm": "application/wasm", "webmanifest": "application/manifest+json",
    "webm": "video/webm", "webp": "image/webp", "woff": "font/woff", "woff2": "font/woff2", "xml": "application/xml",
}


def release(receipt):
    return receipt["sha256_base64"].rstrip("=").replace("+", "-").replace("/", "_")


def place(name, version):
    """The key of a file and how long a browser may keep it."""
    found = HASHED.search(name)
    if found and found.end() == len(name) and re.search("[A-Za-z]", found[1]):
        return f"shared/{name}", FOREVER
    return f"releases/{version}/{name}", REVALIDATE


def access_control(prefix, call=control.aws):
    """ID of the origin access control that the access stack creates for the prefix."""
    done = call("list-origin-access-controls", service="cloudfront")
    if done.returncode:
        raise control.failure("reading the origin access controls", done)
    for item in (json.loads(done.stdout or "{}").get("OriginAccessControlList") or {}).get("Items") or []:
        if item["Name"] == f"{prefix}-site":
            return item["Id"]
    raise ValueError(f"there is no origin access control {prefix}-site: update the {prefix}-access stack to bootstrap v8.4 or newer")


def output(state):
    """The output site of the last apply that worked, or an empty one."""
    value = ((state.get("outputs") or {}).get("site") or {}).get("value")
    return value if isinstance(value, dict) else {}


def planned(shown, receipt):
    """Check the output site of a plan. Return it with whether its bucket is still to be created."""
    value = ((shown.get("planned_values", {}).get("outputs") or {}).get("site") or {}).get("value")
    if not isinstance(value, dict) or not all(value.get(key) for key in ("bucket", "release", "artifact", "files")):
        raise ValueError('a static site needs the output "site" with bucket, release, artifact and files, as in modules/static-site')
    if value["artifact"] != receipt or value["release"] != release(receipt):
        raise ValueError('the output "site" does not use the artifact of this run')
    own = [item["change"]["actions"] for item in shown.get("resource_changes", []) if item["type"] == "aws_s3_bucket"
           and item.get("mode") != "data" and (item["change"].get("after") or {}).get("bucket") == value["bucket"]]
    if not own:
        raise ValueError(f"the bucket {value['bucket']} of the site is not a resource of this root")
    return value, "create" in own[0]


def unpack(receipt, folder, needed, call=control.aws):
    """Download the ZIP of the receipt, check it and return the directory with its files."""
    path, files = Path(folder) / "site.zip", Path(folder) / "site"
    done = call("get-object", "--bucket", receipt["bucket"], "--key", receipt["key"], "--version-id", receipt["version_id"], str(path))
    if done.returncode:
        raise control.failure("reading the published ZIP", done)
    if base64.b64encode(hashlib.sha256(path.read_bytes()).digest()).decode() != receipt["sha256_base64"]:
        raise ValueError("the published ZIP does not have the digest of the receipt")
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = [item.filename for item in entries]
        if len(names) > MAX_FILES or sum(item.file_size for item in entries) > MAX_BYTES:
            raise ValueError("the site is too large")
        if len(set(names)) != len(names) or not all(NAME.fullmatch(name) for name in names):
            raise ValueError("the ZIP has a repeated or invalid file name")
        missing = sorted(set(needed) - set(names))
        if missing:
            raise ValueError("the build has no " + ", ".join(missing))
        archive.extractall(files)
    return files


def listing(bucket, call=control.aws):
    done = call("list-objects-v2", "--bucket", bucket)
    if done.returncode:
        raise control.failure("listing the files of the site", done)
    return {item["Key"]: item["ETag"].strip('"') for item in (json.loads(done.stdout or "{}") or {}).get("Contents") or []}


def upload(files, bucket, version, repository_id, call=control.aws, workers=16):
    """Create the files that are missing. Return how many."""
    present = listing(bucket, call)
    tag = urllib.parse.urlencode({control.TAG: control.subject(repository_id)})

    def put(path):
        name = path.relative_to(files).as_posix()
        key, cache = place(name, version)
        content = path.read_bytes()
        # The ETag is the MD5 with the default encryption. Any other one only costs the call below.
        if present.get(key) == hashlib.md5(content, usedforsecurity=False).hexdigest():
            return 0
        digest = base64.b64encode(hashlib.sha256(content).digest()).decode()
        kind = TYPES.get(PurePosixPath(name).suffix[1:].lower(), "application/octet-stream")
        done = call("put-object", "--bucket", bucket, "--key", key, "--body", str(path), "--content-type", kind, "--cache-control", cache,
                    "--tagging", tag, "--checksum-sha256", digest, "--if-none-match", "*")
        if not done.returncode:
            return 1
        if "PreconditionFailed" not in done.stderr:
            raise control.failure(f"uploading {name}", done)
        found = call("head-object", "--bucket", bucket, "--key", key, "--checksum-mode", "ENABLED")
        if found.returncode:
            raise control.failure(f"reading {name}", found)
        if json.loads(found.stdout).get("ChecksumSHA256") != digest:
            raise ValueError(f"{name} already exists with other content: the hash in the name must change with the content")
        return 0

    paths = sorted(path for path in files.rglob("*") if path.is_file())
    with ThreadPoolExecutor(workers) as pool:
        return sum(pool.map(put, paths))


def empty(state, call=control.aws):
    """Delete the files of the site, because S3 only deletes an empty bucket."""
    bucket = output(state).get("bucket")
    if bucket not in set(control.buckets(state)):
        return 0
    keys = sorted(listing(bucket, call))
    for start in range(0, len(keys), 1000):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8") as body:
            json.dump({"Objects": [{"Key": key} for key in keys[start:start + 1000]], "Quiet": True}, body)
            body.flush()
            done = call("delete-objects", "--bucket", bucket, "--delete", f"file://{body.name}")
        if done.returncode:
            raise control.failure("emptying the bucket of the site", done)
        errors = (json.loads(done.stdout or "{}") or {}).get("Errors")
        if errors:
            raise ValueError(f"{len(errors)} files of the site were not deleted: {errors[0].get('Code')}")
    return len(keys)


def history(state, before):
    """The live version and the one before it, for the registry. A second rollback returns to the newer one."""
    current, known = output(state).get("artifact"), before.get("site") or {}
    if not current:
        return None
    previous = known.get("previous") if known.get("current") == current else known.get("current")
    return {"current": current, "previous": previous} if previous else {"current": current}


def previous(registry, bucket):
    receipt = (registry.get("site") or {}).get("previous")
    if not receipt:
        raise ValueError("there is no previous version to return to")
    if receipt.get("bucket") != bucket:
        raise ValueError("the previous version is not in the artifact bucket")
    return receipt
