import contextlib
import hashlib
import http.client
import io
import json
import shutil
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

CLONE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLONE / "scripts"))

import update_index as ui


def valid_entry(**overrides):
    entry = {
        "id": "demo",
        "name": "Demo",
        "version": "1.0.0",
        "description": "",
        "api": 1,
        "adult": False,
        "category": "video",
        "kind": "video",
        "repo": "zhao-zg/demo",
        "tag": "v1.0.0",
        "sha256": {"manifest.json": "a" * 64, "main.js": "b" * 64},
    }
    entry.update(overrides)
    return entry


class FakeResponse:
    def __init__(self, payload=b"data"):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.payload


class DownloadTests(unittest.TestCase):
    def test_missing_file_returns_none(self):
        error = urllib.error.HTTPError("https://example.com", 404, "Not Found", None, io.BytesIO(b""))
        with mock.patch.object(ui.urllib.request, "urlopen", side_effect=error):
            self.assertIsNone(ui.download("https://example.com", sleep=lambda _: None))

    def test_retries_transient_network_errors(self):
        sleeps = []
        failures = [
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            TimeoutError("timed out"),
        ]

        def fake_urlopen(*args, **kwargs):
            if failures:
                raise failures.pop(0)
            return FakeResponse(b"payload")

        with mock.patch.object(ui.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertEqual(ui.download("https://example.com", sleep=sleeps.append), b"payload")
        self.assertEqual(sleeps, [1, 2])

    def test_server_error_is_retried(self):
        responses = [urllib.error.HTTPError("https://example.com", 502, "Bad Gateway", None, io.BytesIO(b""))]

        def fake_urlopen(*args, **kwargs):
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        responses.append(FakeResponse(b"ok"))
        with mock.patch.object(ui.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertEqual(ui.download("https://example.com", sleep=lambda _: None), b"ok")

    def test_gives_up_after_retries(self):
        with mock.patch.object(
            ui.urllib.request, "urlopen", side_effect=http.client.RemoteDisconnected("closed")
        ) as urlopen:
            with self.assertRaisesRegex(ui.DownloadError, "已重试 3 次"):
                ui.download("https://example.com", sleep=lambda _: None)
        self.assertEqual(urlopen.call_count, 3)

    def test_non_retryable_http_error_raises(self):
        error = urllib.error.HTTPError("https://example.com", 403, "Forbidden", None, io.BytesIO(b""))
        with mock.patch.object(ui.urllib.request, "urlopen", side_effect=error) as urlopen:
            with self.assertRaises(urllib.error.HTTPError):
                ui.download("https://example.com", sleep=lambda _: None)
        self.assertEqual(urlopen.call_count, 1)


class CategoryTests(unittest.TestCase):
    def test_manifest_only_category(self):
        manifest = {"id": "demo", "category": "comic"}
        self.assertEqual(ui.resolve_category(manifest, {}, "zhao-zg/index/demo"), "comic")

    def test_mapping_only_category(self):
        manifest = {"id": "demo"}
        self.assertEqual(ui.resolve_category(manifest, {"demo": "novel"}, "zhao-zg/index/demo"), "novel")

    def test_mapping_keyed_by_manifest_id_not_repo(self):
        manifest = {"id": "demo"}
        categories = {"zhao-zg/index/demo": "anime", "demo": "drama", "other": "video"}
        self.assertEqual(ui.resolve_category(manifest, categories), "drama")

    def test_both_matching_category(self):
        manifest = {"id": "demo", "category": "drama"}
        self.assertEqual(ui.resolve_category(manifest, {"demo": "drama"}), "drama")

    def test_both_conflicting_category_errors(self):
        manifest = {"id": "demo", "category": "drama"}
        with self.assertRaisesRegex(ui.RegistryError, "冲突"):
            ui.resolve_category(manifest, {"demo": "video"})

    def test_missing_category_errors(self):
        with self.assertRaisesRegex(ui.RegistryError, "缺少 category"):
            ui.resolve_category({"id": "demo"}, {}, "zhao-zg/index/demo")

    def test_invalid_declared_category_errors(self):
        for bad in ("short", "", 7, ["video"]):
            with self.subTest(category=bad):
                manifest = {"id": "demo", "category": bad}
                with self.assertRaisesRegex(ui.RegistryError, "非法"):
                    ui.resolve_category(manifest, {})

    def test_invalid_mapping_category_errors(self):
        for bad in ("short", "", None, 3):
            with self.subTest(category=bad):
                with self.assertRaisesRegex(ui.RegistryError, "非法"):
                    ui.resolve_category({"id": "demo"}, {"demo": bad})

    def test_all_categories_valid(self):
        self.assertEqual(
            ui.CATEGORIES,
            ("drama", "video", "anime", "comic", "gallery", "novel", "live", "audio", "service", "other"),
        )
        for category in ui.CATEGORIES:
            with self.subTest(category=category):
                self.assertEqual(ui.resolve_category({"id": "demo", "category": category}, {}), category)


class KindTests(unittest.TestCase):
    def test_derived_kind_cases(self):
        cases = [
            ({}, "video"),
            ({"comic": True}, "comic"),
            ({"novel": True}, "novel"),
            ({"comic": True, "novel": True}, "mixed"),
            ({"comic": True, "novel": False}, "comic"),
            ({"comic": False, "novel": True}, "novel"),
            ({"capabilities": ["comic", "novel"]}, "mixed"),
            ({"capabilities": ["search", "comic", "novel"]}, "mixed"),
            ({"capabilities": ["comic"]}, "video"),
            ({"capabilities": ["novel"]}, "video"),
            ({"capabilities": ["other"]}, "video"),
            ({"comic": True, "capabilities": ["comic", "novel"]}, "mixed"),
            ({"novel": True, "capabilities": ["comic", "novel"]}, "mixed"),
            ({"comic": True, "capabilities": ["comic"]}, "comic"),
            ({"comic": True, "capabilities": ["novel"]}, "comic"),
            ({"comic": "true", "novel": 1}, "video"),
            ({"capabilities": "comic novel"}, "video"),
            ({"capabilities": ["comic", 1, "novel"]}, "mixed"),
        ]
        for manifest, expected in cases:
            with self.subTest(manifest=manifest):
                self.assertEqual(ui.derive_kind(manifest), expected)

    def test_hand_written_kind_is_ignored(self):
        self.assertEqual(ui.derive_kind({"kind": "novel"}), "video")
        self.assertEqual(ui.derive_kind({"kind": "novel", "comic": True}), "comic")
        self.assertEqual(ui.derive_kind({"kind": "video", "comic": True, "novel": True}), "mixed")


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="index-registry-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write(self, content):
        path = self.tmp / "modules.json"
        if isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        return path

    def test_old_list_format_compatible(self):
        path = self.write(["zhao-zg/a", "zhao-zg/b"])
        repos, categories = ui.load_registry(path)
        self.assertEqual(repos, ["zhao-zg/a", "zhao-zg/b"])
        self.assertEqual(categories, {})

    def test_registry_object_format(self):
        path = self.write({"repos": ["zhao-zg/a"], "categories": {"a": "anime"}})
        self.assertEqual(ui.load_registry(path), (["zhao-zg/a"], {"a": "anime"}))

    def test_registry_object_without_categories(self):
        path = self.write({"repos": ["zhao-zg/a"]})
        self.assertEqual(ui.load_registry(path), (["zhao-zg/a"], {}))

    def test_invalid_registry_shapes(self):
        bad_files = [
            "{",
            '"text"',
            {"repos": "zhao-zg/a"},
            {"repos": ["zhao-zg/a", ""]},
            {"repos": [1]},
            {"repos": ["zhao-zg/a", "zhao-zg/a"]},
            {"repos": [], "categories": []},
            {"repos": [], "categories": {"": "video"}},
            {"repos": [], "categories": {"a": "manga"}},
            {"repos": [], "categories": {"a": None}},
        ]
        for content in bad_files:
            path = self.write(content)
            with self.subTest(content=content):
                with self.assertRaises(ui.RegistryError):
                    ui.load_registry(path)


class EntryTests(unittest.TestCase):
    def manifest(self, **overrides):
        data = {
            "id": "demo",
            "name": "Demo",
            "version": "1.2.3",
            "description": "示例",
            "api": 2,
            "adult": True,
        }
        data.update(overrides)
        return data

    def files(self, manifest):
        return {"manifest.json": json.dumps(manifest, ensure_ascii=False).encode(), "main.js": b"// main"}

    def test_entry_for_adds_category_kind_and_keeps_existing_fields(self):
        manifest = self.manifest(category="comic", comic=True, capabilities=["search", "comic"], kind="novel")
        files = self.files(manifest)
        entry = ui.entry_for("zhao-zg/pack", "v1.2.3", files, "demo", {})
        self.assertEqual(entry["id"], "demo")
        self.assertEqual(entry["name"], "Demo")
        self.assertEqual(entry["version"], "1.2.3")
        self.assertEqual(entry["description"], "示例")
        self.assertEqual(entry["api"], 2)
        self.assertIs(entry["adult"], True)
        self.assertEqual(entry["category"], "comic")
        self.assertEqual(entry["kind"], "comic")
        self.assertEqual(entry["repo"], "zhao-zg/pack")
        self.assertEqual(entry["tag"], "v1.2.3")
        self.assertEqual(entry["path"], "demo")
        self.assertEqual(
            entry["sha256"],
            {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        )

    def test_entry_for_mapping_only_category(self):
        manifest = self.manifest(comic=True, novel=True)
        entry = ui.entry_for("zhao-zg/demo", "v1.2.3", self.files(manifest), "", {"demo": "anime"})
        self.assertEqual(entry["category"], "anime")
        self.assertEqual(entry["kind"], "mixed")
        self.assertNotIn("path", entry)

    def test_entry_for_rejects_invalid_manifest(self):
        with self.assertRaisesRegex(ui.RegistryError, "无法解析"):
            ui.entry_for("zhao-zg/demo", "v1.0.0", {"manifest.json": b"{", "main.js": b""}, "", {})
        with self.assertRaisesRegex(ui.RegistryError, "须为对象"):
            ui.entry_for("zhao-zg/demo", "v1.0.0", {"manifest.json": b"[]", "main.js": b""}, "", {})
        for field in ("id", "name", "version", "api", "adult"):
            with self.subTest(missing=field):
                manifest = self.manifest()
                manifest.pop(field)
                with self.assertRaisesRegex(ui.RegistryError, "缺少字段"):
                    ui.entry_for("zhao-zg/demo", "v1.0.0", self.files(manifest), "", {})
        with self.assertRaisesRegex(ui.RegistryError, "缺少 category"):
            ui.entry_for("zhao-zg/demo", "v1.0.0", self.files(self.manifest()), "", {})
        with self.assertRaisesRegex(ui.RegistryError, "非法"):
            ui.entry_for("zhao-zg/demo", "v1.0.0", self.files(self.manifest(category="manga")), "", {})

    def test_refresh_entry_preserves_sha_tag_and_updates_category_kind(self):
        manifest = self.manifest(category="anime", comic=True)
        files = self.files(manifest)
        previous = valid_entry(
            repo="zhao-zg/demo",
            tag="v1.2.3",
            version="1.2.3",
            category="video",
            kind="video",
            sha256={name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        )
        before = json.loads(json.dumps(previous))
        updated = ui.refresh_entry(previous, manifest, {})
        self.assertEqual(updated["category"], "anime")
        self.assertEqual(updated["kind"], "comic")
        self.assertEqual(updated["sha256"], before["sha256"])
        self.assertEqual(updated["tag"], before["tag"])
        self.assertEqual(updated["version"], before["version"])
        self.assertEqual(updated["repo"], before["repo"])
        self.assertEqual(previous, before)


class RequirementsTests(unittest.TestCase):
    def manifest(self, **overrides):
        data = {"id": "demo", "name": "Demo", "version": "1.2.3", "api": 2, "adult": False, "category": "video"}
        data.update(overrides)
        return data

    def files(self, manifest):
        return {"manifest.json": json.dumps(manifest, ensure_ascii=False).encode(), "main.js": b"// main"}

    def test_derive_defaults_empty(self):
        self.assertEqual(ui.derive_requirements({}), [])
        self.assertEqual(ui.derive_requirements({"auth": {}, "settings": []}), [])
        self.assertEqual(ui.derive_requirements({"auth": {"url": "  "}, "settings": {}}), [])
        self.assertEqual(ui.derive_requirements({"auth": "https://x", "settings": {}}), [])
        self.assertEqual(ui.derive_requirements({"settings": {}}), [])
        self.assertEqual(ui.derive_requirements({"settings": "x"}), [])

    def test_derive_login_and_settings(self):
        self.assertEqual(ui.derive_requirements({"auth": {"url": "https://x/login"}}), ["login"])
        self.assertEqual(ui.derive_requirements({"settings": [{"id": "baseUrl"}]}), ["settings"])
        self.assertEqual(ui.derive_requirements({"settings": {"baseUrl": "https://x"}}), ["settings"])
        self.assertEqual(ui.derive_requirements({"settings": {"baseUrl": {"default": "https://x"}}}), ["settings"])
        both = {"auth": {"url": "https://x/login"}, "settings": [{"id": "baseUrl"}]}
        self.assertEqual(ui.derive_requirements(both), ["login", "settings"])

    def test_entry_for_includes_requirements_after_kind(self):
        manifest = self.manifest(auth={"url": "https://x/login"}, settings=[{"id": "baseUrl"}])
        entry = ui.entry_for("zhao-zg/demo", "v1.2.3", self.files(manifest), "", {})
        self.assertEqual(entry["requirements"], ["login", "settings"])
        self.assertEqual(list(entry)[-1], "requirements")
        plain = ui.entry_for("zhao-zg/demo", "v1.2.3", self.files(self.manifest()), "", {})
        self.assertNotIn("requirements", plain)

    def test_refresh_entry_updates_and_clears_requirements(self):
        previous = valid_entry(category="video", kind="video")
        updated = ui.refresh_entry(previous, self.manifest(auth={"url": "https://x/login"}), {})
        self.assertEqual(updated["requirements"], ["login"])
        self.assertNotIn("requirements", previous)
        cleared = ui.refresh_entry(updated, self.manifest(), {})
        self.assertNotIn("requirements", cleared)

    def test_validate_requirements(self):
        ui.validate_index({"format": 1, "modules": [valid_entry(requirements=["login", "settings"])]})
        for bad in ("login", ["sign"], ["login", "login"], [1], ["sign", "login"]):
            with self.subTest(requirements=bad):
                with self.assertRaisesRegex(ui.RegistryError, "requirements"):
                    ui.validate_index({"format": 1, "modules": [valid_entry(requirements=bad)]})


class ValidationTests(unittest.TestCase):
    def test_valid_full_index(self):
        index = {
            "format": 1,
            "modules": [
                valid_entry(),
                valid_entry(id="other", repo="zhao-zg/other", api=2, category="anime", kind="mixed"),
            ],
        }
        ui.validate_index(index)

    def test_format_must_be_one(self):
        with self.assertRaisesRegex(ui.RegistryError, "format"):
            ui.validate_index({"format": 2, "modules": [valid_entry()]})
        with self.assertRaisesRegex(ui.RegistryError, "format"):
            ui.validate_index({"modules": [valid_entry()]})

    def test_modules_must_be_list(self):
        with self.assertRaisesRegex(ui.RegistryError, "modules"):
            ui.validate_index({"format": 1, "modules": {}})

    def test_every_entry_requires_valid_category_and_kind(self):
        cases = [
            ("missing category", valid_entry(), lambda e: e.pop("category"), "category"),
            ("invalid category", valid_entry(), lambda e: e.update(category="manga"), "category"),
            ("null category", valid_entry(), lambda e: e.update(category=None), "category"),
            ("missing kind", valid_entry(), lambda e: e.pop("kind"), "kind"),
            ("invalid kind", valid_entry(), lambda e: e.update(kind="book"), "kind"),
            ("null kind", valid_entry(), lambda e: e.update(kind=None), "kind"),
        ]
        for label, entry, mutate, field in cases:
            with self.subTest(label):
                mutate(entry)
                with self.assertRaisesRegex(ui.RegistryError, field):
                    ui.validate_index({"format": 1, "modules": [entry]})

    def test_validation_reports_all_problems(self):
        index = {
            "format": 1,
            "modules": [
                valid_entry(id="a", category="bad", kind="video"),
                valid_entry(id="b", category="video", kind="bad"),
            ],
        }
        with self.assertRaises(ui.RegistryError) as context:
            ui.validate_index(index)
        message = str(context.exception)
        self.assertIn("a", message)
        self.assertIn("b", message)
        self.assertIn("category", message)
        self.assertIn("kind", message)

    def test_invalid_entry_type(self):
        with self.assertRaisesRegex(ui.RegistryError, "须为对象"):
            ui.validate_index({"format": 1, "modules": ["demo"]})


class MainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="index-main-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        checker = self.tmp / "checker"
        checker.mkdir()
        (checker / "check_module.py").write_text(
            "API_VERSIONS = (1, 2)\n"
            "def problems(manifest, main_js, repo=None, tag=None, tag_must_match=None):\n"
            "    return []\n",
            encoding="utf-8",
        )
        self.checker = checker
        self.saved_root = ui.ROOT
        self.saved_path = list(sys.path)
        ui.ROOT = self.tmp
        self.addCleanup(self.restore)

    def restore(self):
        ui.ROOT = self.saved_root
        sys.path[:] = self.saved_path
        sys.modules.pop("check_module", None)

    def files(self, manifest, main_js=b"// main"):
        return {"manifest.json": json.dumps(manifest, ensure_ascii=False).encode(), "main.js": main_js}

    def manifest(self, **overrides):
        data = {
            "id": "demo",
            "name": "Demo",
            "version": "1.0.0",
            "description": "",
            "api": 1,
            "adult": False,
        }
        data.update(overrides)
        return data

    def write_registry(self, repos=None, categories=None, legacy_list=False):
        if legacy_list:
            payload = repos or ["zhao-zg/demo"]
        else:
            payload = {"repos": repos or ["zhao-zg/demo"], "categories": categories or {}}
        (self.tmp / "modules.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def write_index(self, modules):
        (self.tmp / "index.json").write_text(
            json.dumps({"format": 1, "modules": modules}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def read_index(self):
        return json.loads((self.tmp / "index.json").read_text(encoding="utf-8"))

    def run_main(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = ui.main(
                ["--checker", str(self.checker), "--trusted", "zhao-zg", "--scope", "trusted", *args]
            )
        return code, output.getvalue()

    def test_new_multi_module_project_generates_path_entries(self):
        foo_files = self.files(self.manifest(id="foo", name="Foo", category="anime", comic=True))
        bar_files = self.files(
            self.manifest(id="bar", name="Bar", category="drama", novel=True, api=2),
            b"// bar",
        )
        self.write_registry(repos=["zhao-zg/pack"], categories={"bar": "drama"})
        self.write_index([])
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("foo", foo_files), ("bar", bar_files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        modules = self.read_index()["modules"]
        self.assertEqual([entry["id"] for entry in modules], ["bar", "foo"])
        self.assertEqual(modules[0]["path"], "bar")
        self.assertEqual(modules[0]["category"], "drama")
        self.assertEqual(modules[0]["kind"], "novel")
        self.assertEqual(modules[0]["api"], 2)
        self.assertEqual(modules[1]["path"], "foo")
        self.assertEqual(modules[1]["category"], "anime")
        self.assertEqual(modules[1]["kind"], "comic")
        self.assertEqual(modules[1]["sha256"]["manifest.json"], hashlib.sha256(foo_files["manifest.json"]).hexdigest())
        self.assertIn("上架 Foo（zhao-zg/pack，foo）", output)
        self.assertIn("上架 Bar（zhao-zg/pack，bar）", output)

    def test_single_module_root_generates_entry(self):
        root_files = self.files(self.manifest(category="video"))
        self.write_registry(categories={})
        self.write_index([])
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("", root_files)])
        ):
            code, _ = self.run_main()
        self.assertEqual(code, 0)
        entry = self.read_index()["modules"][0]
        self.assertEqual(entry["id"], "demo")
        self.assertEqual(entry["category"], "video")
        self.assertEqual(entry["kind"], "video")
        self.assertNotIn("path", entry)

    def test_same_tag_refreshes_category_and_kind_without_changing_sha(self):
        manifest = self.manifest()
        manifest["comic"] = True
        files = self.files(manifest)
        entry = valid_entry(
            category=None,
            kind=None,
            path="demo",
            repo="zhao-zg/pack",
            sha256={"manifest.json": hashlib.sha256(files["manifest.json"]).hexdigest(), "main.js": "c" * 64},
        )
        old = json.loads(json.dumps(entry))
        entry.pop("category")
        entry.pop("kind")
        self.write_registry(repos=["zhao-zg/pack"], categories={"demo": "anime"})
        self.write_index([entry])
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("demo", files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        updated = self.read_index()["modules"][0]
        self.assertEqual(updated["category"], "anime")
        self.assertEqual(updated["kind"], "comic")
        self.assertEqual(updated["tag"], old["tag"])
        self.assertEqual(updated["sha256"], old["sha256"])
        self.assertIn("更新 category 无 → anime，kind 无 → comic", output)

    def test_same_tag_manifest_sha_mismatch_preserves_existing_entry(self):
        manifest = self.manifest(category="anime")
        files = self.files(manifest)
        entry = valid_entry(
            path="demo",
            repo="zhao-zg/pack",
            tag="v1.0.0",
            sha256={"manifest.json": "0" * 64, "main.js": "b" * 64},
        )
        self.write_registry(repos=["zhao-zg/pack"], categories={})
        self.write_index([entry])
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("demo", files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.read_index()["modules"], [entry])
        self.assertIn("sha256 不一致", output)

    def test_reuse_tags_fetches_only_manifest_and_refreshes_entries(self):
        manifest_bytes = self.files(self.manifest(comic=True))["manifest.json"]
        entry = valid_entry(
            category=None,
            kind=None,
            repo="zhao-zg/demo",
            sha256={"manifest.json": hashlib.sha256(manifest_bytes).hexdigest(), "main.js": "b" * 64},
        )
        entry.pop("category")
        entry.pop("kind")
        old_sha = entry["sha256"]
        self.write_registry(repos=["zhao-zg/demo"], categories={"demo": "anime"})
        self.write_index([entry])
        calls = []

        def fake_download(url, token=None):
            calls.append(url)
            return manifest_bytes

        with mock.patch.object(ui, "download", side_effect=fake_download), mock.patch.object(
            ui, "latest_tag", side_effect=AssertionError("--reuse-tags 不应查询最新 Release")
        ), mock.patch.object(ui, "project_modules", side_effect=AssertionError("--reuse-tags 不应重新扫描目录")):
            code, output = self.run_main("--reuse-tags")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith("/zhao-zg/demo/v1.0.0/manifest.json"))
        updated = self.read_index()["modules"][0]
        self.assertEqual(updated["category"], "anime")
        self.assertEqual(updated["kind"], "comic")
        self.assertEqual(updated["sha256"], old_sha)
        self.assertIn("更新 category 无 → anime", output)

    def test_new_module_without_category_aborts_without_writing_index(self):
        initial = json.dumps({"format": 1, "modules": []}, ensure_ascii=False, indent=2) + "\n"
        self.write_registry(categories={})
        (self.tmp / "index.json").write_text(initial, encoding="utf-8")
        files = self.files(self.manifest())
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("", files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual((self.tmp / "index.json").read_text(encoding="utf-8"), initial)
        self.assertIn("::error::", output)
        self.assertIn("缺少 category", output)

    def test_conflicting_declared_and_mapped_category_aborts(self):
        initial = json.dumps({"format": 1, "modules": []}, ensure_ascii=False, indent=2) + "\n"
        self.write_registry(categories={"demo": "video"})
        (self.tmp / "index.json").write_text(initial, encoding="utf-8")
        files = self.files(self.manifest(category="drama"))
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("", files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual((self.tmp / "index.json").read_text(encoding="utf-8"), initial)
        self.assertIn("::error::", output)
        self.assertIn("冲突", output)

    def test_full_output_validation_aborts_when_older_api_entry_lacks_fields(self):
        legacy = valid_entry(id="old", api=1, repo="zhao-zg/pack", path="old", tag="v0.9.0")
        legacy.pop("category")
        legacy.pop("kind")
        self.write_registry(repos=["zhao-zg/pack"], categories={"new": "video"})
        self.write_index([legacy])
        initial = (self.tmp / "index.json").read_text(encoding="utf-8")
        files = self.files(self.manifest(id="new", name="New", category="video"))
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.11"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("new", files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual((self.tmp / "index.json").read_text(encoding="utf-8"), initial)
        self.assertIn("索引校验失败", output)
        self.assertIn("old", output)
        self.assertIn("category", output)

    def test_removed_repo_drops_entry_and_updates_summary(self):
        self.write_registry(repos=["zhao-zg/other"], categories={"other": "video"})
        self.write_index([valid_entry()])
        files = self.files(self.manifest(id="other", category="video"))
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("", files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual([entry["id"] for entry in self.read_index()["modules"]], ["other"])
        self.assertIn("撤下 Demo", output)

    def test_checker_error_skips_module(self):
        self.write_registry(categories={"demo": "video"})
        self.write_index([])
        files = self.files(self.manifest(category="video"))
        (self.checker / "check_module.py").write_text(
            "API_VERSIONS = (1, 2)\n"
            "def problems(manifest, main_js, repo=None, tag=None, tag_must_match=None):\n"
            "    return ['坏模块']\n",
            encoding="utf-8",
        )
        self.addCleanup(sys.modules.pop, "check_module", None)
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", return_value=ui.ProjectScan([("", files)])
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.read_index()["modules"], [])
        self.assertIn("坏模块", output)

    def test_release_removes_only_absent_paths_and_keeps_compatibility_and_failures(self):
        repo, other = "zhao-zg/pack", "other/pack"
        keep = valid_entry(id="keep", repo=repo, path="keep")
        stalled = valid_entry(id="stalled", repo=repo, path="stalled")
        incomplete = valid_entry(id="incomplete", repo=repo, path="incomplete")
        retired = valid_entry(id="retired", repo=repo, path="retired")
        outside = valid_entry(id="outside", repo=other, path="retired")
        self.write_registry(repos=[repo, other])
        self.write_index([keep, stalled, incomplete, retired, dict(retired, api=2), outside])
        files = self.files(self.manifest(id="keep", name="Keep", version="1.1.0", api=2, category="video"))

        def listing(repo, tag, path, token):
            if not path:
                return [{"name": name, "type": "dir"} for name in ("keep", "stalled", "incomplete")]
            if path == "stalled":
                raise ui.DownloadError("temporary timeout")
            if path == "incomplete":
                return None
            return [{"name": name, "type": "file"} for name in ui.FILES]

        with mock.patch.object(ui, "latest_tag", return_value="v1.1.0"), mock.patch.object(
            ui, "listing", side_effect=listing
        ), mock.patch.object(ui, "module_files", return_value=files):
            code, output = self.run_main()
            first = self.read_index()
            again_code, again_output = self.run_main()
        self.assertEqual((code, again_code), (0, 0))
        self.assertEqual(self.read_index(), first)
        rows = {(row["id"], row["api"]): row for row in first["modules"]}
        self.assertEqual(set(rows), {("keep", 1), ("keep", 2), ("stalled", 1), ("incomplete", 1), ("outside", 1)})
        self.assertEqual(rows[("keep", 1)], keep)
        self.assertEqual(rows[("keep", 2)]["tag"], "v1.1.0")
        self.assertEqual(rows[("stalled", 1)], stalled)
        self.assertEqual(rows[("incomplete", 1)], incomplete)
        self.assertEqual(rows[("outside", 1)], outside)
        self.assertEqual(output.count("不再包含该目录"), 1)
        self.assertNotIn("不再包含该目录", again_output)

    def test_unavailable_or_truncated_listing_cannot_withdraw_paths(self):
        repo = "zhao-zg/pack"
        files = self.files(self.manifest(id="good", name="Good", category="video"))
        missing = valid_entry(id="old", repo=repo, path="old")
        self.write_registry(repos=[repo])
        good = {"name": "good", "type": "dir"}
        all_files = [{"name": name, "type": "file"} for name in ui.FILES]
        capped = [good] + [{"name": f"file-{i}", "type": "file"} for i in range(999)]
        for root in (None, [], {"message": "malformed"}, [good, {}], [good, good], capped, all_files):
            with self.subTest(size=len(root) if root is not None else None):
                self.write_index([missing])
                with mock.patch.object(ui, "latest_tag", return_value="v1.1.0"), mock.patch.object(
                    ui, "listing", side_effect=lambda _repo, _tag, path, _token: all_files if path else root
                ), mock.patch.object(ui, "module_files", return_value=files):
                    code, output = self.run_main()
                self.assertEqual(code, 0)
                self.assertIn(missing, self.read_index()["modules"])
                self.assertNotIn("不再包含该目录", output)

    def test_invalid_manifest_does_not_abort_other_modules(self):
        repo = "zhao-zg/pack"
        old = valid_entry(id="bad", repo=repo, path="bad")
        self.write_registry(repos=[repo])
        self.write_index([old])
        (self.checker / "check_module.py").write_text(
            "API_VERSIONS = (1, 2)\n"
            "def problems(manifest, main_js, **kwargs):\n"
            "    return ['manifest.json 非法'] if manifest == b'{' else []\n",
            encoding="utf-8",
        )
        good = self.files(self.manifest(id="good", name="Good", category="video"))
        scan = ui.ProjectScan([("bad", {"manifest.json": b"{", "main.js": b""}), ("good", good)], {"bad", "good"})
        with mock.patch.object(ui, "latest_tag", return_value="v1.1.0"), mock.patch.object(
            ui, "project_modules", return_value=scan
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn(old, self.read_index()["modules"])
        self.assertEqual([row["id"] for row in self.read_index()["modules"]], ["bad", "good"])
        self.assertIn("manifest.json 非法", output)

    def test_repo_download_failure_skips_repo_without_aborting(self):
        files = self.files(self.manifest(id="good", name="Good", category="video"))
        self.write_registry(repos=["zhao-zg/bad", "zhao-zg/good"])
        self.write_index([])

        def fake_modules(repo, tag, token):
            if repo == "zhao-zg/bad":
                raise ui.DownloadError("Remote end closed connection without response")
            return ui.ProjectScan([("", files)])

        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "project_modules", side_effect=fake_modules
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual([entry["id"] for entry in self.read_index()["modules"]], ["good"])
        self.assertIn("zhao-zg/bad", output)
        self.assertIn("跳过", output)


if __name__ == "__main__":
    unittest.main()
