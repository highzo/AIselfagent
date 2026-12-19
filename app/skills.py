"""技能加载与管理（SKILL.md 规范）。

支持两种形态，都是社区通用格式，所以 GitHub 上的技能包可以直接拿来：

    skills/tdd.md                 单文件
    skills/pdf/SKILL.md           目录式：还能带 REFERENCE.md、scripts/*.py

目录式是重点：Agent Skills 规范靠「正文只写主干、细节放在同级文件里」控制上下文，
正文里一句「详见 REFERENCE.md」，模型想看再去读。这叫渐进披露 ——
把 20 个技能全量塞进提示词的时代已经过去了。
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from . import config

_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)
# 子文件里这些是噪音，列出来只会浪费 token
_SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".zip", ".pdf",
                ".pyc", ".so", ".dll", ".exe"}
_MAX_FILES = 40
_MAX_FILE_READ = 60000


def _meta(text: str) -> tuple[dict, str]:
    meta: dict = {}
    body = text
    m = _FRONTMATTER.match(text)
    if m:
        for line in m.group(1).splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
        body = text[m.end():]
    return meta, body


def _list_files(root: Path) -> list[dict]:
    """技能目录里的附属文件。只报路径和小大，正文按需读。"""
    out = []
    try:
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.name == "SKILL.md":
                continue
            if p.suffix.lower() in _SKIP_SUFFIX:
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            out.append({"path": p.relative_to(root).as_posix(), "bytes": size})
            if len(out) >= _MAX_FILES:
                break
    except Exception:
        pass
    return out


def _parse(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = _meta(text)
    if path.name == "SKILL.md":                 # 目录式：id 用目录名
        sid = path.parent.name
        root = path.parent
    else:
        sid = path.stem
        root = None
    return {
        "id": sid,
        "name": meta.get("name") or sid,
        "description": meta.get("description") or "",
        "tags": [t.strip() for t in (meta.get("tags") or "").split(",") if t.strip()],
        # triggers 是「什么时候该用我」的触发词。中文任务里 tags 基本不会出现
        # （tag 都是英文），光靠 tag 匹配等于没有匹配 —— 见 _relevance 的注释。
        "triggers": [t.strip() for t in re.split(r"[,，、]", meta.get("triggers") or "")
                     if t.strip()],
        # high = 纪律类技能（闭环、写文件规范这种），预算不够时先保住它
        "priority": (meta.get("priority") or "normal").strip().lower(),
        "category": meta.get("category") or "general",
        "license": meta.get("license") or "",
        "allowed_tools": [t.strip() for t in (meta.get("allowed-tools") or "").split(",")
                          if t.strip()],
        "body": body.strip(),
        "chars": len(body),
        "path": str(path),
        "root": str(root) if root else "",
        "files": _list_files(root) if root else [],
    }


def all_skills() -> list[dict]:
    items: list[dict] = []
    base = config.SKILLS_DIR
    for p in sorted(base.glob("*.md")):
        try:
            items.append(_parse(p))
        except Exception:
            continue
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        f = d / "SKILL.md"
        if f.is_file():
            try:
                items.append(_parse(f))
            except Exception:
                continue
    return items


def get_skill(sid: str) -> dict | None:
    for s in all_skills():
        if s["id"] == sid:
            return s
    return None


def read_file(sid: str, rel: str) -> dict:
    """读技能自带的附属文件（REFERENCE.md / scripts/x.py 这类）。

    路径必须落在该技能目录内 —— 否则一句 "../../../.ssh/id_rsa" 就能把私钥读出来。
    """
    s = get_skill(sid)
    if not s:
        return {"ok": False, "output": f"没有技能 {sid}"}
    root = Path(s["root"] or Path(s["path"]).parent).resolve()
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return {"ok": False, "output": "只能读技能目录里的文件"}
    if not target.is_file():
        have = ", ".join(f["path"] for f in s["files"][:20]) or "（没有附属文件）"
        return {"ok": False, "output": f"没有这个文件。{sid} 里有：{have}"}
    if target.suffix.lower() in _SKIP_SUFFIX:
        return {"ok": False, "output": "这是二进制文件，直接用在具体工具里跑，不要读成文本"}
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return {"ok": False, "output": f"读不出来：{e}"}
    cut = len(text) > _MAX_FILE_READ
    return {"ok": True, "output": text[:_MAX_FILE_READ]
            + ("\n\n…（文件太长，已截断）" if cut else "")}


def list_skills(settings: dict) -> list[dict]:
    active = set(settings.get("active_skills") or [])
    out = []
    for s in all_skills():
        out.append({
            "id": s["id"], "name": s["name"], "description": s["description"],
            "tags": s["tags"], "triggers": s["triggers"], "priority": s["priority"],
            "category": s["category"], "chars": s["chars"],
            "files": len(s.get("files") or []),
            "active": s["id"] in active,
        })
    return out


def _relevance(s: dict, task: str) -> int:
    """这个技能跟当前任务有多相关。

    ★ 老版本的坑：只拿 name/tags/category 去任务里找，而 tag 全是英文
    （coding / testing / frontend），中文任务里一个都不会出现，于是所有技能
    相关度都是 0，排序退化成「短的前面」。结果最长的那几个 —— autoloop(3037 字)、
    build-project(1264 字) —— 每一轮都被预算挤掉，从来没进过上下文。
    现在加了 triggers（中英双语触发词），并且任务词也反查一遍。
    """
    if not task:
        return 0
    low = task.lower()
    score = 0
    for kw in (s.get("triggers") or []):
        kw = (kw or "").strip().lower()
        if len(kw) >= 2 and kw in low:
            score += 6
    for kw in [s["name"], *(s.get("tags") or []), s.get("category") or ""]:
        kw = (kw or "").strip()
        if len(kw) >= 2 and kw.lower() in low:
            score += 4
    # 任务里的词反查名字和描述（中文名如「需求拷问」很少被整词命中）
    head = ((s.get("name") or "") + (s.get("description") or "")[:200]).lower()
    for w in re.findall(r"[\u4e00-\u9fff]{2,4}|[a-zA-Z]{3,}", task):
        if w.lower() in head:
            score += 1
    return score


def build_skill_prompt(settings: dict, limit_chars: int = 3000, task: str = "",
                       max_full: int = 2) -> str:
    """把启用的技能拼进系统提示。

    以前是「按文件名顺序拼，超了就砍最后一个」——结果最后那个永远进不去，
    而且被砍的技能只剩半截正文，模型照着半截手册干活更容易出错。
    现在：按相关度排序 → 整篇放进 → 放不下的跳过 → 有余量再补短的。

    ★ 但「跳过」是在模型背后悄悄发生的：被跳过的技能模型完全不知道存在，
    用户却在设置里看到它是「已启用」。实测 25 个全开时，12 个从来没进过上下文
    （含 autoloop）。所以现在把没展开的列成一行提示 —— 只花几十个字，
    模型需要时能自己用 skill_use 加载回来。

    ★★ 2026-11-23：以前默认预算是 14000 字符，等于把几本手册整篇塞进提示词，
    光技能一栏就占 13.7k（系统提示总共 43k）。现在默认 4200，并且除纪律类
    技能外最多只展开 max_full 篇，其余全部走「目录 + skill_use 按需加载」。
    对模型来说信息没少（目录里的 description 一样能判断该不该用），
    但对小模型来说这 9k 的差别就是「能不能吃下」的差别。
    """
    active = set(settings.get("active_skills") or [])
    if not active:
        return ""
    items = [s for s in all_skills() if s["id"] in active and s["body"]]
    if not items:
        return ""
    # 纪律类技能（priority: high）先占位，剩下的按相关度，同分短的先上
    items.sort(key=lambda s: (s.get("priority") != "high",
                              -_relevance(s, task), len(s["body"])))

    chosen, total, full = [], 0, 0
    for s in items:
        if s.get("priority") != "high" and full >= max_full:
            continue
        if total + len(s["body"]) + 40 <= limit_chars:
            chosen.append(s)
            total += len(s["body"]) + 40
            full += 1

    if not chosen:
        return ""
    # 输出仍按「短→长」排，长的在后面，读起来像从通用到专门
    chosen.sort(key=lambda s: len(s["body"]))
    chunks = []
    for s in chosen:
        extra = ""
        if s.get("files"):
            names = ", ".join(f["path"] for f in s["files"][:8])
            extra = (f"\n（这个技能还带附属文件：{names}。"
                     f"正文让你「详见 XXX」时，用 skill_use id=\"{s['id']}/XXX\" 去读）")
        chunks.append(f"### Skill: {s['name']}\n{s['body']}{extra}")
    out = ("\n\n## ACTIVE SKILLS (follow these operating instructions)\n"
           + "\n\n".join(chunks))

    # 没展开的也要让模型知道存在，否则等于没启用。
    # 带上 description：目录本身就够模型判断「要不要 skill_use」，不必先塞全文。
    rest = [s for s in items if s not in chosen]
    if rest:
        out += ("\n## 已启用但本次未展开（相关时用 skill_use 加载正文，不要凭猜测做）\n"
                + "\n".join(
                    f"- {s['id']}：{s['name']}"
                    + (f" —— {s['description'][:50]}" if s.get("description") else "")
                    for s in rest))
    return out


def write_skill(sid: str, name: str, description: str, body: str,
                tags: str = "", category: str = "custom") -> dict:
    if not re.match(r"^[a-z0-9][a-z0-9\-_]{1,60}$", sid):
        raise ValueError("skill id 只能包含小写字母、数字、- 或 _")
    # 目录式技能（skills/<id>/SKILL.md，带 REFERENCE.md 那些）必须写回目录里。
    # 否则会在 skills/<id>.md 再生成一份同 id 的副本：all_skills 里两条同名，
    # 一条带附属文件、一条没有，用户改完看着"没生效"。
    folder = config.SKILLS_DIR / sid / "SKILL.md"
    path = folder if folder.is_file() else config.SKILLS_DIR / f"{sid}.md"
    # 界面上只让改 name/description/tags/body，但 triggers 和 priority 是路由要用的。
    # 不继承的话，用户在 UI 里保存一次，这个技能的触发词就静默消失了。
    old = get_skill(sid) or {}
    trig = ",".join(old.get("triggers") or [])
    prio = old.get("priority") or "normal"
    extra = f"triggers: {trig}\n" if trig else ""
    if prio and prio != "normal":
        extra += f"priority: {prio}\n"
    content = (f"---\nname: {name}\ndescription: {description}\n"
               f"tags: {tags}\ncategory: {category}\n{extra}---\n\n{body}\n")
    path.write_text(content, encoding="utf-8")
    return _parse(path)


def delete_skill(sid: str) -> bool:
    path = config.SKILLS_DIR / f"{sid}.md"
    if path.exists():
        path.unlink()
        return True
    folder = config.SKILLS_DIR / sid
    if folder.is_dir() and (folder / "SKILL.md").exists():
        shutil.rmtree(folder, ignore_errors=True)
        return True
    return False


# ---------------------------------------------------------------------------
# 从别处搬技能进来
# ---------------------------------------------------------------------------
def import_dir(src: Path, overwrite: bool = False, prefix: str = "") -> list[dict]:
    """把一个目录成批导入。三种布局都认：

        src/xxx/SKILL.md       → 每个子目录一个技能（anthropics/skills 就是这种）
        src/xxx.md             → 每个 md 一个技能
        src/SKILL.md           → 这个目录本身是一个技能
    """
    src = Path(src).expanduser().resolve()
    if not src.is_dir():
        raise ValueError(f"不是目录：{src}")
    config.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    done: list[dict] = []

    def take(folder: Path, sid: str) -> None:
        sid = prefix + sid
        if not re.match(r"^[a-z0-9][a-z0-9\-_]{1,60}$", sid):
            return
        dst = config.SKILLS_DIR / sid
        if dst.exists() and not overwrite:
            return
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(folder, dst)
        done.append({"id": sid, "files": sum(1 for _ in dst.rglob("*") if _.is_file())})

    if (src / "SKILL.md").is_file():
        take(src, prefix and src.name or src.name)
        return done
    for d in sorted(src.iterdir()):
        if d.is_dir() and (d / "SKILL.md").is_file():
            take(d, d.name)
        elif d.is_file() and d.suffix == ".md" and d.name.lower() != "readme.md":
            sid = d.stem.lower()
            if not re.match(r"^[a-z0-9][a-z0-9\-_]{1,60}$", prefix + sid):
                continue
            dst = config.SKILLS_DIR / f"{prefix}{sid}.md"
            if dst.exists() and not overwrite:
                continue
            shutil.copy2(d, dst)
            done.append({"id": f"{prefix}{sid}", "files": 1})
    return done
