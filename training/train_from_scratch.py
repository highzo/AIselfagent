"""From-scratch tiny GPT (nanoGPT-style) for AIselfagent.

Trains a small character-level transformer on a text corpus so the "from 0"
self-evolution loop is real and runnable even on CPU.

Requires: torch
"""
from __future__ import annotations

import argparse
import math
import os

import torch
import torch.nn as nn
import torch.nn.functional as F


class Block(nn.Module):
    def __init__(self, n_embd, n_head):
        super().__init__()
        self.ln1 = nn.LayerNorm(n_embd)
        self.attn = nn.MultiheadAttention(n_embd, n_head, batch_first=True)
        self.ln2 = nn.LayerNorm(n_embd)
        self.mlp = nn.Sequential(
            nn.Linear(n_embd, 4 * n_embd), nn.GELU(), nn.Linear(4 * n_embd, n_embd)
        )

    def forward(self, x, mask):
        h = self.ln1(x)
        a, _ = self.attn(h, h, h, attn_mask=mask, need_weights=False)
        x = x + a
        x = x + self.mlp(self.ln2(x))
        return x


class TinyGPT(nn.Module):
    def __init__(self, vocab, n_layer, n_head, n_embd, block, dropout=0.1):
        super().__init__()
        self.block = block
        self.tok = nn.Embedding(vocab, n_embd)
        self.pos = nn.Embedding(block, n_embd)
        self.drop = nn.Dropout(dropout)
        self.blocks = nn.ModuleList([Block(n_embd, n_head) for _ in range(n_layer)])
        self.ln = nn.LayerNorm(n_embd)
        self.head = nn.Linear(n_embd, vocab, bias=False)
        self.head.weight = self.tok.weight

    def forward(self, idx, targets=None):
        B, T = idx.shape
        mask = torch.triu(torch.ones(T, T, device=idx.device) * float("-inf"), diagonal=1)
        x = self.drop(self.tok(idx) + self.pos(torch.arange(T, device=idx.device)))
        for b in self.blocks:
            x = b(x, mask)
        logits = self.head(self.ln(x))
        if targets is None:
            return logits, None
        loss = F.cross_entropy(logits.view(-1, logits.size(-1)), targets.view(-1))
        return logits, loss


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--steps", type=int, default=600)
    ap.add_argument("--block", type=int, default=128)
    ap.add_argument("--n_layer", type=int, default=4)
    ap.add_argument("--n_head", type=int, default=4)
    ap.add_argument("--n_embd", type=int, default=128)
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--batch", type=int, default=8)
    args = ap.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"[AIselfagent] from-scratch training on {device}")

    text = open(args.data, encoding="utf-8", errors="replace").read()
    if len(text) < 200:
        text = (text + "\n") * 40
    chars = sorted(set(text))
    stoi = {c: i for i, c in enumerate(chars)}
    itos = {i: c for c, i in stoi.items()}
    data = torch.tensor([stoi[c] for c in text], dtype=torch.long)
    vocab = len(chars)
    print(f"[AIselfagent] chars={len(text)} vocab={vocab}")

    model = TinyGPT(vocab, args.n_layer, args.n_head, args.n_embd, args.block).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"[AIselfagent] params={n_params / 1e6:.2f}M")
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)

    def lr_at(step: int) -> float:
        """warmup 30 步 + 余弦退火，最后 10% 收到 5e-5，比固定 lr 稳得多。"""
        warm = 30
        if step < warm:
            return args.lr * (step + 1) / warm
        prog = (step - warm) / max(1, args.steps - warm)
        import math as _m
        return 5e-5 + 0.5 * (args.lr - 5e-5) * (1 + _m.cos(_m.pi * min(1.0, prog)))

    def batch():
        ix = torch.randint(0, max(1, len(data) - args.block - 1), (args.batch,))
        x = torch.stack([data[i:i + args.block] for i in ix]).to(device)
        y = torch.stack([data[i + 1:i + 1 + args.block] for i in ix]).to(device)
        return x, y

    model.train()
    best = 9e9
    for step in range(1, args.steps + 1):
        for g in opt.param_groups:
            g["lr"] = lr_at(step)
        x, y = batch()
        _, loss = model(x, y)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        best = min(best, loss.item())
        if step % 10 == 0 or step == 1:
            print(f"step {step}/{args.steps} loss {loss.item():.4f} "
                  f"ppl {math.exp(min(20, loss.item())):.2f} lr {opt.param_groups[0]['lr']:.6f}")
    print(f"[AIselfagent] best loss {best:.4f}")

    os.makedirs(args.output, exist_ok=True)
    torch.save({"model": model.state_dict(), "stoi": stoi, "itos": itos, "args": vars(args)},
               os.path.join(args.output, "tinylm.pt"))
    print(f"[AIselfagent] saved {args.output}/tinylm.pt")

    # sample：加重复惩罚，否则小模型会一直吐同一个字
    model.eval()
    ctx = data[:1].reshape(1, 1).clone()
    with torch.no_grad():
        out = []
        for _ in range(200):
            ctx = ctx[:, -args.block:]
            logits, _ = model(ctx)
            step_logits = logits[:, -1, :].clone()
            for tok_id in set(out[-24:]):
                step_logits[0, tok_id] /= 1.35
            probs = F.softmax(step_logits / 0.85, dim=-1)
            nxt = torch.multinomial(probs, 1)
            out.append(int(nxt))
            ctx = torch.cat([ctx, nxt], dim=1)
    print("[sample]", "".join(itos[i] for i in out).replace("\n", " ")[:300])


if __name__ == "__main__":
    main()
