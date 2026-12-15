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


def entry_for(repo: str, tag: str, files: dict[str, bytes], path: str = "") -> dict:
    manifest = json.loads(files["manifest.json"])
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
    }
    if path:
        entry["path"] = path
    return entry


def listing(repo: str, tag: str, path: str, token: str | None) -> list[dict] | None:
    url = f"{API}/repos/{repo}/contents/{path}?ref={tag}" if path else f"{API}/repos/{repo}/contents?ref={tag}"
    raw = download(url, token)
    return None if raw is None else json.loads(raw)


def module_files(repo: str, tag: str, path: str, token: str | None) -> dict[str, bytes]:
    prefix = f"{path}/" if path else ""
    return {name: download(RAW.format(repo=repo, tag=tag, file=prefix + name), token) for name in FILES}


def project_modules(repo: str, tag: str, token: str | None) -> list[tuple[str, dict[str, bytes]]]:
    root = listing(repo, tag, "", token)
    if root is None:
        return []
    names = {item["name"] for item in root if isinstance(item, dict)}
    if set(FILES) <= names:
        return [("", module_files(repo, tag, "", token))]
    modules = []
    for item in root:
        if not isinstance(item, dict) or item.get("type") != "dir":
            continue
        folder = item["name"]
        children = listing(repo, tag, folder, token) or []
        if set(FILES) <= {child["name"] for child in children if isinstance(child, dict)}:
            modules.append((folder, module_files(repo, tag, folder, token)))
    return modules


def main() -> int:
    parser = argparse.ArgumentParser(description="按各模块仓库的最新 Release 更新 index.json")
    parser.add_argument("--checker", type=Path, required=True, help="check_module.py 所在目录")
    parser.add_argument("--trusted", required=True, help="可信组织，其下的仓库直接更新")
    parser.add_argument("--scope", choices=("trusted", "community"), required=True)
    parser.add_argument("--summary", type=Path, help="把变更说明写入此文件")
    args = parser.parse_args()
    sys.path.insert(0, str(args.checker.resolve()))
    from check_module import API_VERSIONS, problems

    token = os.environ.get("GH_TOKEN")
    repos = json.loads((ROOT / "modules.json").read_text(encoding="utf-8"))["repos"]
    index = json.loads((ROOT / "index.json").read_text(encoding="utf-8"))
    entries = {}
    changes, warnings = [], []
    removed = set()
    for entry in index["modules"]:
        if entry["repo"] in repos:
            entries[(entry["repo"], entry.get("path", ""), entry["api"])] = entry
        elif entry["repo"] not in removed:
            removed.add(entry["repo"])
            changes.append(f"- 撤下 {entry['name']}（{entry['repo']}）")
    for repo in repos:
        trusted = repo.split("/")[0].lower() == args.trusted.lower()
        if trusted != (args.scope == "trusted"):
            continue
        tag = latest_tag(repo, token)
        if tag is None:
            warnings.append(f"{repo}：仓库不存在或还没有 Release")
            continue
        modules = project_modules(repo, tag, token)
        if not modules:
            warnings.append(f"{repo} {tag}：根目录和第一层子目录里都没有 manifest.json 和 main.js")
            continue
        for path, files in modules:
            if any(data is None for data in files.values()):
                warnings.append(f"{repo} {tag}：{path or '根目录'} 缺少文件")
                continue
            if path:
                errors = problems(files["manifest.json"], files["main.js"], tag=tag, tag_must_match=False)
                manifest = json.loads(files["manifest.json"])
                if manifest.get("id") != path:
                    errors.append(f"目录名 {path} 须与模块标识相同")
            else:
                errors = problems(files["manifest.json"], files["main.js"], repo=repo.split("/")[1], tag=tag)
            if errors:
                warnings.append(f"{repo} {tag}：{path or '根目录'} " + "；".join(errors))
                continue
            entry = entry_for(repo, tag, files, path)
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
                changes.append(f"- 上架 {entry['name']}{where}{entry['version']}，[代码](https://github.com/{repo}/tree/{tag})")
    index = {"format": FORMAT, "modules": sorted(entries.values(), key=lambda entry: (entry["id"], entry["api"]))}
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
