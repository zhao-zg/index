#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMAT = 1
FILES = ("manifest.json", "main.js")
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com/{repo}/{tag}/{file}"
CATEGORIES = ("drama", "video", "anime", "comic", "gallery", "novel", "live", "audio", "service", "other")
KINDS = ("video", "comic", "novel", "mixed")


class RegistryError(ValueError):
    pass


def download(url: str, token: str | None = None) -> bytes | None:
    headers = {"User-Agent": "guoapp-modules-index"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["Accept"] = "application/vnd.github+json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def latest_tag(repo: str, token: str | None) -> str | None:
    raw = download(f"{API}/repos/{repo}/releases/latest", token)
    return None if raw is None else json.loads(raw)["tag_name"]


def load_registry(path: Path) -> tuple[list[str], dict[str, str]]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RegistryError(f"无法读取 modules.json：{error}") from error
    if isinstance(raw, list):
        repos, categories = raw, {}
    elif isinstance(raw, dict):
        repos = raw.get("repos")
        categories = raw.get("categories", {})
    else:
        raise RegistryError("modules.json 须为仓库数组或包含 repos 的对象")
    if not isinstance(repos, list) or any(not isinstance(repo, str) or not repo.strip() for repo in repos):
        raise RegistryError("modules.json 的 repos 须为非空字符串数组")
    if len(set(repos)) != len(repos):
        raise RegistryError("modules.json 的 repos 不能重复")
    if not isinstance(categories, dict):
        raise RegistryError("modules.json 的 categories 须为对象")
    for module_id, category in categories.items():
        if not isinstance(module_id, str) or not module_id.strip():
            raise RegistryError("modules.json 的 categories 键须为非空字符串")
        if not isinstance(category, str) or category not in CATEGORIES:
            raise RegistryError(
                f"modules.json 的 categories.{module_id} 非法：{category!r}；"
                f"允许值：{'、'.join(CATEGORIES)}"
            )
    return repos, categories


def resolve_category(manifest: dict, categories: dict[str, str] | None, repo: str | None = None) -> str:
    categories = categories or {}
    module_id = manifest.get("id")
    if not isinstance(module_id, str) or not module_id:
        raise RegistryError("manifest.json 缺少合法的 id")
    label = module_id if module_id else (repo or "未知模块")
    declared = manifest.get("category")
    if declared is not None and (not isinstance(declared, str) or declared not in CATEGORIES):
        raise RegistryError(
            f"模块 {label} 的 manifest category 非法：{declared!r}；"
            f"允许值：{'、'.join(CATEGORIES)}"
        )
    has_mapping = module_id in categories
    mapped = categories.get(module_id)
    if has_mapping and (not isinstance(mapped, str) or mapped not in CATEGORIES):
        raise RegistryError(
            f"模块 {label} 的 modules.json categories.{module_id} 非法：{mapped!r}；"
            f"允许值：{'、'.join(CATEGORIES)}"
        )
    if declared is not None and has_mapping and declared != mapped:
        raise RegistryError(
            f"模块 {label} 的 manifest category {declared} 与 modules.json categories.{module_id} 的 {mapped} 冲突"
        )
    if declared is not None:
        return declared
    if has_mapping:
        return mapped
    raise RegistryError(
        f"模块 {label} 缺少 category：请在 manifest.json 声明 category，"
        f"或在 modules.json 的 categories.{module_id} 配置"
    )


def derive_kind(manifest: dict) -> str:
    comic = manifest.get("comic") is True
    novel = manifest.get("novel") is True
    capabilities = manifest.get("capabilities")
    names = capabilities if isinstance(capabilities, list) else []
    if (comic and novel) or ("comic" in names and "novel" in names):
        return "mixed"
    if comic:
        return "comic"
    if novel:
        return "novel"
    return "video"


def entry_for(repo: str, tag: str, files: dict[str, bytes], categories: dict[str, str] | None = None) -> dict:
    try:
        manifest = json.loads(files["manifest.json"])
    except json.JSONDecodeError as error:
        raise RegistryError(f"模块 {repo} {tag} 的 manifest.json 无法解析：{error}") from error
    if not isinstance(manifest, dict):
        raise RegistryError(f"模块 {repo} {tag} 的 manifest.json 须为对象")
    missing_fields = [field for field in ("id", "name", "version", "api", "adult") if field not in manifest]
    if missing_fields:
        raise RegistryError(f"模块 {repo} {tag} 的 manifest.json 缺少字段：{'、'.join(missing_fields)}")
    return {
        "id": manifest["id"],
        "name": manifest["name"],
        "version": manifest["version"],
        "description": manifest.get("description", ""),
        "api": manifest["api"],
        "adult": manifest["adult"],
        "repo": repo,
        "tag": tag,
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "category": resolve_category(manifest, categories, repo),
        "kind": derive_kind(manifest),
    }


def refresh_entry(entry: dict, manifest: dict, categories: dict[str, str] | None = None) -> dict:
    updated = dict(entry)
    updated["category"] = resolve_category(manifest, categories, entry.get("repo"))
    updated["kind"] = derive_kind(manifest)
    return updated


def validate_index(index: object) -> None:
    errors = []
    if not isinstance(index, dict):
        raise RegistryError("索引须为对象")
    if index.get("format") != FORMAT:
        errors.append(f"索引 format 须为 {FORMAT}")
    modules = index.get("modules")
    if not isinstance(modules, list):
        errors.append("索引 modules 须为数组")
        modules = []
    for position, entry in enumerate(modules, 1):
        if not isinstance(entry, dict):
            errors.append(f"第 {position} 条索引须为对象")
            continue
        label = entry.get("id") or f"第 {position} 条"
        category = entry.get("category")
        if not isinstance(category, str) or category not in CATEGORIES:
            errors.append(f"{label} 的 category 缺失或非法：{category!r}")
        kind = entry.get("kind")
        if not isinstance(kind, str) or kind not in KINDS:
            errors.append(f"{label} 的 kind 缺失或非法：{kind!r}")
    if errors:
        raise RegistryError("索引校验失败：" + "；".join(errors))


def _version_key(version: object) -> tuple[int, ...]:
    parts = []
    for part in str(version or "").split("."):
        digits = "".join(character for character in part if character.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def latest_existing_tag(entries: dict, repo: str) -> str | None:
    existing = [entry for entry in entries.values() if entry.get("repo") == repo and entry.get("tag")]
    if not existing:
        return None
    return max(existing, key=lambda entry: _version_key(entry.get("version")))["tag"]


def refresh_message(previous: dict, entry: dict) -> str | None:
    changed = [field for field in ("category", "kind") if previous.get(field) != entry.get(field)]
    if not changed:
        return None
    details = "，".join(f"{field} {previous.get(field) or '无'} → {entry.get(field)}" for field in changed)
    return f"- {entry['name']}（{entry['repo']}）{entry['version']} 更新 {details}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按各模块仓库的最新 Release 更新 index.json")
    parser.add_argument("--checker", type=Path, required=True, help="check_module.py 所在目录")
    parser.add_argument("--trusted", required=True, help="可信组织，其下的仓库直接更新")
    parser.add_argument("--scope", choices=("trusted", "community"), required=True)
    parser.add_argument("--summary", type=Path, help="把变更说明写入此文件")
    parser.add_argument("--reuse-tags", action="store_true", help="不查询最新 Release，沿用 index.json 中已有条目的标签")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(args.checker.resolve()))
    from check_module import API_VERSIONS, problems

    token = os.environ.get("GH_TOKEN")
    entries = {}
    changes, warnings = [], []
    removed = set()
    try:
        repos, categories = load_registry(ROOT / "modules.json")
        index = json.loads((ROOT / "index.json").read_text(encoding="utf-8"))
        for entry in index["modules"]:
            if entry["repo"] in repos:
                entries[(entry["repo"], entry["api"])] = entry
            elif entry["repo"] not in removed:
                removed.add(entry["repo"])
                changes.append(f"- 撤下 {entry['name']}（{entry['repo']}）")
        for repo in repos:
            trusted = repo.split("/")[0].lower() == args.trusted.lower()
            if trusted != (args.scope == "trusted"):
                continue
            if args.reuse_tags:
                tag = latest_existing_tag(entries, repo)
                if tag is None:
                    warnings.append(f"{repo}：index.json 中没有可沿用的标签")
                    continue
            else:
                tag = latest_tag(repo, token)
                if tag is None:
                    warnings.append(f"{repo}：仓库不存在或还没有 Release")
                    continue
            same = [existing for existing in entries.values()
                    if existing.get("repo") == repo and existing.get("tag") == tag]
            if same:
                raw_manifest = download(RAW.format(repo=repo, tag=tag, file="manifest.json"))
                if raw_manifest is None:
                    warnings.append(f"{repo} {tag}：缺少 manifest.json")
                    continue
                digest = hashlib.sha256(raw_manifest).hexdigest()
                if any(existing.get("sha256", {}).get("manifest.json") != digest for existing in same):
                    warnings.append(f"{repo} {tag}：manifest.json 与索引记录的 sha256 不一致，保留原索引")
                    continue
                try:
                    manifest = json.loads(raw_manifest)
                except json.JSONDecodeError as error:
                    warnings.append(f"{repo} {tag}：manifest.json 无法解析：{error}")
                    continue
                if not isinstance(manifest, dict):
                    warnings.append(f"{repo} {tag}：manifest.json 须为对象")
                    continue
                for existing in same:
                    updated = refresh_entry(existing, manifest, categories)
                    if updated == existing:
                        continue
                    entries[(repo, updated["api"])] = updated
                    message = refresh_message(existing, updated)
                    if message:
                        changes.append(message)
                continue
            files = {name: download(RAW.format(repo=repo, tag=tag, file=name)) for name in FILES}
            missing = [name for name, data in files.items() if data is None]
            if missing:
                warnings.append(f"{repo} {tag}：缺少 {'、'.join(missing)}")
                continue
            errors = problems(files["manifest.json"], files["main.js"], repo=repo.split("/")[1], tag=tag)
            if errors:
                warnings.append(f"{repo} {tag}：" + "；".join(errors))
                continue
            entry = entry_for(repo, tag, files, categories)
            if entry["api"] not in API_VERSIONS:
                warnings.append(f"{repo} {tag}：api {entry['api']} 不在支持范围内")
                continue
            previous = entries.get((repo, entry["api"]))
            known = any(existing["id"] == entry["id"] for existing in entries.values())
            clash = next((other["repo"] for other in entries.values()
                          if other["id"] == entry["id"] and other["repo"] != repo), None)
            if clash:
                warnings.append(f"{repo} {tag}：标识 {entry['id']} 已被 {clash} 使用")
                continue
            entries[(repo, entry["api"])] = entry
            if previous:
                changes.append(f"- {entry['name']}（{repo}）{previous['version']} → {entry['version']}，"
                               f"[代码差异](https://github.com/{repo}/compare/{previous['tag']}...{tag})")
            elif known:
                changes.append(f"- {entry['name']}（{repo}）新增 api {entry['api']} 版本 {entry['version']}，"
                               f"[代码](https://github.com/{repo}/tree/{tag})")
            else:
                changes.append(f"- 上架 {entry['name']}（{repo}）{entry['version']}，[代码](https://github.com/{repo}/tree/{tag})")
        index = {"format": FORMAT, "modules": sorted(entries.values(), key=lambda entry: (entry["id"], entry["api"]))}
        validate_index(index)
    except RegistryError as error:
        for warning in warnings:
            print(f"::warning::{warning}")
        print(f"::error::{error}")
        return 1
    (ROOT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for warning in warnings:
        print(f"::warning::{warning}")
    summary = "\n".join(changes) or "没有变更"
    print(summary)
    if args.summary:
        args.summary.write_text(summary + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
