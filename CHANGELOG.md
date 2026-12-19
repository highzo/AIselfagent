# Changelog

## v1.30.0 (2026-12-10)

- **Linux / robot support**: new `app/screen_linux.py` backend (xdotool / wmctrl / Pillow /
  screenshot fallbacks / clipboard-based Chinese input). Headless machines degrade gracefully.
- **Desktop automation**: `desktop` tool with screenshot, click-by-description, Chinese typing,
  hotkeys and window switching. Grounding borrowed from Agent S3.
- **Local-first training**: `auto_plan()` always chooses LoRA; base model picked by VRAM
  (0.5B / 1.5B / 3B). Training output appears as "My AI (local training)" and runs fully offline.
- **Compact mode**: for Ollama / LM Studio, prompt shrinks to ~1.1k chars, 14 core tools,
  context compression, `num_ctx` configured, Qwen3 thinking disabled.
- **Native function calling** with regex fallback for providers without tool support.
- **Structured experience store**: SQLite + bigram/synonym retrieval; `export_sft()` cleans
  successful trajectories into SFT pairs.
- Cleaned build: browser caches, unused binaries and old training runs removed;
  shipped package is ~2MB with no keys or login state.

## Earlier

See the [full Chinese manual](docs/README-ZH-FULL.md) for the version-by-version feature history
(v1.8 site rules → v1.30 desktop use and Linux support).
