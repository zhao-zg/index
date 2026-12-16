#!/usr/bin/env python3
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

MANIFEST = "manifest.json"
ENTRY = "main.js"
MANIFEST_BYTES = 64 << 10
ENTRY_BYTES = 4 << 20
LINE_CHARS = 2000
API_VERSIONS = (1, 2, 3)
DYNAMIC_HOST_MODES = ("discovered", "script")
DYNAMIC_HOST_MAX = 8
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
CATEGORIES = (
    "drama", "video", "anime", "comic", "gallery",
    "novel", "live", "audio", "service", "other",
)
CAPABILITIES = {
    "live",
    "search", "account", "suggestions", "recommendations", "danmaku", "devices",
    "rankings", "seasons", "cover", "metadata", "catalogState", "mediaAuth",
    "comic", "novel", "library",
    "coverDecrypt",
}
LIBRARY_KIND_LIMIT = 16


def string_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def static_hosts_allow(patterns: list[str], host: str) -> bool:
    host = host.lower().rstrip(".")
    if host == "":
        return False
    for pattern in patterns:
        pattern = pattern.lower().rstrip(".")
        if pattern.startswith("*") and pattern[1:].startswith(".") and host.endswith(pattern[1:]) and len(host) > len(pattern[1:]):
            return True
        if pattern != "" and pattern == host:
            return True
    return False


def static_hosts_cover_pattern(patterns: list[str], source: str) -> bool:
    if source.startswith("*"):
        suffix = source[1:]
        if not suffix.startswith(".") or len(suffix) <= 1 or "*" in suffix:
            return False
        for pattern in patterns:
            pattern = pattern.lower().rstrip(".")
            if pattern.startswith("*") and pattern[1:].startswith("."):
                host_suffix = pattern[1:]
                if suffix == host_suffix or suffix.endswith(host_suffix):
                    return True
        return False
    return "*" not in source and static_hosts_allow(patterns, source)


def dynamic_source_problem(source: str, hosts: list[str], https_only: bool) -> str | None:
    trimmed = source.strip()
    if trimmed == "":
        return "dynamicHosts.sources 包含空项"
    if "://" in trimmed:
        try:
            parsed = urllib.parse.urlsplit(trimmed)
            port = parsed.port
        except ValueError:
            return f"dynamicHosts.sources 地址无效：{source}"
        if parsed.username or parsed.password or not parsed.hostname or parsed.query or parsed.fragment:
            return f"dynamicHosts.sources 地址无效：{source}"
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https") or (https_only and scheme != "https"):
            return f"dynamicHosts.sources 协议不允许：{source}"
        host = parsed.hostname.lower().rstrip(".")
        if not static_hosts_allow(hosts, host):
            return f"dynamicHosts.sources 中的 {host} 须同时声明在 hosts 中"
        if port not in (None, 80, 443) or (port == 443 and scheme != "https") or (port == 80 and scheme != "http"):
            return f"dynamicHosts.sources 不支持非标准端口：{source}"
        if any(segment in (".", "..") for segment in parsed.path.split("/")):
            return f"dynamicHosts.sources 路径无效：{source}"
        return None
    pattern = trimmed.lower().rstrip(".")
    if any(character in pattern for character in "/:?# \t\r\n"):
        return f"dynamicHosts.sources 格式无效：{source}"
    if not pattern.startswith("*") and "*" in pattern:
        return f"dynamicHosts.sources 格式无效：{source}"
    if not static_hosts_cover_pattern(hosts, pattern):
        return f"dynamicHosts.sources 中的 {pattern} 须同时声明在 hosts 中"
    return None


def dynamic_hosts_problems(manifest: dict) -> list[str]:
    config = manifest.get("dynamicHosts")
    if config is None:
        return []
    errors = []
    if manifest.get("api") != 2:
        errors.append("dynamicHosts 需要 api 为 2")
    if not isinstance(config, dict):
        return errors + ["dynamicHosts 须为对象"]
    mode = config.get("mode")
    if not isinstance(mode, str) or mode.strip().lower() not in DYNAMIC_HOST_MODES:
        errors.append("dynamicHosts.mode 须为 discovered 或 script")
        mode = ""
    else:
        mode = mode.strip().lower()
    maximum = config.get("max", 0)
    if type(maximum) is not int or maximum < 0 or maximum > DYNAMIC_HOST_MAX:
        errors.append(f"dynamicHosts.max 须为 0 到 {DYNAMIC_HOST_MAX} 的整数")
    https_only = config.get("httpsOnly", True)
    if not isinstance(https_only, bool):
        errors.append("dynamicHosts.httpsOnly 须为 true 或 false")
        https_only = True
    if "includeSubdomains" in config and not isinstance(config["includeSubdomains"], bool):
        errors.append("dynamicHosts.includeSubdomains 须为 true 或 false")
    sources = config.get("sources", [])
    if not string_list(sources):
        errors.append("dynamicHosts.sources 须为字符串数组")
        sources = []
    if mode == "script" and sources:
        errors.append("dynamicHosts 的 script 模式不能声明 sources")
    if mode == "discovered" and not sources:
        errors.append("dynamicHosts 的 discovered 模式须声明至少一个 sources")
    hosts = manifest.get("hosts", [])
    if string_list(hosts):
        for source in sources:
            problem = dynamic_source_problem(source, hosts, https_only)
            if problem is not None:
                errors.append(problem)
    return errors


def manifest_problems(manifest: dict, repo: str | None, tag: str | None, tag_must_match: bool = True) -> list[str]:
    errors = []
    module_id = manifest.get("id")
    if not isinstance(module_id, str) or not ID_PATTERN.match(module_id):
        errors.append("id 只能用小写字母、数字、下划线和连字符，以字母或数字开头，最长 32 个字符")
    elif repo is not None and repo != module_id:
        errors.append(f"仓库名 {repo} 须与模块标识 {module_id} 相同")
    if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
        errors.append("缺少 name")
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_PATTERN.match(version):
        errors.append("version 须为“主版本.次版本.修订号”，例如 1.0.0")
    elif tag is not None and tag_must_match and tag != "v" + version:
        errors.append(f"标签 {tag} 须为 v{version}")
    if not isinstance(manifest.get("description", ""), str):
        errors.append("description 须为字符串")
    if manifest.get("runtime") != "js":
        errors.append("runtime 须为 js")
    api = manifest.get("api")
    if type(api) is not int or api not in API_VERSIONS:
        errors.append("api 须为 " + " 或 ".join(str(version) for version in API_VERSIONS))
    if not isinstance(manifest.get("adult"), bool):
        errors.append("adult 须为 true 或 false")
    if "category" in manifest:
        category = manifest["category"]
        if not isinstance(category, str) or category not in CATEGORIES:
            errors.append("category 须为 " + "、".join(CATEGORIES) + " 之一")
    for field in ("hosts", "aliases", "hostSuffixes", "mediaAuthPaths"):
        if field in manifest and not string_list(manifest[field]):
            errors.append(f"{field} 须为字符串数组")
    errors += dynamic_hosts_problems(manifest)
    capabilities = manifest.get("capabilities", [])
    if not string_list(capabilities):
        errors.append("capabilities 须为字符串数组")
        capabilities = []
    for name in capabilities:
        if name not in CAPABILITIES:
            errors.append(f"未知的能力 {name}")
    if "coverDecrypt" in capabilities and manifest.get("api") != 2:
        errors.append("coverDecrypt 能力需要 api 为 2")
    for field in ("comic", "novel"):
        if field in manifest and not isinstance(manifest[field], bool):
            errors.append(f"{field} 须为 true 或 false")
        elif manifest.get(field) is True and field not in capabilities:
            errors.append(f"声明 {field} 时须同时声明 {field} 能力")
    if manifest.get("comic") is True and manifest.get("novel") is True:
        errors.append("comic 与 novel 不能同时声明")
    kinds = manifest.get("libraryKinds", [])
    if not isinstance(kinds, list):
        errors.append("libraryKinds 须为数组")
        kinds = []
    if len(kinds) > LIBRARY_KIND_LIMIT:
        errors.append(f"libraryKinds 最多 {LIBRARY_KIND_LIMIT} 个")
    if kinds and "library" not in capabilities:
        errors.append("声明 libraryKinds 时须同时声明 library 能力")
    seen_kinds = set()
    for kind in kinds:
        if not isinstance(kind, dict) or not isinstance(kind.get("id"), str) or not kind["id"].strip() \
                or not isinstance(kind.get("name"), str) or not kind["name"].strip() \
                or not isinstance(kind.get("style", ""), str) or kind["id"] in seen_kinds:
            errors.append("libraryKinds 的每一项须有 id 和 name，且 id 不重复")
            break
        seen_kinds.add(kind["id"])
    paths = manifest.get("mediaAuthPaths", [])
    if string_list(paths):
        if ("mediaAuth" in capabilities) != bool(paths):
            errors.append("mediaAuth 能力与 mediaAuthPaths 须同时声明")
        if any(not path.startswith("/") for path in paths):
            errors.append("mediaAuthPaths 的每一项须以 / 开头")
    rankings = manifest.get("rankings", [])
    seen = set()
    for ranking in rankings if isinstance(rankings, list) else [None]:
        key = ranking.get("id") if isinstance(ranking, dict) else None
        if not isinstance(key, str) or not key.strip() or not str(ranking.get("name", "")).strip() or key in seen:
            errors.append("rankings 的每一项须有 id 和 name，且 id 不重复")
            break
        seen.add(key)
    return errors


def code_problems(text: str) -> list[str]:
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > LINE_CHARS:
            errors.append(f"main.js 第 {number} 行超过 {LINE_CHARS} 个字符，不接受压缩或混淆过的代码")
            break
    node = shutil.which("node")
    if node is None:
        errors.append("找不到 node，无法检查 main.js 的语法")
        return errors
    with tempfile.TemporaryDirectory() as folder:
        wrapped = Path(folder) / ENTRY
        wrapped.write_text("(function(module, exports, host) {" + text + "\n})", encoding="utf-8")
        result = subprocess.run([node, "--check", str(wrapped)], capture_output=True, text=True, encoding="utf-8")
        if result.returncode != 0:
            errors.append("main.js 语法错误：\n" + (result.stderr or result.stdout).strip())
    return errors


def problems(manifest_raw: bytes, code_raw: bytes, repo: str | None = None, tag: str | None = None,
             tag_must_match: bool = True) -> list[str]:
    errors = []
    if len(manifest_raw) > MANIFEST_BYTES:
        errors.append(f"{MANIFEST} 超过 {MANIFEST_BYTES >> 10} KB")
    if len(code_raw) > ENTRY_BYTES:
        errors.append(f"{ENTRY} 超过 {ENTRY_BYTES >> 20} MB")
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        return errors + [f"{MANIFEST} 无法解析：{error}"]
    if not isinstance(manifest, dict):
        return errors + [f"{MANIFEST} 须为对象"]
    errors += manifest_problems(manifest, repo, tag, tag_must_match)
    try:
        text = code_raw.decode("utf-8")
    except UnicodeDecodeError:
        return errors + [f"{ENTRY} 须为 UTF-8 编码"]
    return errors + code_problems(text)


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 guoapp 站源模块")
    parser.add_argument("directory", type=Path, help="模块目录")
    parser.add_argument("--repo", help="仓库名，须与模块标识相同")
    parser.add_argument("--tag", help="发版标签，须为 v<版本号>")
    args = parser.parse_args()
    files = {}
    for name in (MANIFEST, ENTRY):
        path = args.directory / name
        if not path.is_file():
            print(f"缺少 {name}", file=sys.stderr)
            return 1
        files[name] = path.read_bytes()
    errors = problems(files[MANIFEST], files[ENTRY], args.repo, args.tag)
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
