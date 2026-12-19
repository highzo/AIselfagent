# -*- coding: utf-8 -*-
"""官方技能库：我们挑过的开源项目，按分类摆好，点开就能装。

收录标准只有三条，别的都不重要：

1. **仓库真实存在、公开可访问**（每条都逐个请求过 HTTP 状态，见 scripts/test_catalog.py）
2. **一句话说得清它干什么** —— 不是抄 README 的第一行，是「你什么时候会想用它」
3. **能装、能跑** —— 不是论文仓库、不是空壳、不是只剩 README 的废弃项目

这里只存索引，不存代码：仓库还在作者手上，作者改了我们也不用更新。
`weight` 是排序用的相对热度（数量级），不显示成「星数」—— 数字会过期，
写成精确值三个月后就是假的。
"""
from __future__ import annotations

import json
from pathlib import Path

# (分类, 显示名, owner/repo, 热度权重, 一句话说明, 标签)
SKILLS: list[tuple[str, str, str, int, str, str]] = [
    # ---------------------------------------------------------------- agent
    ("agent", "AutoGPT", "Significant-Gravitas/AutoGPT", 180,
     "开源自主 Agent 框架：给它一个目标，它自己拆任务、调工具、连续执行。",
     "自主任务,Agent框架"),
    ("agent", "MetaGPT", "geekan/MetaGPT", 60,
     "把一句话需求变成一家软件公司：产品经理、架构师、工程师各司其职地写代码。",
     "多智能体,软件工程"),
    ("agent", "Microsoft AutoGen", "microsoft/autogen", 50,
     "多个 Agent 互相对话、分工协作的框架，适合做需要反复讨论才能定的任务。",
     "多智能体,对话协作"),
    ("agent", "CrewAI", "crewAIInc/crewAI", 40,
     "用「角色 + 任务 + 流程」编排多智能体，几十行代码就能跑起一支小队。",
     "角色协作,编排"),
    ("agent", "LangChain", "langchain-ai/langchain", 120,
     "最常见的 LLM 应用框架：链式调用、工具、记忆、检索一次打包。",
     "框架,工具调用"),
    ("agent", "Dify", "langgenius/dify", 110,
     "可视化搭 LLM 应用与 Agent 的平台，带工作流、知识库和对外 API。",
     "低代码,工作流"),
    ("agent", "OpenClaw（小龙虾）", "openclaw/openclaw", 380,
     "本地部署的开源 AI 助手网关，能把 Discord / Slack / Telegram 等 20+ 渠道接进来。",
     "自托管,多平台网关"),
    ("agent", "Hermes Agent", "NousResearch/hermes-agent", 250,
     "会自学习的多模型 Agent 框架，支持跨平台交互与并行任务调度。",
     "自学习,多模型"),

    # ---------------------------------------------------------------- robot
    ("robot", "LeRobot", "huggingface/lerobot", 20,
     "开源机器人学习栈：数据集、策略训练、真机部署一条线，从模仿学习起步。",
     "具身智能,模仿学习"),
    ("robot", "ROS 2", "ros2/ros2", 4,
     "机器人中间件事实标准：节点、话题、服务、坐标变换，机器人程序的底座。",
     "中间件,机器人"),
    ("robot", "IsaacLab", "isaac-sim/IsaacLab", 5,
     "基于 Isaac Sim 的机器人学习框架，先在大规模并行仿真里训练，再迁到真机。",
     "仿真,强化学习"),
    ("robot", "MuJoCo", "google-deepmind/mujoco", 9,
     "高速物理仿真引擎，强化学习与机器人控制的常用沙盒。",
     "物理仿真,控制"),

    # --------------------------------------------------------------- device
    ("device", "Home Assistant", "home-assistant/core", 80,
     "开源智能家居中枢：几千种设备接入，自动化全在本地跑，不依赖厂商云。",
     "智能家居,本地自动化"),
    ("device", "ESPHome", "esphome/esphome", 30,
     "用 YAML 给 ESP32/ESP8266 刷固件，几行配置就变成一个能被 Home Assistant 控制的传感器。",
     "嵌入式,IoT"),

    # ------------------------------------------------------------------ mcp
    ("mcp", "MCP Servers（官方合集）", "modelcontextprotocol/servers", 60,
     "官方维护的 MCP 服务器合集：文件系统、Git、数据库、网页抓取，接上就能用。",
     "MCP,官方"),
    ("mcp", "Playwright MCP", "microsoft/playwright-mcp", 20,
     "通过 MCP 让模型真正操作浏览器：点、填、跳转、截图，而不是只能读 HTML。",
     "MCP,浏览器"),
    ("mcp", "GitHub MCP Server", "github/github-mcp-server", 25,
     "GitHub 官方 MCP：查仓库、读 PR、开 issue、跑 Actions。",
     "MCP,GitHub"),
    ("mcp", "Awesome MCP Servers", "punkpeye/awesome-mcp-servers", 50,
     "社区 MCP 服务器清单，按用途分类，找现成的通常比自己写快得多。",
     "MCP,清单"),

    # --------------------------------------------------------------- prompt
    ("prompt", "Fabric", "danielmiessler/fabric", 30,
     "把常见任务拆成一条条提示词（总结、提炼、改写），命令行直接调用。",
     "提示词,命令行"),
    ("prompt", "Awesome ChatGPT Prompts", "f/awesome-chatgpt-prompts", 130,
     "最早也最全的提示词合集，角色设定类提示词的源头。",
     "提示词,合集"),
    ("prompt", "各家系统提示词合集", "x1xhlol/system-prompts-and-models-of-ai-tools", 70,
     "各家 AI 工具泄露出来的系统提示词，研究「别人怎么写的」最直接的材料。",
     "系统提示词,逆向参考"),

    # --------------------------------------------------------------- coding
    ("coding", "Anthropic Skills", "anthropics/skills", 180,
     "Anthropic 官方技能库：文档处理、数据分析等可复用能力，也是 SKILL.md 格式的参考实现。",
     "官方,SKILL.md"),
    ("coding", "Superpowers", "obra/superpowers", 300,
     "给 AI 编码代理的子代理协作方法论：先拆解、再分工、最后合并验收。",
     "编码代理,方法论"),
    ("coding", "Matt Pocock Skills", "mattpocock/skills", 300,
     "面向工程的技能模块：对齐需求、减少冗余输出、提升编码效率。",
     "工程技能,可复用"),
    ("coding", "Karpathy Skills", "multica-ai/andrej-karpathy-skills", 220,
     "把 Karpathy 的 AI 编程行为准则封装成技能，改善编码质量与自检习惯。",
     "代码质量,行为准则"),
    ("coding", "Cline", "cline/cline", 45,
     "VS Code 里的自主编码代理，能读写文件、跑终端、看浏览器结果。",
     "VS Code,编码代理"),
    ("coding", "Aider", "Aider-AI/aider", 35,
     "终端里的结对编程：改哪个文件、改了什么，都以 git commit 的形式留痕。",
     "终端,结对编程"),

    # ---------------------------------------------------------------- image
    ("image", "ComfyUI", "comfyanonymous/ComfyUI", 80,
     "节点式图像生成工作流，把模型、ControlNet、放大串起来，全流程可复现。",
     "文生图,工作流"),
    ("image", "Stable Diffusion WebUI", "AUTOMATIC1111/stable-diffusion-webui", 145,
     "最广为人知的 SD 界面，插件生态大，适合直接上手出图。",
     "文生图,WebUI"),
    ("image", "ControlNet", "lllyasviel/ControlNet", 28,
     "给扩散模型加结构条件：姿势、线稿、深度，让生成结果听指挥。",
     "条件控制,姿势"),
    ("image", "Diffusers", "huggingface/diffusers", 27,
     "HuggingFace 的扩散模型库，文生图 / 图生图 / 视频生成的标准实现。",
     "扩散模型,库"),

    # ---------------------------------------------------------------- video
    ("video", "Wan2.1", "Wan-Video/Wan2.1", 12,
     "开源视频生成模型，文生视频与图生视频，本地可跑。",
     "文生视频,开源权重"),
    ("video", "Open-Sora", "hpcaitech/Open-Sora", 26,
     "开源复现 Sora 的视频生成项目，训练与推理代码齐全。",
     "视频生成,训练"),
    ("video", "MoneyPrinterTurbo", "harry0703/MoneyPrinterTurbo", 35,
     "给一个主题，自动写文案、配音、找素材、合成竖屏短视频。",
     "短视频,自动化"),

    # ---------------------------------------------------------------- audio
    ("audio", "Whisper", "openai/whisper", 75,
     "多语言语音识别的事实标准，带时间戳、抗噪。",
     "语音识别,多语言"),
    ("audio", "faster-whisper", "SYSTRAN/faster-whisper", 15,
     "Whisper 的 CTranslate2 实现，同样的效果快好几倍，CPU 也能跑。",
     "语音识别,加速"),
    ("audio", "Coqui TTS", "coqui-ai/TTS", 34,
     "开源语音合成工具包，多说话人、多语言，可自己训练音色。",
     "语音合成,音色"),
    ("audio", "CosyVoice", "FunAudioLLM/CosyVoice", 10,
     "多语言语音克隆与合成，几秒参考音频就能复刻音色。",
     "语音克隆,多语言"),

    # ----------------------------------------------------------------- data
    ("data", "Superset", "apache/superset", 62,
     "开源 BI：连库、拖拽出图、拼看板，不用写前端。",
     "BI,可视化"),
    ("data", "PaddleOCR", "PaddlePaddle/PaddleOCR", 45,
     "中英文 OCR 与表格识别，发票、证件、截图都能认。",
     "OCR,表格识别"),
    ("data", "MinerU", "opendatalab/MinerU", 35,
     "PDF 转结构化 Markdown：公式、表格、多栏排版都能保住。",
     "PDF,文档解析"),
    ("data", "Docling", "docling-project/docling", 25,
     "IBM 出品的文档解析库，PDF/DOCX/PPTX 一键转成给模型吃的格式。",
     "文档解析,多格式"),
    ("data", "MarkItDown", "microsoft/markitdown", 60,
     "微软官方文档转 Markdown，专为喂给 LLM 设计。",
     "文档转换,Markdown"),

    # ------------------------------------------------------------------ rag
    ("rag", "RAGFlow", "infiniflow/ragflow", 45,
     "带深度文档理解的 RAG 引擎，切片、召回、引用一条龙。",
     "RAG,知识库"),
    ("rag", "LlamaIndex", "run-llama/llama_index", 38,
     "把私有数据接进模型的数据框架，索引、检索、Agent 都覆盖。",
     "RAG,数据框架"),
    ("rag", "Chroma", "chroma-core/chroma", 18,
     "轻量向量库，几行代码起一个本地知识库。",
     "向量库,本地"),
    ("rag", "QAnything", "netease-youdao/QAnything", 12,
     "本地知识库问答，支持多种文档格式，可离线部署。",
     "知识库问答,离线"),

    # ----------------------------------------------------------- automation
    ("automation", "n8n", "n8n-io/n8n", 100,
     "可视化工作流自动化，1500+ 集成，自带 AI Agent 节点。",
     "工作流,集成"),
    ("automation", "browser-use", "browser-use/browser-use", 45,
     "让模型直接操作浏览器完成网页任务，不用自己写选择器。",
     "浏览器,自动化"),
    ("automation", "Playwright", "microsoft/playwright", 70,
     "浏览器自动化底座：跨 Chromium/Firefox/WebKit，等待策略稳、可录制回放。",
     "浏览器,测试"),
    ("automation", "Flowise", "FlowiseAI/Flowise", 35,
     "拖拽搭 LLM 流程与 Agent，适合不想写代码的场景。",
     "低代码,拖拽"),

    # ------------------------------------------------------------- writing
    ("writing", "bilingual_book_maker", "yihong0618/bilingual_book_maker", 8,
     "用模型把整本书翻成双语对照，保留原文段落，适合长文档翻译。",
     "翻译,双语"),
    ("writing", "pycorrector", "shibing624/pycorrector", 10,
     "中文文本纠错：错别字、标点、语病，发出去之前先过一遍。",
     "纠错,中文"),

    # --------------------------------------------------------------- tools
    ("tools", "uv", "astral-sh/uv", 30,
     "极快的 Python 包与环境管理，装依赖、跑脚本一条命令。",
     "Python,环境"),
    ("tools", "GitHub CLI", "cli/cli", 38,
     "在终端里操作 issue / PR / Actions，把 GitHub 脚本化的入口。",
     "CLI,GitHub"),
    ("tools", "OpenAI Cookbook", "openai/openai-cookbook", 65,
     "官方示例与配方：函数调用、结构化输出、批处理都有能跑的代码。",
     "示例,配方"),

    # ----------------------------------------------------------------- llm
    ("llm", "Ollama", "ollama/ollama", 100,
     "一条命令在本机跑开源模型，自带模型库与 OpenAI 兼容接口。",
     "本地推理,一键"),
    ("llm", "llama.cpp", "ggml-org/llama.cpp", 70,
     "纯 C/C++ 推理引擎，量化后 CPU、Mac、手机都能跑。",
     "推理,量化"),
    ("llm", "vLLM", "vllm-project/vllm", 45,
     "高吞吐推理服务，PagedAttention + OpenAI 兼容 API，部署自建模型首选。",
     "推理服务,部署"),
    ("llm", "Transformers", "huggingface/transformers", 140,
     "模型库本体：几万个预训练权重，一行 from_pretrained 就能用。",
     "模型库,权重"),
    ("llm", "Qwen3", "QwenLM/Qwen3", 20,
     "阿里开源的通义千问系列，中英文与工具调用都强，尺寸覆盖广。",
     "开源权重,中文"),
    ("llm", "DeepSeek-V3", "deepseek-ai/DeepSeek-V3", 95,
     "DeepSeek 开源 MoE 大模型，推理与代码能力强，权重可自部署。",
     "开源权重,MoE"),
    ("llm", "Llama Models", "meta-llama/llama-models", 30,
     "Meta Llama 系列的官方模型卡与用法说明。",
     "开源权重,Meta"),

    # ------------------------------------------------------------ finetune
    ("finetune", "LLaMA-Factory", "hiyouga/LLaMA-Factory", 40,
     "一站式微调：LoRA、全参、DPO，WebUI 点几下就能开训。",
     "微调,LoRA"),
    ("finetune", "Unsloth", "unslothai/unsloth", 30,
     "微调加速框架，同样的显存能训更大的模型，速度大约快一倍。",
     "微调,加速"),
    ("finetune", "PEFT", "huggingface/peft", 17,
     "参数高效微调的标准库：LoRA、Prefix、IA3 都在这里。",
     "LoRA,库"),
    ("finetune", "TRL", "huggingface/trl", 12,
     "用强化学习与偏好对齐训练模型：SFT、DPO、PPO、GRPO。",
     "对齐,SFT"),
    ("finetune", "SGLang", "sgl-project/sglang", 12,
     "高性能推理与结构化输出，微调完压吞吐常用它。",
     "推理加速,结构化"),

    # ------------------------------------------------------------- science
    ("science", "ESM", "facebookresearch/esm", 3,
     "蛋白质语言模型，能做序列补全、结构预测、突变效应评估。",
     "蛋白质,语言模型"),
    ("science", "AlphaFold", "google-deepmind/alphafold", 13,
     "蛋白结构预测的开创性工作，权重与推理代码都公开。",
     "蛋白结构,预测"),
    ("science", "GATK", "broadinstitute/gatk", 1,
     "基因组分析工业标准工具包，变异检测流程的底座。",
     "基因组,变异检测"),
]


def entries() -> list[dict]:
    """补上 id 与仓库地址，给播种用。id 由仓库名推导，所以重播不会重复。"""
    out = []
    for cat, name, repo, weight, summary, tags in SKILLS:
        out.append({
            "id": "off-" + repo.replace("/", "-").lower(),
            "category": cat,
            "name": name,
            "repo": "https://github.com/" + repo,
            "weight": weight,
            "summary": summary,
            "tags": tags,
            "author": repo.split("/")[0],
            "tier": 1,
        })
    return out


# ---------------------------------------------------------------- 目录收录（tier 2）
# 精选 71 条是「我们挑过、核过仓库」的一小撮。一个只会摆 71 个东西的书架，
# 翻两下就见底了 —— 所以要有一个大得多的目录。
#
# 这个目录来自 skillstore.highzo.top 的公开索引，由 scripts/sync_skillstore.py
# 同步成 app/skillstore_snapshot.json（进仓库，播种时零网络）。
# 它和精选的区别只有一个：**没有逐条核过**。所以 UI 上标「收录」不标「精选」，
# 一键装之前要用户点一次确认 —— 装进去的说明会进系统提示，这等于让别人往你脑子里塞话。
_SNAPSHOT = Path(__file__).resolve().parent / "skillstore_snapshot.json"
_CATALOG_CACHE: dict = {"mtime": 0.0, "items": []}


def catalog() -> list[dict]:
    """读本地快照。文件不在就是空目录，不让技能市场因此打不开。"""
    try:
        mtime = _SNAPSHOT.stat().st_mtime
    except OSError:
        return []
    if _CATALOG_CACHE["mtime"] == mtime:
        return _CATALOG_CACHE["items"]

    out: list[dict] = []
    try:
        raw = json.loads(_SNAPSHOT.read_text(encoding="utf-8"))
        for row in raw.get("items") or []:
            if not isinstance(row, list) or len(row) < 9:
                continue
            cat, name, repo, stars, summary, tags, lang, lic, upd = row[:9]
            slug = repo.split("github.com/")[-1].strip("/")
            if "/" not in slug:
                continue
            out.append({
                "id": "cat-" + slug.replace("/", "-").lower(),
                "category": cat,
                "name": name,
                "repo": repo,
                "weight": int(stars or 0),
                "summary": summary,
                "tags": tags or "",
                "author": slug.split("/")[0],
                "lang": lang,
                "license": lic,
                "updated": upd,
                "tier": 2,
            })
    except Exception:
        return []
    _CATALOG_CACHE.update({"mtime": mtime, "items": out})
    return out


def all_entries() -> list[dict]:
    """精选在前，收录在后。同仓库去重 —— 精选里有的，快照里不要再插一条。"""
    seen = set()
    out = []
    for e in entries() + catalog():
        key = e["repo"].lower().rstrip("/").removesuffix(".git")
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out

