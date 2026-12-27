"""Upload, rollback and routing of a static site. No AWS and no network; the edge functions run in Node.js."""
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

from tools import control, site

ROOT = Path(__file__).resolve().parents[1]
MODULE, EXAMPLE = ROOT / "modules/static-site", ROOT / "examples/aws-static-site/infra"
CHUNKS = ["main-ABCD2345.js", "assets/logo.0123456789abcdef0123.png", "a.0123456789abcdef.css"]
PLAIN = ["favicon.ico", "report-20261227.png", "assets/i18n/pt.json", "main-ABCDEFG.js", "x-ABCD2345.pdf", "ABCD2345.js"]


def ok(value=None):
    return SimpleNamespace(returncode=0, stdout=json.dumps(value) if value else "", stderr="")


class Bucket:
    def __init__(self):
        self.objects, self.calls, self.archive = {}, [], b""

    def __call__(self, action, *arguments, service="s3api"):
        flags = dict(zip(arguments[::2], arguments[1::2])) if action != "get-object" else {}
        self.calls.append((action, flags))
        if action == "get-object":
            Path(arguments[-1]).write_bytes(self.archive)
            return ok()
        if action == "list-objects-v2":
            return ok({"Contents": [{"Key": key, "ETag": f'"{hashlib.md5(body).hexdigest()}"'} for key, (body, _) in self.objects.items()]})
        if action == "head-object":
            return ok({"ChecksumSHA256": digest(self.objects[flags["--key"]][0])})
        if action == "delete-objects":
            for item in json.loads(Path(flags["--delete"].removeprefix("file://")).read_text())["Objects"]:
                del self.objects[item["Key"]]
            return ok()
        if flags["--key"] in self.objects:
            return SimpleNamespace(returncode=254, stdout="", stderr="An error occurred (PreconditionFailed)")
        self.objects[flags["--key"]] = (Path(flags["--body"]).read_bytes(), flags)
        return ok()


def digest(content):
    return base64.b64encode(hashlib.sha256(content).digest()).decode()


def pack(files):
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return body.getvalue()


def receipt(content, version="v1"):
    return {"bucket": "artifacts", "key": "k", "version_id": version, "sha256_base64": digest(content)}


class SiteTests(unittest.TestCase):
    def setUp(self):
        self.bucket = Bucket()

    def deploy(self, files, needed=("index.html",)):
        self.bucket.archive = pack(files)
        current = receipt(self.bucket.archive)
        with tempfile.TemporaryDirectory() as folder:
            unpacked = site.unpack(current, folder, needed, self.bucket)
            return site.release(current), site.upload(unpacked, "fx-web", site.release(current), "20", self.bucket)

    def test_versions_live_side_by_side(self):
        one, count = self.deploy({"index.html": "1", "main-ABCD2345.js": "a", "favicon.ico": "i"})
        self.assertEqual(count, 3)
        two, count = self.deploy({"index.html": "2", "main-WXYZ6789.js": "b", "favicon.ico": "i"})
        self.assertEqual(set(self.bucket.objects), {f"releases/{one}/index.html", f"releases/{one}/favicon.ico", f"releases/{two}/index.html",
                                                    f"releases/{two}/favicon.ico", "shared/main-ABCD2345.js", "shared/main-WXYZ6789.js"})
        page, script = self.bucket.objects[f"releases/{two}/index.html"][1], self.bucket.objects["shared/main-WXYZ6789.js"][1]
        self.assertEqual((page["--content-type"], page["--cache-control"]), ("text/html; charset=utf-8", site.REVALIDATE))
        self.assertEqual((script["--content-type"], script["--cache-control"]), ("text/javascript; charset=utf-8", site.FOREVER))
        # The Apply role may only create objects with this tag.
        self.assertEqual({flags["--tagging"] for _, flags in self.bucket.objects.values()}, {"flowaxis%3Arepo=repository_id%3A20"})
        self.assertEqual({flags["--if-none-match"] for _, flags in self.bucket.objects.values()}, {"*"})

    def test_a_repeated_deploy_uploads_nothing(self):
        files = {"index.html": "1", "main-ABCD2345.js": "a"}
        self.deploy(files)
        self.bucket.calls.clear()
        self.assertEqual(self.deploy(files)[1], 0)
        self.assertEqual([action for action, _ in self.bucket.calls], ["get-object", "list-objects-v2"])

    def test_the_same_hash_with_other_content_fails(self):
        self.deploy({"index.html": "1", "main-ABCD2345.js": "a"})
        with self.assertRaisesRegex(ValueError, "other content"):
            self.deploy({"index.html": "1", "main-ABCD2345.js": "changed"})
        self.assertEqual(self.bucket.objects["shared/main-ABCD2345.js"][0], b"a")

    def test_a_race_with_the_same_content_is_no_failure(self):
        self.deploy({"index.html": "1"})
        listing = self.bucket

        def stale(action, *arguments, **more):
            return ok() if action == "list-objects-v2" else listing(action, *arguments, **more)
        with tempfile.TemporaryDirectory() as folder:
            files = site.unpack(receipt(self.bucket.archive), folder, (), self.bucket)
            self.assertEqual(site.upload(files, "fx-web", site.release(receipt(self.bucket.archive)), "20", stale), 0)

    def test_a_bad_zip_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no legal/terms/index.html"):
            self.deploy({"index.html": "1"}, ("index.html", "legal/terms/index.html"))
        for name in ("../index.html", "/index.html", ".env", "a/.git/x"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "file name"):
                self.deploy({"index.html": "1", name: "x"})
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(ValueError, "digest"):
            site.unpack(receipt(b"other"), folder, (), self.bucket)
        self.assertEqual(self.bucket.objects, {})

    def test_the_plan_must_describe_the_site(self):
        current = receipt(b"zip")
        value = {"bucket": "fx-web", "release": site.release(current), "artifact": current, "files": ["index.html"]}

        def shown(output, actions=("no-op",), kind="aws_s3_bucket"):
            return {"planned_values": {"outputs": {"site": {"value": output}} if output else {}},
                    "resource_changes": [{"type": kind, "mode": "managed", "change": {"actions": list(actions), "after": {"bucket": "fx-web"}}}]}
        self.assertEqual(site.planned(shown(value), current), (value, False))
        self.assertTrue(site.planned(shown(value, ("create",)), current)[1])
        self.assertTrue(site.planned(shown(value, ("delete", "create")), current)[1])
        for output, kind, message in ((None, "aws_s3_bucket", "needs the output"), ({**value, "bucket": None}, "aws_s3_bucket", "needs the output"),
                                      ({**value, "release": "old"}, "aws_s3_bucket", "does not use the artifact"),
                                      (value, "aws_s3_object", "not a resource of this root")):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                site.planned(shown(output, kind=kind), current)

    def test_only_the_own_bucket_is_emptied(self):
        self.deploy({"index.html": "1", "main-ABCD2345.js": "a"})
        state = {"outputs": {"site": {"value": {"bucket": "fx-web"}}}, "resources": []}
        self.assertEqual(site.empty(state, self.bucket), 0)
        self.assertEqual(site.empty({}, self.bucket), 0)
        state["resources"] = [{"mode": "managed", "type": "aws_s3_bucket", "instances": [{"attributes": {"bucket": "fx-web"}}]}]
        self.assertEqual(site.empty(state, self.bucket), 2)
        self.assertEqual(self.bucket.objects, {})

    def test_rollback_goes_back_and_forth(self):
        def state(current):
            return {"outputs": {"site": {"value": {"artifact": current}}}}
        one, two = receipt(b"1"), receipt(b"2")
        registry = {"site": site.history(state(one), {})}
        with self.assertRaisesRegex(ValueError, "no previous version"):
            site.previous(registry, "artifacts")
        registry = {"site": site.history(state(two), registry)}
        self.assertEqual(site.previous(registry, "artifacts"), one)
        self.assertEqual(site.history(state(two), registry), registry["site"])  # the terraform action keeps it
        registry = {"site": site.history(state(one), registry)}
        self.assertEqual(site.previous(registry, "artifacts"), two)
        self.assertIsNone(site.history({}, registry))
        with self.assertRaisesRegex(ValueError, "artifact bucket"):
            site.previous(registry, "other")

    def test_access_control_of_the_prefix(self):
        def call(*arguments, service):
            self.assertEqual((arguments, service), (("list-origin-access-controls",), "cloudfront"))
            return ok({"OriginAccessControlList": {"Items": [{"Id": "E0", "Name": "gx-site"}, {"Id": "E1", "Name": "fx-site"}]}})
        self.assertEqual(site.access_control("fx", call), "E1")
        with self.assertRaisesRegex(ValueError, "bootstrap v8.4"):
            site.access_control("hx", call)
        with self.assertRaisesRegex(ValueError, "bootstrap v8.4"):
            site.access_control("fx", lambda *a, **k: ok())

    def test_own_registry(self):
        self.assertEqual(control.read_own("b", "20", lambda *a: SimpleNamespace(returncode=254, stderr="(NoSuchKey)")), {})
        with self.assertRaisesRegex(ValueError, "AccessDenied"):
            control.read_own("b", "20", lambda *a: SimpleNamespace(returncode=254, stderr="(AccessDenied)"))


@unittest.skipUnless(shutil.which("node"), "needs Node.js")
class EdgeTests(unittest.TestCase):
    def render(self, path, values):
        code = path.read_text(encoding="utf-8")
        for key, value in values.items():
            code = code.replace("${jsonencode(%s)}" % key, json.dumps(value)).replace("${%s}" % key, str(value))
        self.assertNotIn("${", code)
        return code

    def run_code(self, code, events):
        code += f"\nconsole.log(JSON.stringify({json.dumps(events)}.map(handler)));"
        return json.loads(subprocess.run(["node", "-"], input=code, capture_output=True, text=True, check=True).stdout)

    def router(self, handler="handler", redirects=None):
        return self.render(MODULE / "router.js.tftpl", {"handler": handler, "release": "R", "pages": ["/legal/terms"],
                                                        "fallback": "index.csr.html", "redirects": redirects or {}})

    def guarded(self, prelude, code):
        return self.render(MODULE / "prelude.js.tftpl", {"code": prelude}) + code

    def route(self, *addresses, redirects=None):
        found = self.run_code(self.router(redirects=redirects), [{"request": {"uri": uri}} for uri in addresses])
        return [item["uri"] if "uri" in item else (item["statusCode"], item["headers"]["location"]["value"]) for item in found]

    def test_the_router_and_the_upload_agree(self):
        names = CHUNKS + PLAIN
        self.assertEqual(self.route(*(f"/{name}" for name in names)), [f"/{site.place(name, 'R')[0]}" for name in names])
        self.assertEqual([site.place(name, "R")[0].split("/")[0] for name in names], ["shared"] * len(CHUNKS) + ["releases"] * len(PLAIN))

    def test_pages_and_routes(self):
        self.assertEqual(self.route("/", "/painel/pedidos/12", "/legal/terms", "/legal/terms/", "/legal/other", "/index.csr.html", "/.well-known/x"),
                         [f"/releases/R/{name}" for name in ("index.csr.html", "index.csr.html", "legal/terms/index.html", "legal/terms/index.html",
                                                             "index.csr.html", "index.csr.html", ".well-known/x")])

    def test_headers_keep_the_others(self):
        code = self.render(MODULE / "headers.js.tftpl", {"headers": {"x-frame-options": "DENY"}})
        found = self.run_code(code, [{"response": {"headers": {"etag": {"value": "1"}}}}])
        self.assertEqual(found, [{"headers": {"etag": {"value": "1"}, "x-frame-options": {"value": "DENY"}}}])

    def test_redirects(self):
        moved = {"/old": "/legal/terms", "/shop/old.html": "https://shop.example.com/?from=old", "/main-ABCD2345.js": "/new.js"}
        self.assertEqual(self.route("/old", "/old/", "/shop/old.html", "/main-ABCD2345.js", "/older", "/constructor", redirects=moved),
                         [(301, "/legal/terms"), (301, "/legal/terms"), (301, "https://shop.example.com/?from=old"), (301, "/new.js"),
                          "/releases/R/index.csr.html", "/releases/R/index.csr.html"])

    def test_the_prelude_runs_before_the_router_and_the_api(self):
        prelude = "if (event.request.uri === '/no') return { statusCode: 403 };\nif (event.request.uri === '/go') return event.request;\n// end"
        events = [{"request": {"uri": uri}} for uri in ("/no", "/go", "/old", "/legal/terms")]
        site_code = self.guarded(prelude, self.router("route", {"/no": "/x", "/old": "/x"}))
        blocked, continued, moved, page = self.run_code(site_code, events)
        self.assertEqual(blocked, {"statusCode": 403})
        self.assertEqual(continued["uri"], "/releases/R/index.csr.html")  # returning the request does not skip the router
        self.assertEqual(moved["statusCode"], 301)
        self.assertEqual(page["uri"], "/releases/R/legal/terms/index.html")
        api_code = self.guarded(prelude, self.render(MODULE / "api.js", {}))
        self.assertEqual(self.run_code(api_code, events), [{"statusCode": 403}, *({"uri": uri} for uri in ("/go", "/old", "/legal/terms"))])

    def test_the_gate_of_the_example(self):
        prelude = self.render(EXAMPLE / "gate.js.tftpl", {"sha256": hashlib.sha256(b"token").hexdigest()})
        code = self.guarded(prelude, self.render(MODULE / "api.js", {}))

        def ask(query=None, cookie=None):
            values = [{"access": {"value": value}} if value else {} for value in (query, cookie)]
            return self.run_code(code, [{"request": {"uri": "/api", "querystring": values[0], "cookies": values[1]}}])[0]
        self.assertEqual([ask()["statusCode"], ask(cookie="other")["statusCode"], ask(query="other")["statusCode"]], [403] * 3)
        entered = ask(query="token")
        self.assertEqual((entered["statusCode"], entered["headers"]["location"]["value"], entered["cookies"]["access"]["value"]), (302, "/", "token"))
        self.assertRegex(entered["cookies"]["access"]["attributes"], "Secure; HttpOnly")
        self.assertEqual(ask(cookie="token"), {"uri": "/api", "querystring": {}, "cookies": {}})  # the API does not see the token

    def test_without_a_prelude_the_router_is_the_handler(self):
        self.assertEqual(re.findall(r"^function (\w+)", self.router(), re.M), ["handler"])


if __name__ == "__main__":
    unittest.main()
