import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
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
        "repo": "guoapp-modules/demo",
        "tag": "v1.0.0",
        "sha256": {"manifest.json": "a" * 64, "main.js": "b" * 64},
    }
    entry.update(overrides)
    return entry


class CategoryTests(unittest.TestCase):
    def test_manifest_only_category(self):
        manifest = {"id": "demo", "category": "comic"}
        self.assertEqual(ui.resolve_category(manifest, {}, "guoapp-modules/demo"), "comic")
        self.assertEqual(ui.resolve_category(manifest, None), "comic")

    def test_mapping_only_category(self):
        manifest = {"id": "demo"}
        self.assertEqual(ui.resolve_category(manifest, {"demo": "novel"}, "guoapp-modules/demo"), "novel")

    def test_mapping_keyed_by_manifest_id_not_repo(self):
        manifest = {"id": "demo"}
        categories = {"guoapp-modules/repo": "anime", "demo": "drama", "other": "video"}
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
            ui.resolve_category({"id": "demo"}, {}, "guoapp-modules/demo")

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
            ({"comic": True, "novel": True, "capabilities": ["comic", "novel"]}, "mixed"),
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
        path = self.write(["guoapp-modules/a", "guoapp-modules/b"])
        repos, categories = ui.load_registry(path)
        self.assertEqual(repos, ["guoapp-modules/a", "guoapp-modules/b"])
        self.assertEqual(categories, {})

    def test_registry_object_format(self):
        path = self.write({"repos": ["guoapp-modules/a"], "categories": {"a": "anime"}})
        repos, categories = ui.load_registry(path)
        self.assertEqual(repos, ["guoapp-modules/a"])
        self.assertEqual(categories, {"a": "anime"})

    def test_registry_object_without_categories(self):
        path = self.write({"repos": ["guoapp-modules/a"]})
        self.assertEqual(ui.load_registry(path), (["guoapp-modules/a"], {}))

    def test_invalid_registry_shapes(self):
        bad_files = [
            "{",
            '"text"',
            {"repos": "guoapp-modules/a"},
            {"repos": ["guoapp-modules/a", ""]},
            {"repos": [1]},
            {"repos": ["guoapp-modules/a", "guoapp-modules/a"]},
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

    def test_legacy_list_format_with_manifest_category(self):
        path = self.write(["guoapp-modules/legacy"])
        repos, categories = ui.load_registry(path)
        self.assertEqual(repos, ["guoapp-modules/legacy"])
        files = {
            "manifest.json": json.dumps(
                {
                    "id": "legacy",
                    "name": "Legacy",
                    "version": "1.0.0",
                    "api": 1,
                    "adult": False,
                    "category": "drama",
                }
            ).encode(),
            "main.js": b"// main",
        }
        entry = ui.entry_for(repos[0], "v1.0.0", files, categories)
        self.assertEqual(entry["category"], "drama")
        self.assertEqual(entry["kind"], "video")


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
        entry = ui.entry_for("guoapp-modules/demo", "v1.2.3", files, {})
        self.assertEqual(entry["id"], "demo")
        self.assertEqual(entry["name"], "Demo")
        self.assertEqual(entry["version"], "1.2.3")
        self.assertEqual(entry["description"], "示例")
        self.assertEqual(entry["api"], 2)
        self.assertIs(entry["adult"], True)
        self.assertEqual(entry["category"], "comic")
        self.assertEqual(entry["kind"], "comic")
        self.assertEqual(entry["repo"], "guoapp-modules/demo")
        self.assertEqual(entry["tag"], "v1.2.3")
        self.assertEqual(
            entry["sha256"],
            {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        )

    def test_entry_for_mapping_only_category(self):
        manifest = self.manifest(comic=True, novel=True)
        entry = ui.entry_for("guoapp-modules/demo", "v1.2.3", self.files(manifest), {"demo": "anime"})
        self.assertEqual(entry["category"], "anime")
        self.assertEqual(entry["kind"], "mixed")

    def test_entry_for_rejects_invalid_manifest(self):
        with self.assertRaisesRegex(ui.RegistryError, "无法解析"):
            ui.entry_for("guoapp-modules/demo", "v1.0.0", {"manifest.json": b"{", "main.js": b""}, {})
        with self.assertRaisesRegex(ui.RegistryError, "须为对象"):
            ui.entry_for("guoapp-modules/demo", "v1.0.0", {"manifest.json": b"[]", "main.js": b""}, {})
        for field in ("id", "name", "version", "api", "adult"):
            with self.subTest(missing=field):
                manifest = self.manifest()
                manifest.pop(field)
                with self.assertRaisesRegex(ui.RegistryError, "缺少字段"):
                    ui.entry_for("guoapp-modules/demo", "v1.0.0", self.files(manifest), {})

        with self.assertRaisesRegex(ui.RegistryError, "缺少 category"):
            ui.entry_for("guoapp-modules/demo", "v1.0.0", self.files(self.manifest()), {})
        with self.assertRaisesRegex(ui.RegistryError, "非法"):
            ui.entry_for("guoapp-modules/demo", "v1.0.0", self.files(self.manifest(category="manga")), {})

    def test_refresh_entry_preserves_sha_tag_and_updates_category_kind(self):
        manifest = self.manifest(category="anime", comic=True)
        files = self.files(manifest)
        previous = valid_entry(
            repo="guoapp-modules/demo",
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

    def test_refresh_entry_adds_fields_to_legacy_entry(self):
        previous = valid_entry(category=None, kind=None)
        previous.pop("category")
        previous.pop("kind")
        updated = ui.refresh_entry(previous, self.manifest(), {"demo": "service"})
        self.assertEqual(updated["category"], "service")
        self.assertEqual(updated["kind"], "video")
        self.assertNotIn("category", previous)

    def test_refresh_entry_errors_on_conflict_and_missing(self):
        previous = valid_entry(category="video", kind="video")
        with self.assertRaisesRegex(ui.RegistryError, "冲突"):
            ui.refresh_entry(previous, self.manifest(category="drama"), {"demo": "video"})
        with self.assertRaisesRegex(ui.RegistryError, "缺少 category"):
            ui.refresh_entry(previous, self.manifest(), {})


class ValidationTests(unittest.TestCase):
    def test_valid_full_index(self):
        index = {
            "format": 1,
            "modules": [
                valid_entry(),
                valid_entry(id="other", repo="guoapp-modules/other", api=2, category="anime", kind="mixed"),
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
            "def problems(manifest, main_js, repo=None, tag=None):\n"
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
        return json.dumps(data, ensure_ascii=False).encode()

    def write_registry(self, repos=None, categories=None, legacy_list=False):
        if legacy_list:
            payload = repos or ["guoapp-modules/demo"]
        else:
            payload = {"repos": repos or ["guoapp-modules/demo"], "categories": categories or {}}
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
                ["--checker", str(self.checker), "--trusted", "guoapp-modules", "--scope", "trusted", *args]
            )
        return code, output.getvalue()

    def test_new_tag_generates_entry_and_writes_index(self):
        manifest = self.manifest(category="anime", comic=True, novel=True, description="新模块")
        main_js = b"// main"
        self.write_registry(categories={})
        self.write_index([])
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "download", side_effect=lambda url, token=None: manifest if url.endswith("/manifest.json") else main_js
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        index = self.read_index()
        self.assertEqual(index["format"], 1)
        self.assertEqual(len(index["modules"]), 1)
        entry = index["modules"][0]
        self.assertEqual(entry["id"], "demo")
        self.assertEqual(entry["category"], "anime")
        self.assertEqual(entry["kind"], "mixed")
        self.assertEqual(entry["tag"], "v1.0.0")
        self.assertEqual(entry["sha256"]["manifest.json"], hashlib.sha256(manifest).hexdigest())
        self.assertEqual(entry["sha256"]["main.js"], hashlib.sha256(main_js).hexdigest())
        self.assertIn("上架", output)

    def test_old_index_and_registry_list_with_manifest_category(self):
        manifest = self.manifest(category="drama")
        self.write_registry(legacy_list=True)
        self.write_index([])
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "download", side_effect=lambda url, token=None: manifest if url.endswith("/manifest.json") else b"// main"
        ):
            code, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.read_index()["modules"][0]["category"], "drama")

    def test_same_tag_refresh_uses_reuse_tags_without_fetching_main(self):
        manifest = self.manifest()
        main_js = b"// main"
        self.write_registry(categories={"demo": "anime"})
        self.write_index(
            [
                valid_entry(
                    category="video",
                    kind="video",
                    sha256={
                        "manifest.json": hashlib.sha256(manifest).hexdigest(),
                        "main.js": hashlib.sha256(main_js).hexdigest(),
                    },
                )
            ]
        )
        old_entry = self.read_index()["modules"][0]
        calls = []

        def fake_download(url, token=None):
            calls.append(url)
            return manifest if url.endswith("/manifest.json") else None

        with mock.patch.object(ui, "download", side_effect=fake_download), mock.patch.object(
            ui, "latest_tag", side_effect=AssertionError("--reuse-tags 不应查询最新 Release")
        ):
            code, output = self.run_main("--reuse-tags")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("/v1.0.0/manifest.json", calls[0])
        entry = self.read_index()["modules"][0]
        self.assertEqual(entry["category"], "anime")
        self.assertEqual(entry["kind"], "video")
        self.assertEqual(entry["tag"], old_entry["tag"])
        self.assertEqual(entry["sha256"], old_entry["sha256"])
        self.assertIn("更新 category", output)

    def test_same_tag_refresh_preserves_legacy_index_when_manifest_sha_mismatches(self):
        manifest = self.manifest(category="anime")
        self.write_registry(categories={})
        old_entry = valid_entry(
            category="video",
            kind="video",
            sha256={"manifest.json": "0" * 64, "main.js": "b" * 64},
        )
        self.write_index([old_entry])
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "download", side_effect=lambda url, token=None: manifest
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.read_index()["modules"][0], old_entry)
        self.assertIn("不一致", output)

    def test_category_errors_abort_without_writing_index(self):
        cases = [
            ("missing", {}, {}, "缺少 category"),
            ("manifest invalid", {}, {"category": "manga"}, "非法"),
            ("mapping invalid", {"demo": "manga"}, {}, "非法"),
            (
                "conflict",
                {"demo": "video"},
                {"category": "drama"},
                "冲突",
            ),
        ]
        initial = json.dumps({"format": 1, "modules": []}, ensure_ascii=False, indent=2) + "\n"
        for label, categories, manifest_overrides, expected in cases:
            with self.subTest(label):
                manifest = self.manifest(**manifest_overrides)
                self.write_registry(categories=categories)
                (self.tmp / "index.json").write_text(initial, encoding="utf-8")
                with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
                    ui, "download", side_effect=lambda url, token=None: manifest if url.endswith("/manifest.json") else b"// main"
                ):
                    code, output = self.run_main()
                self.assertEqual(code, 1)
                self.assertEqual((self.tmp / "index.json").read_text(encoding="utf-8"), initial)
                self.assertIn("::error::", output)
                self.assertIn(expected, output)

    def test_full_output_validation_aborts_on_unvalidated_entry(self):
        self.write_registry(categories={"demo": "anime"})
        legacy = valid_entry(
            sha256={"manifest.json": hashlib.sha256(self.manifest()).hexdigest(), "main.js": "b" * 64},
        )
        legacy.pop("category")
        legacy.pop("kind")
        self.write_index([legacy])
        initial = (self.tmp / "index.json").read_text(encoding="utf-8")
        with mock.patch.object(ui, "download", return_value=None), mock.patch.object(
            ui, "latest_tag", return_value="v1.0.0"
        ):
            code, output = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual((self.tmp / "index.json").read_text(encoding="utf-8"), initial)
        self.assertIn("::error::", output)
        self.assertIn("索引校验失败", output)
        self.assertIn("category", output)

    def test_removed_repo_drops_entry_and_updates_summary(self):
        self.write_registry(repos=["guoapp-modules/other"], categories={"other": "video"})
        self.write_index([valid_entry()])
        manifest = self.manifest(id="other", category="video")
        with mock.patch.object(ui, "latest_tag", return_value="v1.0.0"), mock.patch.object(
            ui, "download", side_effect=lambda url, token=None: manifest if url.endswith("/manifest.json") else b"// main"
        ):
            code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual([entry["id"] for entry in self.read_index()["modules"]], ["other"])
        self.assertIn("撤下", output)


if __name__ == "__main__":
    unittest.main()
