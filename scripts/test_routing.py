# -*- coding: utf-8 -*-
"""模型轮换 / 自动切换 / 失败冷却 的验收。

验的不是「配置写进去了」，是四件真事：
  1. 正常情况走主力（agnes）；
  2. 主力 key 坏掉 → 真的落到别家，且把整段回复拿回来（不是只报错）；
  3. 主力刚挂 → 下一轮**不再先撞它**（这是「每次都卡两分钟」的根因）；
  4. 它恢复之后 → 冷却自动解除，重新当主力。

跑完会把自己造成的冷却记录清掉，不留副作用。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, providers  # noqa: E402

ok_n = fail_n = 0


def ok(cond, label, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
    else:
        fail_n += 1
        print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
    return cond


def order_of(s):
    base = s["active_provider"]
    return [p for p, _m in providers._failover_order(s, base, s["active_model"])]


def main() -> int:
    s = config.load_settings()
    base = s["active_provider"]
    print(f"主力: {base} / {s['active_model']}")
    print(f"有 key 的家: {[p['id'] for p in providers.provider_list(s) if p['has_key']]}")

    print("\n=== 1. 正常一轮：走主力 ===")
    try:
        r = providers.complete([{"role": "user", "content": "只回两个字：在。"}],
                               settings=s, max_tokens=32)
        ok(r.get("provider") and r.get("text"), "拿到了正文",
           f"{r.get('provider')} / {r.get('model')} -> {str(r.get('text'))[:20]!r}")
        ok(not r.get("failover"), "没有多余的换家提示")
    except Exception as e:                                    # noqa: BLE001
        ok(False, "正常一轮失败", f"{type(e).__name__}: {str(e)[:120]}")

    print("\n=== 2. 主力 key 坏掉：应该落到别家，并且如实说 ===")
    bad = copy.deepcopy(s)
    bad["providers"].setdefault(base, {})["api_key"] = "sk-this-key-is-broken-000"
    got = None
    try:
        r2 = providers.complete([{"role": "user", "content": "只回两个字：在。"}],
                                settings=bad, max_tokens=32)
        got = r2
        ok(r2.get("provider") and r2.get("text"), "换家之后照样拿到正文",
           f"{r2.get('provider')} / {r2.get('model')}")
        ok(r2.get("failover_from") == base, "说明是从哪家换过来的", str(r2.get("failover"))[:80])
    except Exception as e:                                    # noqa: BLE001
        ok(False, "没有任何一家能顶上", f"{type(e).__name__}: {str(e)[:140]}")

    print("\n=== 3. 刚挂过的主力：下一轮不该再排第一 ===")
    left = providers.cooldown_left(base)
    ok(left > 0, "主力已进冷却", f"剩 {left:.0f}s")
    order = order_of(s)
    ok(bool(order) and order[0] != base, "下一轮第一个不再是它",
       " -> ".join(order[:4]))
    # 冷却中的家必须还在名单里（只是排后面）：全挂的时候还得靠它
    ok(base in order, "它仍在候选名单里（只是排在后面）")

    print("\n=== 4. 恢复后自动解封 ===")
    providers.note_success(base)
    ok(providers.cooldown_left(base) == 0, "冷却已解除")
    ok(order_of(s)[0] == base, "又回到当主力")

    print("\n=== 5. round_robin：确实在换人 ===")
    rr = copy.deepcopy(s)
    rr["routing_strategy"] = "round_robin"
    seen = [order_of(rr)[0] for _ in range(4)]
    ok(len(set(seen)) >= 2, "几轮下来主力不是同一个", " -> ".join(seen))

    print("\n=== 6. 健康度报表 ===")
    rep = providers.health_report(s)
    ok(bool(rep) and any(x["has_key"] for x in rep),
       "报表说得出谁有 key / 谁在冷却",
       ", ".join(f"{x['name']}{'（冷却）' if x['cooling'] else ''}" for x in rep[:4]))

    # 清场：这次测试往共享的 provider_health.json 里写过记录，不能留给线上服务
    providers._load_health()
    for pid in list(providers._HEALTH):
        providers._HEALTH[pid].pop("until", None)
        providers._HEALTH[pid].pop("reason", None)
    providers._save_health()

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
