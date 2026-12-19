# -*- coding: utf-8 -*-
"""把 skillstore.highzo.top 收录的仓库同步成一份本地快照。

为什么同步成文件、不是每次启动去拉：
  · 那个站有 1.5 万条，翻完要一百多次请求。装个软件第一次启动就卡两分钟，不能忍。
  · 外站挂了 / 改了接口，我们的目录不能跟着一起挂。

所以：跑这个脚本生成 `app/skillstore_snapshot.json`（进仓库），
播种时读本地文件，零网络。要更新就再跑一次。

用法：
    python scripts/sync_skillstore.py            # 全量
    python scripts/sync_skillstore.py --max 2000 # 只取前 2000 条（调试用）
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "app" / "skillstore_snapshot.json"
API = "https://skillstore.highzo.top/api/v1/skills"
SIZE = 100

# 他们的分类 → 我们的 18 类（见 app/skillcats.py）。
# 对不上的落到 other，宁可归错也不要丢。
CAT_MAP = {
    "agent": "agent", "robot": "robot", "device": "device", "mcp": "mcp",
    "prompt": "prompt", "coding": "coding", "devtool": "tools", "image": "image",
    "video": "video", "audio": "audio", "data": "data", "rag": "rag",
    "automation": "automation", "writing": "writing", "llm": "llm",
    "model": "finetune", "finetune": "finetune", "neuro": "science",
    "science": "science", "other": "other",
}


def _get(page: int, timeout: int = 25) -> dict:
    u = API + "?" + urllib.parse.urlencode({"size": SIZE, "page": page})
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(u, timeout=timeout) as r:
                return json.loads(r.read())
        except Exception as e:  # 网络抖一下就重试，别整锅倒掉
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"第 {page} 页拉不下来：{last}")


def main() -> int:
    cap = 0
    for i, a in enumerate(sys.argv[1:]):
        if a == "--max":
            cap = int(sys.argv[i + 2])

    first = _get(1)
    total = int(first.get("total") or 0)
    pages = (total + SIZE - 1) // SIZE
    if cap:
        pages = min(pages, (cap + SIZE - 1) // SIZE)
    print(f"对方共 {total} 条，准备翻 {pages} 页")

    seen: set[str] = set()
    items: list[list] = []
    bad = 0
    for p in range(1, pages + 1):
        try:
            d = first if p == 1 else _get(p)
        except RuntimeError as e:
            print("  ", e)
            bad += 1
            continue
        for it in d.get("items") or []:
            repo = str(it.get("repo") or "").strip()
            if "github.com/" not in repo:
                continue
            slug = repo.split("github.com/")[-1].strip("/").removesuffix(".git").lower()
            if not slug or slug in seen:
                continue
            seen.add(slug)
            name = (it.get("name_zh") or it.get("name") or slug.split("/")[-1]).strip()
            tagline = str(it.get("tagline") or "").strip()
            if not tagline:
                continue
            cat = CAT_MAP.get(str(it.get("category") or "").lower(), "other")
            tags = ",".join((it.get("tags") or [])[:3])
            items.append([
                cat, name[:60], "https://github.com/" + slug,
                int(it.get("stars") or 0), tagline[:120], tags[:60],
                str(it.get("lang") or "")[:20], str(it.get("license") or "")[:20],
                str(it.get("updated") or "")[:10],
            ])
        if p % 20 == 0 or p == pages:
            print(f"  第 {p}/{pages} 页，累计 {len(items)} 条")

    items.sort(key=lambda x: -x[3])
    OUT.write_text(json.dumps({
        "source": "https://skillstore.highzo.top",
        "synced": time.strftime("%Y-%m-%d %H:%M"),
        "total": len(items),
        # 字段顺序固定，播种端按位取：cat name repo stars tagline tags lang license updated
        "items": items,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    dist: dict[str, int] = {}
    for x in items:
        dist[x[0]] = dist.get(x[0], 0) + 1
    print(f"\n写入 {OUT.relative_to(ROOT)}：{len(items)} 条，{OUT.stat().st_size/1048576:.1f} MB")
    print("分类分布：", dict(sorted(dist.items(), key=lambda kv: -kv[1])))
    if bad:
        print(f"有 {bad} 页没拉到（已跳过，下次再跑会补上）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
