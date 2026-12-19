"""Self-evolution: export experience, train/fine-tune local models, track runs."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import config, hardware, memory

DATA_DIR = config.TRAINING_DIR / "data"
OUT_DIR = config.TRAINING_DIR / "output"
LOG_DIR = config.TRAINING_DIR / "logs"
for _d in (DATA_DIR, OUT_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

_RUNS: dict[str, dict] = {}

TRAIN_DEPS = ["torch", "transformers", "datasets", "peft", "accelerate"]

# 用户只负责给 AI 取名字；什么时候练、怎么练由系统按数据量和硬件自己决定。
MIN_SAMPLES = 20          # 首批：攒够这么多就先练一次，让用户尽快看到成品
REPEAT_MIN = 12           # 之后每新增这么多条再练一轮
COOLDOWN = 1800           # 两轮之间至少隔 30 分钟，别在后台一直烧 CPU


def ai_name(settings: dict | None = None) -> str:
    settings = settings or config.load_settings()
    return (settings.get("ai_name") or "AIselfagent").strip()[:24] or "AIselfagent"


# ---------------------------------------------------------------------------
# Environment / catalog
# ---------------------------------------------------------------------------
def environment() -> dict:
    """Training readiness — checks the isolated .venv first, then system python."""
    from . import setup_env

    st = setup_env.status()
    mods = {m: bool((st.get("packages") or {}).get(m)) for m in
            ("transformers", "datasets", "peft", "accelerate")}
    mods["torch"] = bool(st["torch"]["version"])
    missing = [m for m in TRAIN_DEPS if not mods.get(m)]
    if not st["venv"]["exists"]:
        missing = list(TRAIN_DEPS)
    hw = hardware.detect()
    return {
        "modules": mods,
        "missing": missing,
        "ready": bool(st["ready"]),
        "install_hint": "点训练面板的「一键装训练环境」，自动建 venv 并安装" if missing else "",
        "venv": st["venv"],
        "torch": st["torch"],
        "plan": st["plan"],
        "hardware_tier": hw["tier"],
        "training": hw["training"],
        "python": st["venv"].get("python") or sys.version.split()[0],
        "system_python": sys.version.split()[0],
    }


def model_catalog() -> list[dict]:
    hw = hardware.detect()
    vram = hw.get("vram_gb", 0)
    ram = hw.get("ram_gb", 0)
    models = [
        {"id": "minimind-26m", "name": "MiniMind 26M", "params": "26M",
         "license": "Apache-2.0", "methods": ["from_scratch", "lora"],
         "min_vram_gb": 0, "min_ram_gb": 4, "source": "jingyaogong/minimind",
         "note": "从零训练的中文小模型，CPU 也能跑，适合验证自进化闭环。"},
        {"id": "minimind-108m", "name": "MiniMind 108M", "params": "108M",
         "license": "Apache-2.0", "methods": ["from_scratch", "lora"],
         "min_vram_gb": 2, "min_ram_gb": 8, "source": "jingyaogong/minimind",
         "note": "26M 的放大版，本机可做轻量从零训练。"},
        {"id": "nemotron-3.5-lightning", "name": "NEMOTRON 3.5 LIGHTNING",
         "params": "轻量（见模型卡）", "license": "NVIDIA Open Model License",
         "methods": ["lora"], "min_vram_gb": 8, "min_ram_gb": 24,
         "source": "NVIDIA Nemotron", "note": "商用可微调；具体参数与显存需求以 HuggingFace 模型卡为准。"},
        {"id": "qwen2.5-0.5b", "name": "Qwen2.5-0.5B-Instruct", "params": "0.5B",
         "license": "Apache-2.0", "methods": ["lora", "full"],
         "min_vram_gb": 2, "min_ram_gb": 6, "source": "Qwen/Qwen2.5-0.5B-Instruct",
         "note": "本机最稳的微调起点。"},
        {"id": "qwen2.5-1.5b", "name": "Qwen2.5-1.5B-Instruct", "params": "1.5B",
         "license": "Apache-2.0", "methods": ["lora"],
         "min_vram_gb": 4, "min_ram_gb": 10, "source": "Qwen/Qwen2.5-1.5B-Instruct",
         "note": "中文能力与成本平衡。"},
        {"id": "qwen2.5-3b", "name": "Qwen2.5-3B-Instruct", "params": "3B",
         "license": "Qwen License", "methods": ["lora"],
         "min_vram_gb": 6, "min_ram_gb": 16, "source": "Qwen/Qwen2.5-3B-Instruct",
         "note": "需要 6GB+ 显存。"},
        {"id": "qwen2.5-7b", "name": "Qwen2.5-7B-Instruct", "params": "7B",
         "license": "Qwen License", "methods": ["lora"],
         "min_vram_gb": 12, "min_ram_gb": 32, "source": "Qwen/Qwen2.5-7B-Instruct",
         "note": "4bit QLoRA 需要 12GB+ 显存。"},
        {"id": "llama-3.2-1b", "name": "Llama 3.2 1B", "params": "1B",
         "license": "Llama 3.2 Community", "methods": ["lora", "full"],
         "min_vram_gb": 4, "min_ram_gb": 10, "source": "meta-llama/Llama-3.2-1B-Instruct",
         "note": "需接受 Meta 许可。"},
        {"id": "gemma-2-2b", "name": "Gemma 2 2B", "params": "2B",
         "license": "Gemma Terms", "methods": ["lora"],
         "min_vram_gb": 6, "min_ram_gb": 12, "source": "google/gemma-2-2b-it",
         "note": "需接受 Google 许可。"},
        {"id": "deepseek-r1-distill-1.5b", "name": "DeepSeek-R1-Distill-Qwen-1.5B",
         "params": "1.5B", "license": "MIT", "methods": ["lora"],
         "min_vram_gb": 4, "min_ram_gb": 10,
         "source": "deepseek-ai/DeepSeek-R1-Distill-Qwen-1.5B",
         "note": "推理蒸馏模型，适合做 agent 决策微调。"},
    ]
    for m in models:
        m["fit"] = (vram >= m["min_vram_gb"] and ram >= m["min_ram_gb"])
        m["fit_label"] = "本机可跑" if m["fit"] else "显存/内存不足"
    return models


# ---------------------------------------------------------------------------
# Dataset export
# ---------------------------------------------------------------------------
# 脏样本会把模型教坏：工具标签、被截断的原始调用、复读段落，一律不进语料。
_BAD_MARKERS = ("<function=", "</function>", "<parameter=", "<tool_result", "</result>",
                "｜｜DSML｜｜", "<|im_start|>", "<|im_end|>", "<tool_call")


def _dirty(text: str) -> bool:
    if not text or len(text.strip()) < 4:
        return True
    if len(text) > 8000:
        return True
    if any(m in text for m in _BAD_MARKERS):
        return True
    # 模型抽风时会把同一段刷几十遍，这种样本只会让它更抽
    if len(text) > 300 and re.search(r"(.{6,80})\1{5,}", text):
        return True
    return False


def clean_pairs() -> tuple[list[dict], int]:
    """返回 (干净样本, 丢掉的数量)。"""
    raw = memory.export_pairs()
    # 优先只用「成功」的做法训练：失败的轨迹练进去只会让模型更会失败。
    # 成功经验不足 5 条时退回老办法，保证训练链路不断。关掉：settings.train_success_only=false
    try:
        from . import experience
        if config.load_settings().get("train_success_only", True):
            sft = [p for p in experience.export_sft()
                   if not _dirty(p.get("instruction", "")) and not _dirty(p.get("output", ""))]
            if len(sft) >= 5:
                return sft, len(raw)
    except Exception:
        pass
    keep = [p for p in raw
            if not _dirty(p.get("instruction", "")) and not _dirty(p.get("output", ""))]
    return keep, len(raw) - len(keep)


def export_dataset(settings: dict | None = None) -> dict:
    settings = settings or config.load_settings()
    pairs, dropped = clean_pairs()
    ts = time.strftime("%Y%m%d-%H%M%S")
    jsonl = DATA_DIR / f"dataset-{ts}.jsonl"
    with jsonl.open("w", encoding="utf-8") as f:
        for p in pairs:
            f.write(json.dumps({
                "messages": [
                    {"role": "user", "content": p["instruction"]},
                    {"role": "assistant", "content": p["output"]},
                ]
            }, ensure_ascii=False) + "\n")
    # plain-text corpus for from-scratch training
    txt = DATA_DIR / f"corpus-{ts}.txt"
    with txt.open("w", encoding="utf-8") as f:
        for p in pairs:
            f.write(p["instruction"] + "\n" + p["output"] + "\n\n")
    config.update_settings({"training": {"dataset_size": len(pairs), "last_export": ts}})
    memory.log_event("dataset_export", {"pairs": len(pairs), "dropped": dropped, "file": str(jsonl)})
    return {"pairs": len(pairs), "dropped": dropped, "raw": len(pairs) + dropped,
            "jsonl": str(jsonl), "corpus": str(txt), "ts": ts}


def list_datasets() -> list[dict]:
    out = []
    for p in sorted(DATA_DIR.glob("dataset-*.jsonl"), reverse=True):
        try:
            n = sum(1 for _ in p.open(encoding="utf-8"))
        except Exception:
            n = 0
        out.append({"name": p.name, "path": str(p), "rows": n,
                    "size": p.stat().st_size, "ts": p.stat().st_mtime})
    return out


# ---------------------------------------------------------------------------
# Training runs
# ---------------------------------------------------------------------------
def _log_path(run_id: str) -> Path:
    return LOG_DIR / f"{run_id}.log"


def start_run(kind: str, params: dict | None = None, settings: dict | None = None) -> dict:
    settings = settings or config.load_settings()
    params = params or {}
    env = environment()
    if not env["ready"]:
        return {"ok": False, "error": "训练依赖未安装",
                "missing": env["missing"], "install_hint": env["install_hint"]}

    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    log = _log_path(run_id)
    dataset = params.get("dataset") or ""
    if not dataset:
        datasets = list_datasets()
        if not datasets:
            return {"ok": False, "error": "还没有训练数据，请先导出数据集。"}
        dataset = datasets[0]["path"]

    from . import setup_env
    py = str(setup_env.venv_python() or sys.executable)

    if kind == "from_scratch":
        script = config.TRAINING_DIR / "train_from_scratch.py"
        cmd = [py, str(script),
               "--data", params.get("corpus") or _corpus_for(dataset),
               "--output", str(OUT_DIR / run_id),
               "--steps", str(int(params.get("steps", 400))),
               "--n_layer", str(int(params.get("n_layer", 4))),
               "--n_embd", str(int(params.get("n_embd", 128)))]
    else:
        script = config.TRAINING_DIR / "train_lora.py"
        cmd = [py, str(script),
               "--base", params.get("base", "Qwen/Qwen2.5-0.5B-Instruct"),
               "--data", dataset,
               "--output", str(OUT_DIR / run_id),
               "--epochs", str(params.get("epochs", 1)),
               "--batch", str(params.get("batch", 1)),
               "--lr", str(params.get("lr", 2e-4))]

    # -u：日志不缓冲，面板才能看见 step / loss 在动（不然要等 8KB 才刷一次）
    cmd.insert(1, "-u")

    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    fh = log.open("w", encoding="utf-8")
    proc = subprocess.Popen(cmd, cwd=str(config.TRAINING_DIR), stdout=fh,
                            stderr=subprocess.STDOUT, creationflags=flags)
    _RUNS[run_id] = {"proc": proc, "log": log, "kind": kind, "started": time.time(),
                     "params": params, "fh": fh}
    runs = list(settings.get("training", {}).get("runs", []))
    runs.insert(0, {"id": run_id, "kind": kind, "status": "running",
                    "started": time.time(), "log": str(log), "params": params,
                    "output": str(OUT_DIR / run_id)})
    config.update_settings({"training": {"runs": runs[:30]}})
    memory.log_event("training_start", {"run": run_id, "kind": kind, "params": params})
    return {"ok": True, "run_id": run_id, "log": str(log), "command": " ".join(cmd)}


def _corpus_for(dataset_path: str) -> str:
    p = Path(dataset_path)
    corpus = p.with_name(p.name.replace("dataset-", "corpus-")).with_suffix(".txt")
    return str(corpus if corpus.exists() else p)


_STEP_RE = re.compile(r"step\s+(\d+)\s*/\s*(\d+).*?loss\s+([0-9.]+)", re.I)
_LOSS_RE = re.compile(r"loss[ :]+([0-9.]+)", re.I)


def _progress(log: Path) -> dict:
    """从日志里抠出当前 step / 总步数 / loss，让界面能看见它在动。"""
    if not log.exists():
        return {}
    try:
        text = log.read_text(encoding="utf-8", errors="replace")[-30000:]
    except Exception:
        return {}
    steps = _STEP_RE.findall(text)
    if not steps:
        losses = _LOSS_RE.findall(text)
        return {"loss": float(losses[-1])} if losses else {}
    step, total, loss = steps[-1]
    return {"step": int(step), "steps": int(total), "loss": float(loss)}


def run_status(run_id: str) -> dict:
    info = _RUNS.get(run_id)
    log = _log_path(run_id)
    if info:
        log = info["log"]
    tail = ""
    if log.exists():
        try:
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-40:])
        except Exception:
            tail = ""
    prog = _progress(log)
    if info:
        code = info["proc"].poll()
        if code is None:
            status = "running"
        elif info.get("stopped"):
            status = "stopped"          # 用户自己按的停止，不算失败
        else:
            status = "completed" if code == 0 else "failed"
        if code is not None:
            try:
                info["fh"].close()
            except Exception:
                pass
        return {"id": run_id, "status": status, "exit_code": code,
                "log_tail": tail, **prog}
    # unknown process (server restarted) — infer from log
    return {"id": run_id, "status": "unknown", "exit_code": None,
            "log_tail": tail, **prog}


def stop_run(run_id: str) -> dict:
    info = _RUNS.get(run_id)
    if not info:
        return {"ok": False, "error": "该任务不在当前进程中（可能服务已重启）"}
    try:
        info["stopped"] = True
        info["proc"].terminate()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _has_artifact(run_id: str) -> bool:
    """产物落了盘就算练完——哪怕进程记录随重启一起丢了。"""
    d = OUT_DIR / run_id
    if not d.is_dir():
        return False
    try:
        return any(p.is_file() and p.stat().st_size > 0 for p in d.iterdir())
    except OSError:
        return False


def runs(settings: dict | None = None) -> list[dict]:
    settings = settings or config.load_settings()
    out = []
    for r in settings.get("training", {}).get("runs", []):
        st = run_status(r["id"])
        merged = dict(r)
        status = st["status"]
        if status == "unknown":
            # 进程没了（服务重启过）。存过产物说明它练完了，否则就是被中断
            if r.get("status") == "running":
                status = "completed" if _has_artifact(r["id"]) else "interrupted"
            else:
                status = r.get("status") or "unknown"
        merged["status"] = status
        merged["name"] = (r.get("params") or {}).get("name") or ""
        merged["auto"] = bool((r.get("params") or {}).get("auto"))
        for k in ("step", "steps", "loss"):
            if st.get(k) is not None:
                merged[k] = st[k]
        out.append(merged)
    return out


# ---------------------------------------------------------------------------
# Automatic training after work (self-evolution loop)
# ---------------------------------------------------------------------------
_AUTO_LOCK = threading.Lock()


def pending_samples(settings: dict | None = None) -> dict:
    """How much new experience has accumulated since the last training run."""
    settings = settings or config.load_settings()
    keep, dropped = clean_pairs()
    total, raw = len(keep), len(keep) + dropped
    trained = int((settings.get("training") or {}).get("trained_pairs") or 0)
    threshold = int(settings.get("auto_train_threshold") or MIN_SAMPLES)
    # 增量按「原始条数」算：清洗只是让样本更干净，不该把已经算过的进度抹掉
    return {"total": total, "raw": raw, "trained": trained,
            "pending": max(0, raw - trained), "threshold": threshold}


def _lora_base_for(vram: float) -> str:
    """显存越大越敢用大一点的基座；CPU 路径不走这里。"""
    if vram >= 16:
        return "Qwen/Qwen2.5-3B-Instruct"
    if vram >= 6:
        return "Qwen/Qwen2.5-1.5B-Instruct"
    return "Qwen/Qwen2.5-0.5B-Instruct"


def auto_plan(settings: dict | None = None) -> dict:
    """系统自己算：现在该不该练、练什么、练多久。

    用户不需要懂 LoRA / 从零训练 / 基座模型，这里直接给出结论和理由，
    前端只负责展示。判断依据：已经攒了多少经验、本机显存、环境是否就绪。
    """
    settings = settings or config.load_settings()
    hw = hardware.detect()
    vram = float(hw.get("vram_gb") or 0)
    p = pending_samples(settings)
    total, pending = p["total"], p["pending"]
    last = (settings.get("training") or {}).get("last_auto_run") or {}
    first = not last
    need = MIN_SAMPLES if first else REPEAT_MIN
    enough = total >= MIN_SAMPLES if first else pending >= REPEAT_MIN

    kind, base, steps, label = "wait", "", 0, ""
    if enough:
        # 一律走 LoRA。以前显存 <4GB 或样本 <80 条就退回「26M 从零训练」，
        # 那个规模学不会「规划 → 选工具 → 验收」，练到最后只是更会聊天。
        # 现在的下限是 0.5B：小、但至少认识中文、能读懂精简过的提示词。
        kind, base = "lora", _lora_base_for(vram)
        label = f"微调 {base.split('/')[-1]}"

    if not enough:
        gap = max(0, (MIN_SAMPLES - total) if first else (REPEAT_MIN - pending))
        reason = f"已攒 {total} 条经验，再攒 {gap} 条就自动开练"
    else:
        where = f"{vram:.0f}GB 显存" if vram >= 4 else "本机 CPU（会慢一些）"
        reason = f"{total} 条经验 · {where}，自动微调 {base.split('/')[-1]}"

    ready = environment()["ready"]
    if not ready and enough:
        reason += "。训练环境会在后台自动装好"

    return {
        "name": ai_name(settings),
        "kind": kind, "base": base, "steps": steps, "label": label,
        "reason": reason, "first": first, "need": need,
        "next_in": max(0, (MIN_SAMPLES - total) if first else (REPEAT_MIN - pending)),
        "total": total, "pending": pending, "trained": p["trained"],
        "ready": ready, "vram_gb": vram, "tier": hw.get("tier"),
    }


def auto_train_state(settings: dict | None = None) -> dict:
    settings = settings or config.load_settings()
    plan = auto_plan(settings)
    running = [r for r in runs(settings) if r.get("status") == "running"]
    return {
        **plan,
        "enabled": bool(settings.get("auto_train")),
        "running": bool(running),
        "current": running[0]["id"] if running else None,
        "last": (settings.get("training") or {}).get("last_auto_run"),
    }


def start_auto(settings: dict | None = None, manual: bool = False) -> dict:
    """按 auto_plan 的结论直接开练。manual=True 表示用户点了「现在练一次」。"""
    settings = settings or config.load_settings()
    plan = auto_plan(settings)
    if plan["total"] < 1:
        return {"ok": False, "error": "还没有经验可学：先让它干几件事。", "plan": plan}

    if plan["kind"] == "wait":
        if not manual:
            return {"ok": False, "skipped": plan["reason"], "plan": plan}
        # 手动「现在练一次」：样本还不够也练，但同样走 LoRA。
        # 从零训练留作显式选项（start_run("from_scratch")），不再自动触发。
        hw = hardware.detect()
        plan = dict(plan)
        plan["kind"] = "lora"
        plan["base"] = _lora_base_for(float(hw.get("vram_gb") or 0))
        plan["label"] = f"微调 {plan['base'].split('/')[-1]}"

    with _AUTO_LOCK:
        if any(r.get("status") == "running" for r in runs(settings)):
            return {"ok": False, "skipped": "已经有一轮在练了，等它练完", "plan": plan}

        if not plan["ready"]:
            from . import setup_env
            st = setup_env.status()
            if (st.get("state") or {}).get("status") not in ("starting", "running", "cancelling"):
                setup_env.start("auto")
            return {"ok": False, "installing": True,
                    "skipped": "训练环境正在后台安装，装好后会自动开练", "plan": plan}

        try:
            exported = export_dataset(settings)
        except Exception as e:
            return {"ok": False, "error": f"整理训练数据失败：{e}", "plan": plan}

        params = {"dataset": exported["jsonl"], "auto": True,
                  "name": plan["name"], "pairs": exported["pairs"]}
        if plan["kind"] == "from_scratch":
            params.update({"corpus": exported["corpus"], "steps": plan["steps"],
                           "n_layer": 4, "n_embd": 128})
        else:
            params.update({"base": plan["base"], "epochs": 1, "batch": 1})

        res = start_run(plan["kind"], params, settings)
        if res.get("ok"):
            config.update_settings({"training": {
                "trained_pairs": exported["raw"],
                "last_auto_run": {"run_id": res["run_id"], "ts": time.time(),
                                  "pairs": exported["pairs"], "kind": plan["kind"],
                                  "base": plan["base"] or "tiny-gpt",
                                  "name": plan["name"]},
            }})
            memory.log_event("auto_train", {"run": res["run_id"], "pairs": exported["pairs"],
                                            "kind": plan["kind"], "name": plan["name"]})
        res["plan"] = plan
        return res


def maybe_auto_train(settings: dict | None = None) -> dict:
    """Called after a task finishes. Never raises; returns what it decided."""
    settings = settings or config.load_settings()
    if not settings.get("auto_train"):
        return {"ok": False, "skipped": "自动训练未开启"}
    plan = auto_plan(settings)
    if plan["kind"] == "wait":
        return {"ok": False, "skipped": plan["reason"], "plan": plan}
    last = ((settings.get("training") or {}).get("last_auto_run") or {}).get("ts") or 0
    if last and time.time() - last < COOLDOWN:
        return {"ok": False, "skipped": "刚练过一轮，过一会儿再练", "plan": plan}
    return start_auto(settings)
