# AIselfagent

**A local agent that gets to know you the more you use it. Every job becomes training data — the longer you run it, the better the model fits your own workflow. Eventually it works without any cloud model at all.**

[中文](README.md) · [Full Chinese manual (156KB)](docs/README-ZH-FULL.md)

AIselfagent is an agent workstation that runs on your own machine. It is not "a chat wrapper around a big model": every time you finish a task, the **successful procedure** is saved as experience. Once enough has accumulated, it automatically fine-tunes a model of your own, locally, and lets you switch to it immediately. You do not need to understand LoRA, pick a base model, or label anything.

> Bluntly: a cloud model is the factory default. The one you train yourself is the one that fits your hand.

---

## Why

Most agents forget you the moment you close them. Your habits, your toolchain, the rules you repeat every time — all gone tomorrow. AIselfagent flips that:

```
You give a task → the agent really does it (46 tools) → the successful run becomes experience
                → enough? it trains itself → the result becomes your local model → next time, better
```

**Fewer tokens over time, better fit, less dependence on the cloud.**

---

## The three things that actually matter

### 1. Experience is structured, trainable trajectories — not one-line notes

Each successful task records: the request → the plan → which tools were used → how it was verified → the outcome.
`export_sft()` in `app/experience.py` rewrites these into "task → method → result" Q&A pairs,
first stripping tool tags, repeated paragraphs, and overlong text so the model is not taught garbage.
Retrieval uses character bigrams with synonym normalization, so rephrasing still finds old experience.

### 2. Training is decided by the system, not assigned to you

`auto_plan()` in `app/training.py` recalculates every round: do we have enough data, how much VRAM,
is the environment ready?
- First training after 20 clean samples; then every 12 new ones
- Always LoRA, base model chosen by VRAM (2GB → Qwen2.5-0.5B, then 1.5B / 3B)
- At least 30 minutes between runs — your machine is not a crypto miner
- Isolated venv (`training/.venv`); your system Python stays clean

### 3. Usable the moment it finishes — works offline

The trained artifact appears under "Models → My AI (local training)". One click switches to it,
and inference also runs locally. With Ollama / LM Studio or your own fine-tune, a cloud outage
does not stop you from giving tasks.

---

## Quick start

**Windows**

```bat
Double-click start.bat
```

**Linux / single-board computers / robots**

```bash
chmod +x start.sh install.sh
./start.sh            # starts the service with zero third-party dependencies
```

Open `http://127.0.0.1:8765`. On Windows a standalone app window opens automatically
(Edge/Chrome app mode). Python is optional — a copy is bundled; on Linux it looks for
`runtime/python` → `training/.venv` → system `python3`, in that order.

Headless (common on robots): `AISELFAGENT_HOST=0.0.0.0 AISELFAGENT_NO_BROWSER=1 ./start.sh`,
then open the IP shown in the banner from your phone.

---

## What it can do

| Capability | Details |
| --- | --- |
| **46 tools** | Read/write/edit files, run commands, search, HTTP, planning, experience lookup, verification, parallel sessions |
| **Real computer use** | `desktop` tool: screenshots, click by natural-language description, Chinese text input, hotkeys, window switching. xdotool on X11, native APIs on Windows |
| **Visual grounding** | Borrowed from Agent S3: a vision model returns a position on the screenshot, which is converted into real screen coordinates |
| **File panel** | View and edit Word / Excel / PPT / PDF in-app; create spreadsheets from scratch |
| **Built-in browser** | Open pages inside the app instead of popping an external window; reuses a real profile |
| **Scenes & expert panel** | 14 task scenarios, 16 "experts" to critique the plan before work starts, multi-session group chat |
| **Chinese & English UI** | Interface and replies follow the chosen language |
| **Skill library** | 42 built-in skills; distill from a conversation or fetch from GitHub |
| **Local training** | See above — keep working when the cloud is down |

Layout: `app/` is the core (agent loop, provider adapters, experience store, training, browser,
desktop backends, compact mode), `web/` is the single-page frontend, `skills/` holds skill manuals.

---

## Cloud and local, together

- **Cloud**: DeepSeek / Zhipu / Agnes / AMD / OpenRouter and other OpenAI-compatible endpoints, switchable in the UI
- **Local models**: Ollama / LM Studio use the same tool loop; when detected, "compact mode" kicks in automatically
  — ~1,100-character prompt, only 14 core tools, context compression. Small models actually get a chance.
- **Fully offline**: use your own fine-tune or an Ollama model, no network required

Honest note: a 0.5B model learns "how to break this kind of task down and which tools to use",
but complex planning is still weaker than a large model. The point of self-evolution is making the
**data → training → deployment → conversation** loop real; for heavy work, prefer a cloud model or a larger local one.

---

## Security

- **Keys stay on your machine**: `data/settings.json` holds API keys and is **excluded by `.gitignore`**
- Browser logins, cookies and the session database are local too
- Tools have three permission tiers (full / restricted / read-only); desktop use requires full
- The cloud advisor only produces a plan, never executes; data is redacted before upload and unknown tools are dropped

Recommendation: use a separate settings file for a machine that syncs publicly. Do not put your daily-account keys into any directory that gets mirrored.

---

## License

MIT — see [LICENSE](LICENSE). Third-party inspiration is credited in [NOTICE](NOTICE).
