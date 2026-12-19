"""Run a trained artifact so the app can actually talk to it.

Two kinds of artifacts live under training/output/<run_id>/:

  tinylm.pt            from-scratch tiny GPT (char level, CPU friendly)
  adapter_config.json  LoRA adapter on top of a base instruct model

The app calls this file with the training venv's python, one process per
request, and reads a single JSON line from stdout. Everything noisy goes to
stderr so the protocol stays clean.

    python infer.py --artifact training/output/<run_id> \
                    --messages req.json --max-new 200 --temperature 0.8
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def _log(*a) -> None:
    print(*a, file=sys.stderr, flush=True)


def _read_messages(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("messages") or []
    out = []
    for m in data or []:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant", "system"):
            out.append({"role": m["role"], "content": str(m.get("content") or "")})
    return out


def _last_user(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m["role"] == "user":
            return m["content"]
    return ""


# ---------------------------------------------------------------------------
# from-scratch tiny GPT
# ---------------------------------------------------------------------------
def run_tiny(artifact: str, prompt: str, max_new: int, temperature: float,
             top_k: int) -> str:
    import torch
    import torch.nn.functional as F
    from train_from_scratch import TinyGPT  # 与本文件同目录

    path = os.path.join(artifact, "tinylm.pt")
    ckpt = torch.load(path, map_location="cpu", weights_only=False)
    ck = ckpt.get("args") or {}
    stoi = ckpt["stoi"]
    itos = ckpt["itos"]
    block = int(ck.get("block", 128) or 128)
    model = TinyGPT(len(stoi), int(ck.get("n_layer", 4)), int(ck.get("n_head", 4)),
                    int(ck.get("n_embd", 128)), block)
    model.load_state_dict(ckpt["model"])
    model.eval()

    # 只喂它认识的字符；一个都不认识就给个空格起头
    ids = [stoi[c] for c in prompt if c in stoi]
    if not ids:
        ids = [stoi.get(" ", 0)]
    ctx = torch.tensor([ids[-block:]], dtype=torch.long)

    out_ids: list[int] = []
    out: list[str] = []
    with torch.no_grad():
        for _ in range(max(0, max_new)):
            logits, _ = model(ctx[:, -block:])
            step_logits = logits[:, -1, :].clone()
            # 小模型很容易卡在同一个字上，给最近出现过的 token 降权
            for tok_id in set(out_ids[-24:]):
                step_logits[0, tok_id] /= 1.35
            step_logits = step_logits / max(0.05, temperature)
            if top_k and top_k > 0:
                k = min(top_k, step_logits.size(-1))
                v, _ = torch.topk(step_logits, k)
                step_logits = step_logits.masked_fill(step_logits < v[:, [-1]], float("-inf"))
            probs = F.softmax(step_logits, dim=-1)
            nxt = torch.multinomial(probs, 1)
            tid = int(nxt)
            out_ids.append(tid)
            out.append(itos[tid])
            ctx = torch.cat([ctx, nxt], dim=1)
            # 连续换行就到头了，别一直吐
            if "".join(out[-3:]) == "\n\n\n":
                break
    return "".join(out).strip()


# ---------------------------------------------------------------------------
# LoRA adapter on a base instruct model
# ---------------------------------------------------------------------------
def run_lora(artifact: str, messages: list[dict], max_new: int,
             temperature: float) -> str:
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    cfg = {}
    try:
        with open(os.path.join(artifact, "adapter_config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        pass
    base = cfg.get("base_model_name_or_path") or "Qwen/Qwen2.5-0.5B-Instruct"
    _log(f"[infer] base={base}")

    tok = AutoTokenizer.from_pretrained(base, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(
        base, trust_remote_code=True,
        torch_dtype=(torch.float16 if torch.cuda.is_available() else torch.float32),
        device_map="auto" if torch.cuda.is_available() else None,
    )
    model = PeftModel.from_pretrained(model, artifact)
    model.eval()

    if getattr(tok, "chat_template", None):
        text = tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    else:
        text = "\n".join(f"{m['role']}: {m['content']}" for m in messages) + "\nassistant:"

    ids = tok(text, return_tensors="pt").to(model.device)
    with torch.no_grad():
        out = model.generate(**ids, max_new_tokens=max(16, max_new),
                             do_sample=temperature > 0.05,
                             temperature=max(0.05, temperature),
                             top_p=0.9, repetition_penalty=1.05,
                             pad_token_id=tok.eos_token_id)
    gen = out[0][ids["input_ids"].shape[1]:]
    return tok.decode(gen, skip_special_tokens=True).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifact", required=True)
    ap.add_argument("--messages", default="")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--max-new", type=int, default=200)
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--top-k", type=int, default=40)
    args = ap.parse_args()

    messages = _read_messages(args.messages) if args.messages else []
    prompt = args.prompt or _last_user(messages)
    artifact = os.path.abspath(args.artifact)
    if not os.path.isdir(artifact):
        print(json.dumps({"ok": False, "error": f"产物目录不存在: {artifact}"},
                         ensure_ascii=False))
        return 2

    try:
        if os.path.exists(os.path.join(artifact, "tinylm.pt")):
            text = run_tiny(artifact, prompt, args.max_new, args.temperature, args.top_k)
            kind = "from_scratch"
        elif os.path.exists(os.path.join(artifact, "adapter_config.json")):
            if not messages:
                messages = [{"role": "user", "content": prompt}]
            text = run_lora(artifact, messages, args.max_new, args.temperature)
            kind = "lora"
        else:
            print(json.dumps({"ok": False, "error": "这个目录里没有可用的模型产物"},
                             ensure_ascii=False))
            return 2
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"},
                         ensure_ascii=False))
        return 1

    print(json.dumps({"ok": True, "kind": kind, "text": text}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
