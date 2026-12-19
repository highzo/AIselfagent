"""GitHub skill marketplace: search repos, download and install SKILL.md packs.

Only reads public repos over HTTPS, never executes downloaded code. Every file
is size-capped and written into skills/ as plain markdown.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import config, skills

API = "https://api.github.com"
UA = "AIselfagent/1.1 (local desktop app)"
MAX_ZIP_BYTES = 30 * 1024 * 1024
MAX_SKILLS_PER_REPO = 40
MAX_SKILL_BYTES = 200 * 1024

_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)


class MarketError(Exception):
    pass


def _token() -> str:
    env = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if env:
        return env
    try:
        return (config.load_settings().get("github_token") or "").strip()
    except Exception:
        return ""


def _headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "User-Agent": UA}
    tok = _token()
    if tok:
        h["Authorization"] = "Bearer " + tok
    return h


def _gh_json(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers=_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        low = body.lower()
        if e.code in (403, 429) and ("rate limit" in low or "abuse" in low):
            raise MarketError(
                "GitHub 搜索被限流了：未登录每小时 60 次。填一个 GitHub Token 可以提到 5000 次。"
            ) from None
        if e.code == 404:
            raise MarketError("仓库不存在或不是公开仓库。") from None
        raise MarketError(f"GitHub HTTP {e.code}: {body}") from None
    except urllib.error.URLError as e:
        raise MarketError(f"连不上 GitHub：{e.reason}") from None


def _download(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(MAX_ZIP_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise MarketError(f"下载失败 HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise MarketError(f"下载失败：{e.reason}") from None
    if len(data) > MAX_ZIP_BYTES:
        raise MarketError("仓库压缩包超过 30MB，已放弃（避免误装大仓库）。")
    return data


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
_NOISE = re.compile(
    r"awesome[- ]?list|roadmap|interview|coding-interview|cheat ?sheet|free-programming|"
    r"public-apis|study-plan|tutorial-list", re.I)
_SKILLY = re.compile(r"skill", re.I)


def _looks_like_skill_repo(repo: dict) -> bool:
    name = (repo.get("name") or "")
    desc = (repo.get("description") or "")
    topics = " ".join(repo.get("topics") or [])
    if _NOISE.search(name) or _NOISE.search(desc):
        return False
    return bool(_SKILLY.search(name) or _SKILLY.search(desc) or _SKILLY.search(topics))


def _search_once(query_str: str, per_page: int) -> list[dict]:
    url = (f"{API}/search/repositories?q={urllib.parse.quote(query_str)}"
           f"&sort=stars&order=desc&per_page={per_page}")
    return _gh_json(url).get("items", [])


def search(query: str = "", limit: int = 8) -> list[dict]:
    q = (query or "").strip()
    limit = max(1, min(limit, 20))
    # Two passes at most: keyword search first, topic search as a fallback.
    passes = ([f"{q} in:name,description"] if q else ["topic:claude-skills"])
    if q:
        passes.append(f"{q} topic:agent-skills")

    items: list[dict] = []
    seen: set[str] = set()
    for idx, query_str in enumerate(passes):
        try:
            batch = _search_once(query_str, limit * 2)
        except MarketError:
            if items:
                break
            raise
        for repo in batch:
            full = repo.get("full_name") or ""
            if not full or full in seen or not _looks_like_skill_repo(repo):
                continue
            seen.add(full)
            items.append(repo)
        if len(items) >= limit:
            break
    if not items and not q:
        # empty query: fall back to the plain topic listing
        for repo in _search_once("topic:claude-skills", limit * 2):
            full = repo.get("full_name") or ""
            if full and full not in seen:
                seen.add(full)
                items.append(repo)

    out = []
    for repo in items[:limit]:
        out.append({
            "repo": repo.get("full_name"),
            "name": repo.get("name"),
            "owner": (repo.get("owner") or {}).get("login"),
            "description": (repo.get("description") or "").strip(),
            "stars": repo.get("stargazers_count", 0),
            "updated": (repo.get("updated_at") or "")[:10],
            "url": repo.get("html_url"),
            "topics": repo.get("topics") or [],
            "license": ((repo.get("license") or {}).get("spdx_id") or ""),
        })
    return out


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------
def _slug(text: str, limit: int = 28) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:limit] or "skill"


def _parse_front(text: str) -> tuple[dict, str]:
    meta: dict = {}
    body = text
    m = _FRONTMATTER.match(text)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip().lower()] = v.strip().strip('"').strip("'")
        body = text[m.end():]
    return meta, body.strip()


def _clean(text: str) -> str:
    # keep it printable, drop NULs from odd files
    return text.replace("\x00", "").replace("\r\n", "\n")


def _install_text(text: str, fallback_name: str, source: str) -> dict:
    meta, body = _parse_front(_clean(text))
    if not body.strip():
        raise MarketError("这个 SKILL.md 是空的。")
    name = (meta.get("name") or fallback_name).strip()[:80]
    desc = (meta.get("description") or "").strip()
    if not desc:
        for line in body.splitlines():
            line = line.strip().lstrip("#").strip()
            if line and not line.startswith("---"):
                desc = line[:160]
                break
    tags = meta.get("tags") or "github,imported"
    return {"name": name, "description": desc, "body": body[:MAX_SKILL_BYTES], "tags": tags,
            "source": source}


def install(repo: str, subpath: str = "") -> dict:
    """装一个仓库里的所有 SKILL.md。

    两条路，先快后稳：
      1. 下整个仓库的 zip（一次请求，最省事）
      2. 走 GitHub API：列文件树 → 逐个取 SKILL.md（国内网络下 codeload
         经常整个连不上，但 api.github.com 通常还通）
    两条都不行才报错，并且把两次的原因都说出来 —— 只说「下载失败」，
    用户没法判断是网络、仓库还是我们的问题。
    """
    repo = normalize_repo(repo)
    info = _gh_json(f"{API}/repos/{repo}")
    branch = info.get("default_branch") or "main"
    html_url = info.get("html_url") or f"https://github.com/{repo}"
    try:
        return _install_zip(repo, branch, html_url, subpath)
    except MarketError as e:
        zip_err = str(e)
    try:
        r = _install_api(repo, branch, html_url, subpath)
        r["via"] = "api"
        return r
    except MarketError as e2:
        raise MarketError(
            f"这个仓库没装成。压缩包方式：{zip_err}；接口方式：{e2}。"
            "网络到 GitHub 不稳时过一会儿再试，或者点「打开发布者仓库」自己 clone。") from None


def _persist(repo: str, html_url: str, branch: str,
             docs: list[tuple[str, str]]) -> dict:
    """把 (路径, 正文) 写进技能库。两条下载路共用这一段，避免行为不一致。"""
    owner, short = repo.split("/", 1)
    prefix = "gh-" + _slug(owner, 14) + "-" + _slug(short, 16)
    installed, skipped, existing = [], [], []
    for path, text in docs:
        folder = path.rsplit("/", 2)[-2] if path.count("/") >= 2 else short
        try:
            item = _install_text(text, fallback_name=folder,
                                 source=f"{html_url}/blob/{branch}/{path}")
        except MarketError as e:
            skipped.append(f"{path}: {e}")
            continue
        sid = f"{prefix}-{_slug(folder)}"[:56]
        # 同一个按钮点两次不该产生两份技能（以前会生成 xxx-2.md）
        if (config.SKILLS_DIR / f"{sid}.md").exists():
            existing.append(item["name"])
            continue
        try:
            skills.write_skill(sid, item["name"], item["description"], item["body"],
                               tags=item["tags"], category="github")
        except ValueError as e:
            skipped.append(f"{path}: {e}")
            continue
        installed.append({"id": sid, "name": item["name"], "source": item["source"]})

    if not installed and existing:
        return {"repo": repo, "url": html_url, "branch": branch, "installed": [],
                "existing": existing, "skipped": skipped[:5], "total_found": len(docs)}
    if not installed:
        raise MarketError("找到了 SKILL.md，但都没能解析成功。"
                          + ("；" + "；".join(skipped[:2]) if skipped else ""))
    return {"repo": repo, "url": html_url, "branch": branch, "installed": installed,
            "existing": existing, "skipped": skipped[:5], "total_found": len(docs)}


def _skill_paths(names: list[str], subpath: str) -> list[str]:
    out = [n for n in names if n.lower().endswith("skill.md")]
    if subpath:
        sub = subpath.strip("/").lower()
        out = [n for n in out if sub in n.lower()]
    return sorted(out)


def _install_zip(repo: str, branch: str, html_url: str, subpath: str) -> dict:
    zip_url = (f"https://codeload.github.com/{repo}/zip/refs/heads/"
               f"{urllib.parse.quote(branch)}")
    raw = _download(zip_url)
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise MarketError("下载到的不是有效的压缩包。") from None

    names = _skill_paths(zf.namelist(), subpath)
    if not names:
        raise MarketError("这个仓库里没有 SKILL.md（可能只是技能索引或应用源码）。")

    docs, skipped = [], []
    for path in names[:MAX_SKILLS_PER_REPO]:
        try:
            docs.append((path, zf.read(path).decode("utf-8", "replace")))
        except Exception as e:
            skipped.append(f"{path}: {e}")
    r = _persist(repo, html_url, branch, docs)
    r["skipped"] = (skipped + r["skipped"])[:5]
    return r


def _install_api(repo: str, branch: str, html_url: str, subpath: str) -> dict:
    """压缩包下不动时的退路。列树 1 次 + 每个文件 1 次，所以限 8 个。"""
    tree = _gh_json(f"{API}/repos/{repo}/git/trees/{urllib.parse.quote(branch)}?recursive=1")
    paths = _skill_paths([n.get("path") or "" for n in (tree.get("tree") or [])], subpath)
    if not paths:
        raise MarketError("这个仓库里没有 SKILL.md（可能只是技能索引或应用源码）。")

    docs, skipped = [], []
    for path in paths[:8]:
        try:
            doc = _gh_json(f"{API}/repos/{repo}/contents/"
                           f"{urllib.parse.quote(path)}?ref={urllib.parse.quote(branch)}")
            if int(doc.get("size") or 0) > MAX_SKILL_BYTES:
                skipped.append(f"{path}: 超过 200KB")
                continue
            content = doc.get("content") or ""
            if doc.get("encoding") != "base64" or not content:
                skipped.append(f"{path}: 接口没返回内容")
                continue
            docs.append((path, base64.b64decode(content).decode("utf-8", "replace")))
        except MarketError as e:
            skipped.append(f"{path}: {e}")
        except Exception as e:
            skipped.append(f"{path}: {e}")
    r = _persist(repo, html_url, branch, docs)
    r["skipped"] = (skipped + r["skipped"])[:5]
    return r


def install_url(url: str) -> dict:
    """Install a single SKILL.md from a raw/https URL."""
    url = (url or "").strip()
    if not url.lower().startswith("https://"):
        raise MarketError("链接必须以 https:// 开头。")
    if url.lower().endswith(".zip"):
        raise MarketError("请填仓库地址或 SKILL.md 链接，不是压缩包。")
    text = _download(url).decode("utf-8", "replace")
    if len(text) > MAX_SKILL_BYTES:
        raise MarketError("文件太大（>200KB），不像一个技能文件。")
    item = _install_text(text, fallback_name="imported-skill", source=url)
    sid = _unique_id(_slug(item["name"], 40)[:56] or "imported-skill")
    skills.write_skill(sid, item["name"], item["description"], item["body"],
                       tags=item["tags"], category="github")
    return {"installed": [{"id": sid, "name": item["name"], "source": url}], "skipped": []}


def normalize_repo(text: str) -> str:
    t = (text or "").strip()
    if not t:
        raise MarketError("请填仓库地址，例如 owner/repo")
    m = re.search(r"github\.com/([^/\s]+)/([^/\s#?]+)", t)
    if m:
        repo = f"{m.group(1)}/{m.group(2)}"
    else:
        repo = t
    repo = repo.strip("/")
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
        raise MarketError("仓库格式不对，应为 owner/repo 或 https://github.com/owner/repo")
    return repo


def _unique_id(base: str) -> str:
    taken = {s["id"] for s in skills.all_skills()}
    if base not in taken:
        return base
    i = 2
    while f"{base}-{i}" in taken:
        i += 1
    return f"{base}-{i}"
