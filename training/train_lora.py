"""LoRA / QLoRA fine-tuning entry point for AIselfagent.

Requires: torch transformers datasets peft accelerate
Example:
  python train_lora.py --base Qwen/Qwen2.5-0.5B-Instruct \
      --data data/dataset-xxx.jsonl --output output/run --epochs 1
"""
from __future__ import annotations

import argparse
import json
import os


def load_pairs(path: str):
    pairs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            msgs = obj.get("messages") or []
            if len(msgs) >= 2:
                pairs.append(msgs)
    return pairs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="Qwen/Qwen2.5-0.5B-Instruct")
    ap.add_argument("--data", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--batch", type=int, default=1)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--max_len", type=int, default=512)
    args = ap.parse_args()

    import torch
    from datasets import Dataset
    from peft import LoraConfig, get_peft_model
    from transformers import (AutoModelForCausalLM, AutoTokenizer,
                              DataCollatorForLanguageModeling, Trainer,
                              TrainingArguments)

    print(f"[AIselfagent] base={args.base}")
    print(f"[AIselfagent] cuda={torch.cuda.is_available()}")
    pairs = load_pairs(args.data)
    print(f"[AIselfagent] pairs={len(pairs)}")
    if not pairs:
        raise SystemExit("数据集为空")

    tok = AutoTokenizer.from_pretrained(args.base, trust_remote_code=True)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    def to_text(msgs):
        try:
            return tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=False)
        except Exception:
            return "\n".join(f"{m['role']}: {m['content']}" for m in msgs)

    texts = [to_text(m) for m in pairs]

    def tokenize(batch):
        enc = tok(batch["text"], truncation=True, max_length=args.max_len, padding="max_length")
        enc["labels"] = [list(t) for t in enc["input_ids"]]
        return enc

    ds = Dataset.from_dict({"text": texts}).map(tokenize, batched=True, remove_columns=["text"])

    dtype = torch.float16 if torch.cuda.is_available() else torch.float32
    model = AutoModelForCausalLM.from_pretrained(args.base, trust_remote_code=True,
                                                 torch_dtype=dtype)
    lora = LoraConfig(r=16, lora_alpha=32, lora_dropout=0.05, bias="none",
                      task_type="CAUSAL_LM",
                      target_modules=["q_proj", "k_proj", "v_proj", "o_proj"])
    model = get_peft_model(model, lora)
    model.print_trainable_parameters()

    out = args.output
    os.makedirs(out, exist_ok=True)
    targs = TrainingArguments(
        output_dir=out, num_train_epochs=args.epochs,
        per_device_train_batch_size=args.batch, learning_rate=args.lr,
        logging_steps=5, save_steps=50, save_total_limit=2,
        fp16=torch.cuda.is_available(), report_to=[], remove_unused_columns=False,
    )
    trainer = Trainer(model=model, args=targs, train_dataset=ds,
                      data_collator=DataCollatorForLanguageModeling(tok, mlm=False))
    trainer.train()
    model.save_pretrained(out)
    tok.save_pretrained(out)
    print(f"[AIselfagent] saved adapter to {out}")
    print("[AIselfagent] 用 `ollama create` 或 transformers+peft 加载即可接入。")


if __name__ == "__main__":
    main()
