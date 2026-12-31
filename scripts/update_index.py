#!/usr/bin/env python3
import argparse
import hashlib
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMAT = 1
FILES = ("manifest.json", "main.js")
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com/{repo}/{tag}/{file}"
RETRIES = 3
CATEGORIES = ("drama", "video", "anime", "comic", "gallery", "novel", "live", "audio", "service", "other")
KINDS = ("video", "comic", "novel", "mixed")
REQUIREMENTS = ("login", "settings")


class RegistryError(ValueError):
    pass


class DownloadError(RuntimeError):
    """重试后仍然取不到远端文件；这类失败只影响对应的仓库，不应中断整轮更新。"""


def download(url: str, token: str | None = None, retries: int = RETRIES, sleep=time.sleep) -> bytes | None:
    headers = {"User-Agent": "zhao-zg-index"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["Accept"] = "application/vnd.github+json"
    failure: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            # 403 等确定性错误直接抛出；429 和 5xx 属于临时故障，重试后仍失败才算拉取失败
            if error.code != 429 and error.code < 500:
                raise
            failure = error
        except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
            # 连接被对端重置、超时、DNS 抖动等都可能出现一次，重试避免整轮索引更新失败
            failure = error
        if attempt < retries:
            sleep(min(2 ** (attempt - 1), 4))
    raise DownloadError(f"{url} 下载失败（已重试 {retries} 次）：{failure}")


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


def resolve_category(manifest: dict, categories: dict[str, str] | None = None, repo: str | None = None) -> str:
    categories = categories or {}
    module_id = manifest.get("id")
    if not isinstance(module_id, str) or not module_id:
        raise RegistryError("manifest.json 缺少合法的 id")
    label = module_id or repo or "未知模块"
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


def derive_requirements(manifest: dict) -> list[str]:
    """从清单推导安装前就能确定的依赖条件：需登录、需配置。"""
    requirements = []
    auth = manifest.get("auth")
    if isinstance(auth, dict) and isinstance(auth.get("url"), str) and auth["url"].strip():
        requirements.append("login")
    settings = manifest.get("settings")
    if isinstance(settings, list):
        if any(isinstance(item, dict) for item in settings):
            requirements.append("settings")
    elif isinstance(settings, dict):
        # 与模块运行时一致：{"键": 默认值} 这种对象写法也算配置了设置项
        if settings:
            requirements.append("settings")
    return requirements


def entry_for(
    repo: str,
    tag: str,
    files: dict[str, bytes],
    path: str = "",
    categories: dict[str, str] | None = None,
) -> dict:
    try:
        manifest = json.loads(files["manifest.json"])
    except json.JSONDecodeError as error:
        raise RegistryError(f"模块 {repo} {tag} 的 manifest.json 无法解析：{error}") from error
    if not isinstance(manifest, dict):
        raise RegistryError(f"模块 {repo} {tag} 的 manifest.json 须为对象")
    missing_fields = [field for field in ("id", "name", "version", "api", "adult") if field not in manifest]
    if missing_fields:
        raise RegistryError(f"模块 {repo} {tag} 的 manifest.json 缺少字段：{'、'.join(missing_fields)}")
    entry = {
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
    requirements = derive_requirements(manifest)
    if requirements:
        entry["requirements"] = requirements
    if path:
        entry["path"] = path
    return entry


def refresh_entry(entry: dict, manifest: dict, categories: dict[str, str] | None = None) -> dict:
    updated = dict(entry)
    updated["category"] = resolve_category(manifest, categories, entry.get("repo"))
    updated["kind"] = derive_kind(manifest)
    requirements = derive_requirements(manifest)
    if requirements:
        updated["requirements"] = requirements
    else:
        updated.pop("requirements", None)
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
        if "requirements" in entry:
            requirements = entry.get("requirements")
            if (
                not isinstance(requirements, list)
                or any(not isinstance(item, str) or item not in REQUIREMENTS for item in requirements)
                or len(set(requirements)) != len(requirements)
            ):
                errors.append(f"{label} 的 requirements 非法：{requirements!r}；允许值：{'、'.join(REQUIREMENTS)}")
    if errors:
        raise RegistryError("索引校验失败：" + "；".join(errors))


def listing(repo: str, tag: str, path: str, token: str | None) -> list[dict] | None:
    url = f"{API}/repos/{repo}/contents/{path}?ref={tag}" if path else f"{API}/repos/{repo}/contents?ref={tag}"
    raw = download(url, token)
    return None if raw is None else json.loads(raw)


def module_files(repo: str, tag: str, path: str, token: str | None) -> dict[str, bytes]:
    prefix = f"{path}/" if path else ""
    return {name: download(RAW.format(repo=repo, tag=tag, file=prefix + name), token) for name in FILES}


def manifest_url(repo: str, tag: str, path: str) -> str:
    prefix = f"{path}/" if path else ""
    return RAW.format(repo=repo, tag=tag, file=prefix + "manifest.json")


@dataclass
class ProjectScan:
    modules: list[tuple[str, dict[str, bytes]]]
    # 只有拿到完整的多模块根目录时，才能断言某个旧目录已被撤下。
    root_names: set[str] | None = None
    warnings: list[str] = field(default_factory=list)


def project_modules(repo: str, tag: str, token: str | None) -> ProjectScan:
    root = listing(repo, tag, "", token)
    if not isinstance(root, list) or not root:
        return ProjectScan([])
    if not all(isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
               and item.get("type") in ("dir", "file", "symlink", "submodule") for item in root):
        return ProjectScan([], warnings=[f"{repo} {tag}：根目录清单无效，保留原索引"])
    names = {item["name"] for item in root}
    if set(FILES) <= names:
        return ProjectScan([("", module_files(repo, tag, "", token))])
    # Contents API 最多返回 1000 项；不能把被截断的列表当作完整发布清单。
    complete = len(names) == len(root) and len(root) < 1000
    scan = ProjectScan([], root_names=names if complete else None)
    for item in root:
        if item["type"] != "dir":
            continue
        folder = item["name"]
        try:
            children = listing(repo, tag, folder, token)
            if not isinstance(children, list):
                continue
            if set(FILES) <= {child.get("name") for child in children if isinstance(child, dict)}:
                scan.modules.append((folder, module_files(repo, tag, folder, token)))
        except (DownloadError, json.JSONDecodeError, UnicodeDecodeError) as error:
            scan.warnings.append(f"{repo} {tag}：{folder} 拉取失败，保留该目录原索引（{error}）")
    return scan


def withdraw_missing_paths(repo: str, tag: str, root_names: set[str] | None,
                           entries: dict, changes: list[str]) -> None:
    if root_names is None:
        return
    removed = {}
    for key, entry in list(entries.items()):
        path = entry.get("path")
        if entry["repo"] == repo and path and path not in root_names:
            del entries[key]
            removed[path] = entry["name"]
    for path, name in sorted(removed.items()):
        changes.append(f"- 撤下 {name}（{repo}，{path}）：{tag} 不再包含该目录")


def _field_text(value) -> str:
    if isinstance(value, list):
        return "、".join(str(item) for item in value) or "无"
    return value or "无"


def refresh_message(previous: dict, entry: dict) -> str | None:
    changed = [field for field in ("category", "kind", "requirements") if previous.get(field) != entry.get(field)]
    if not changed:
        return None
    details = "，".join(f"{field} {_field_text(previous.get(field))} → {_field_text(entry.get(field))}" for field in changed)
    where = entry["repo"] + (f"，{entry['path']}" if entry.get("path") else "")
    return f"- {entry['name']}（{where}）{entry['version']} 更新 {details}"


def refresh_same_tag(
    repo: str,
    tag: str,
    path: str,
    files: dict[str, bytes],
    categories: dict[str, str],
    entries: dict,
    changes: list[str],
    warnings: list[str],
) -> bool:
    existing = [
        entry for entry in entries.values()
        if entry["repo"] == repo and entry.get("path", "") == path and entry["tag"] == tag
    ]
    if not existing:
        return False
    raw_manifest = files.get("manifest.json")
    if raw_manifest is None:
        warnings.append(f"{repo} {tag}：{path or '根目录'} 缺少 manifest.json，保留原索引")
        return True
    digest = hashlib.sha256(raw_manifest).hexdigest()
    if any(entry.get("sha256", {}).get("manifest.json") != digest for entry in existing):
        warnings.append(f"{repo} {tag}：{path or '根目录'} manifest.json 与索引记录的 sha256 不一致，保留原索引")
        return True
    try:
        manifest = json.loads(raw_manifest)
    except json.JSONDecodeError as error:
        warnings.append(f"{repo} {tag}：{path or '根目录'} manifest.json 无法解析：{error}，保留原索引")
        return True
    if not isinstance(manifest, dict):
        warnings.append(f"{repo} {tag}：{path or '根目录'} manifest.json 须为对象，保留原索引")
        return True
    for entry in existing:
        updated = refresh_entry(entry, manifest, categories)
        if updated == entry:
            continue
        entries[(entry["repo"], entry.get("path", ""), entry["api"])] = updated
        message = refresh_message(entry, updated)
        if message:
            changes.append(message)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按各模块仓库的最新 Release 更新 index.json")
    parser.add_argument("--checker", type=Path, required=True, help="check_module.py 所在目录")
    parser.add_argument("--trusted", required=True, help="可信组织，其下的仓库直接更新")
    parser.add_argument("--scope", choices=("trusted", "community"), required=True)
    parser.add_argument("--summary", type=Path, help="把变更说明写入此文件")
    parser.add_argument("--reuse-tags", action="store_true", help="不查询最新 Release，只按索引已有标签刷新分类、内容类型与依赖条件")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(args.checker.resolve()))
    from check_module import API_VERSIONS, problems

    token = os.environ.get("GH_TOKEN")
    entries = {}
    changes, warnings = [], []
    removed = set()
    try:
        repos, categories = load_registry(ROOT / "modules.json")
        try:
            index = json.loads((ROOT / "index.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RegistryError(f"无法读取 index.json：{error}") from error
        for entry in index["modules"]:
            if entry["repo"] in repos:
                entries[(entry["repo"], entry.get("path", ""), entry["api"])] = entry
            elif entry["repo"] not in removed:
                removed.add(entry["repo"])
                changes.append(f"- 撤下 {entry['name']}（{entry['repo']}）")
        if args.reuse_tags:
            grouped = defaultdict(list)
            for entry in entries.values():
                grouped[(entry["repo"], entry.get("path", ""), entry["tag"])].append(entry)
            for (repo, path, tag), same in sorted(grouped.items()):
                try:
                    raw_manifest = download(manifest_url(repo, tag, path), token)
                except DownloadError as error:
                    warnings.append(f"{repo} {tag}：{path or '根目录'} 拉取失败，本次跳过（{error}）")
                    continue
                if raw_manifest is None:
                    warnings.append(f"{repo} {tag}：{path or '根目录'} 缺少 manifest.json")
                    continue
                digest = hashlib.sha256(raw_manifest).hexdigest()
                if any(entry.get("sha256", {}).get("manifest.json") != digest for entry in same):
                    warnings.append(f"{repo} {tag}：{path or '根目录'} manifest.json 与索引记录的 sha256 不一致，保留原索引")
                    continue
                try:
                    manifest = json.loads(raw_manifest)
                except json.JSONDecodeError as error:
                    warnings.append(f"{repo} {tag}：{path or '根目录'} manifest.json 无法解析：{error}")
                    continue
                if not isinstance(manifest, dict):
                    warnings.append(f"{repo} {tag}：{path or '根目录'} manifest.json 须为对象")
                    continue
                for entry in same:
                    updated = refresh_entry(entry, manifest, categories)
                    if updated == entry:
                        continue
                    entries[(repo, path, entry["api"])] = updated
                    message = refresh_message(entry, updated)
                    if message:
                        changes.append(message)
        else:
            for repo in repos:
                trusted = repo.split("/")[0].lower() == args.trusted.lower()
                if trusted != (args.scope == "trusted"):
                    continue
                try:
                    tag = latest_tag(repo, token)
                except DownloadError as error:
                    warnings.append(f"{repo}：查询最新 Release 失败，本次跳过（{error}）")
                    continue
                if tag is None:
                    warnings.append(f"{repo}：仓库不存在或还没有 Release")
                    continue
                try:
                    scan = project_modules(repo, tag, token)
                except (DownloadError, urllib.error.HTTPError, json.JSONDecodeError, UnicodeDecodeError) as error:
                    warnings.append(f"{repo} {tag}：拉取模块文件失败，本次跳过（{error}）")
                    continue
                warnings.extend(scan.warnings)
                if not scan.modules:
                    warnings.append(f"{repo} {tag}：未发现可读取的模块文件，保留原索引")
                    continue
                for path, files in scan.modules:
                    if any(data is None for data in files.values()):
                        warnings.append(f"{repo} {tag}：{path or '根目录'} 缺少文件")
                        continue
                    if refresh_same_tag(repo, tag, path, files, categories, entries, changes, warnings):
                        continue
                    if path:
                        errors = problems(files["manifest.json"], files["main.js"], tag=tag, tag_must_match=False)
                        if not errors and json.loads(files["manifest.json"]).get("id") != path:
                            errors.append(f"目录名 {path} 须与模块标识相同")
                    else:
                        errors = problems(files["manifest.json"], files["main.js"], repo=repo.split("/")[1], tag=tag)
                    if errors:
                        warnings.append(f"{repo} {tag}：{path or '根目录'} " + "；".join(errors))
                        continue
                    entry = entry_for(repo, tag, files, path, categories)
                    if entry["api"] not in API_VERSIONS:
                        warnings.append(f"{repo} {tag}：{path or '根目录'} api {entry['api']} 不在支持范围内")
                        continue
                    previous = entries.get((repo, path, entry["api"]))
                    if previous and previous["tag"] == tag:
                        continue
                    known = any(existing["id"] == entry["id"] for existing in entries.values())
                    clash = next((other["repo"] for other in entries.values()
                                  if other["id"] == entry["id"] and (other["repo"], other.get("path", "")) != (repo, path)), None)
                    if clash:
                        warnings.append(f"{repo} {tag}：标识 {entry['id']} 已被 {clash} 使用")
                        continue
                    entries[(repo, path, entry["api"])] = entry
                    where = f"（{repo}，{path}）" if path else f"（{repo}）"
                    if previous:
                        changes.append(f"- {entry['name']}{where}{previous['version']} → {entry['version']}，"
                                       f"[代码差异](https://github.com/{repo}/compare/{previous['tag']}...{tag})")
                    elif known:
                        changes.append(f"- {entry['name']}{where}新增 api {entry['api']} 版本 {entry['version']}，"
                                       f"[代码](https://github.com/{repo}/tree/{tag})")
                    else:
                        changes.append(f"- 上架 {entry['name']}{where}{entry['version']}，"
                                       f"[代码](https://github.com/{repo}/tree/{tag})")
                withdraw_missing_paths(repo, tag, scan.root_names, entries, changes)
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
