#!/usr/bin/env python3
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SITE_TYPES = (0, 1, 4)
MAX_SITES = 100
PROBE_TIMEOUT = 15
PROBE_UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"


def check_file(path: Path) -> tuple[list[str], dict | None]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return [f"{path}: 无法解析 JSON：{error}"], None
    if not isinstance(document, dict):
        return [f"{path}: 顶层应为对象"], None
    sites = document.get("sites")
    if not isinstance(sites, list) or not sites:
        return [f"{path}: sites 必须是非空数组"], None
    errors: list[str] = []
    if len(sites) > MAX_SITES:
        errors.append(f"{path}: sites 超过 {MAX_SITES} 条")
    keys: dict[str, int] = {}
    apis: dict[str, int] = {}
    for index, site in enumerate(sites):
        where = f"{path}: sites[{index}]"
        if not isinstance(site, dict):
            errors.append(f"{where} 应为对象")
            continue
        key = site.get("key")
        name = site.get("name")
        site_type = site.get("type")
        api = site.get("api")
        if not isinstance(key, str) or not ID_PATTERN.match(key):
            errors.append(f"{where} key 非法：{key!r}")
        elif key in keys:
            errors.append(f"{where} key 重复（与 sites[{keys[key]}] 相同）：{key}")
        else:
            keys[key] = index
        if not isinstance(name, str) or not name.strip() or len(name) > 40:
            errors.append(f"{where} name 缺失或超过 40 字：{name!r}")
        if site_type not in SITE_TYPES:
            errors.append(f"{where} type 只支持 {SITE_TYPES}：{site_type!r}")
        if not isinstance(api, str) or not api.startswith(("http://", "https://")):
            errors.append(f"{where} api 必须是 http/https：{api!r}")
            continue
        path_only = api.split("?", 1)[0].lower()
        if path_only.endswith((".js", ".py")) or api.lower().startswith("csp_"):
            errors.append(f"{where} api 不是采集接口：{api}")
        if api in apis:
            errors.append(f"{where} api 重复（与 sites[{apis[api]}] 相同）：{api}")
        else:
            apis[api] = index
    return errors, document


def probe_site(site: dict) -> str | None:
    api = site["api"]
    address = f"{api}{'&' if '?' in api else '?'}ac=videolist&pg=1"
    request = urllib.request.Request(address, headers={"User-Agent": PROBE_UA})
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT) as response:
            body = response.read().decode("utf-8", "replace").lstrip("\ufeff \r\n\t")
    except Exception as error:
        return f"请求失败：{error}"
    if body.startswith("{"):
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return "返回的 JSON 无法解析"
        if str(payload.get("code")) != "1":
            return f"code 不是 1：{payload.get('code')!r}"
        if not payload.get("list"):
            return "list 为空"
        return None
    if body.startswith("<"):
        return None
    return "返回的不是 JSON/XML"


def main() -> int:
    parser = argparse.ArgumentParser(description="校验采集订阅的格式，可选探测接口是否可用")
    parser.add_argument("paths", nargs="*", help="订阅 JSON 路径，默认订阅目录下的全部文件")
    parser.add_argument("--probe", action="store_true", help="实际请求每个接口的 ac=videolist")
    parser.add_argument("--strict", action="store_true", help="配合 --probe，探测失败也返回非零")
    arguments = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    paths = [Path(item) for item in arguments.paths] if arguments.paths else sorted((root / "subscriptions").glob("*.json"))
    if not paths:
        print("错误：没有找到订阅文件")
        return 1

    errors: list[str] = []
    documents: list[tuple[Path, dict]] = []
    for path in paths:
        file_errors, document = check_file(path)
        errors.extend(file_errors)
        if document is not None:
            documents.append((path, document))

    for path, document in documents:
        for site in document["sites"]:
            if arguments.probe:
                reason = probe_site(site)
                if reason is None:
                    print(f"可用 {site['name']} {site['api']}")
                else:
                    print(f"不可用 {site['name']} {site['api']}：{reason}")
            else:
                print(f"{path.name}: {site['key']} {site['name']} {site['api']}")

    for message in errors:
        print(message)
    if errors:
        return 1
    if arguments.probe and arguments.strict:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
