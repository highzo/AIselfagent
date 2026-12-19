"""任务场景（Scene）：给「新建任务」一个明确的专业身份。

一个场景 = 一套作业纪律 + 一组专家 + 一份验收清单。
场景正文放在 skills/scenes/<id>.md，按需注入（只注入当前那一个），
不占全局技能那 14000 字的预算 —— 技能是「怎么干活」，场景是「这一行怎么验收」。
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config

SCENE_DIR = config.SKILLS_DIR / "scenes"

# icon 用 emoji：跨平台、不需要额外图标文件，用户扫一眼就能认出这一行是干什么的
SCENES: list[dict] = [
    {
        "id": "office", "name": "日常办公", "icon": "📋", "group": "通用",
        "desc": "表格汇总、周报月报、PPT、邮件、会议纪要、合同比对",
        "experts": ["pm", "data", "doc", "accept"],
        "starters": [
            "把这个文件夹里的表格按部门汇总，生成一份带图的周报（Excel + 一页摘要）",
            "把这些会议录音文字整理成纪要：结论、待办、负责人、截止时间",
            "把这份合同和标准模板逐条比对，列出被改动的条款和风险点",
        ],
    },
    {
        "id": "coding", "name": "软件编程开发", "icon": "⌨️", "group": "技术",
        "desc": "写功能、改 Bug、重构、接口联调、前后端一体",
        "experts": ["architect", "redteam", "perf", "accept"],
        "starters": [
            "在这个项目里加一个功能：……，先读现有代码再动手，改完要能跑起来",
            "这个报错一直修不好，帮我定位根因，别猜，给出复现步骤和证据",
            "把这个模块重构成可测试的结构，行为不许变，补上最小测试",
        ],
    },
    {
        "id": "neural", "name": "神经网络与接口", "icon": "🧠", "group": "技术",
        "desc": "模型微调、推理服务、API 封装、向量检索、评测",
        "experts": ["scientist", "architect", "perf", "cost"],
        "starters": [
            "用我这份数据做一次 LoRA 微调，给出显存估算、脚本和评测结果",
            "把这几个模型能力封装成统一接口，带重试、限流和降级",
            "搭一个 RAG：切分、向量化、召回、重排，并用 10 个问题验证准确率",
        ],
    },
    {
        "id": "robotics", "name": "智能机器人", "icon": "🤖", "group": "技术",
        "desc": "ROS、运动控制、传感器、固件、上下位机联调",
        "experts": ["hardware", "architect", "security", "accept"],
        "starters": [
            "用树莓派/ESP32 做一个能避障的小车，给出接线图、固件和上位机",
            "把这个机器人的控制程序改成状态机，急停必须任何状态下都生效",
            "排查舵机抖动：列出可能原因，逐条用数据排除",
        ],
    },
    {
        "id": "paper", "name": "论文研读", "icon": "📑", "group": "学术",
        "desc": "读文献、拆方法、复现实验、做综述矩阵",
        "experts": ["reviewer", "scientist", "redteam", "data"],
        "starters": [
            "读这篇论文：一句话结论、方法拆解、实验是否支撑结论、我能复现哪部分",
            "找这个方向近两年的 10 篇关键论文，做成对比矩阵（方法/数据/指标/局限）",
            "这篇论文的公式我推不出来，逐步推导并指出它的假设",
        ],
    },
    {
        "id": "imagegen", "name": "图片生成", "icon": "🎨", "group": "创作",
        "desc": "主图、海报、插画、产品图、批量出图与改图",
        "experts": ["ux", "pm", "accept"],
        "starters": [
            "给这个产品做 3 张不同风格的主图，统一色调，带文案位",
            "把这张图改成赛博朋克夜景，人物姿态不变",
            "按这份表格批量生成头像，命名和表格行对应",
        ],
    },
    {
        "id": "writing", "name": "论文写作", "icon": "✍️", "group": "学术",
        "desc": "选题、结构、实验章节、投稿材料、降重与审稿回复",
        "experts": ["reviewer", "scientist", "doc", "redteam"],
        "starters": [
            "把我的实验结果写成论文的 Method 和 Experiments 两节，中英对照",
            "这篇稿子投出去会被拒在哪？按审稿人视角逐条列出来",
            "根据这三条审稿意见写 response letter，态度要硬但要有证据",
        ],
    },
    {
        "id": "video", "name": "视频生成", "icon": "🎬", "group": "创作",
        "desc": "短视频、口播、分镜、剪辑脚本、批量成片",
        "experts": ["pm", "ux", "doc", "accept"],
        "starters": [
            "把这个主题做成 60 秒短视频：分镜、口播稿、字幕、配乐建议",
            "给这张图生成 5 秒动态视频，镜头缓慢推进",
            "把这段长视频剪成 3 条竖版短视频，各配一句钩子标题",
        ],
    },
    {
        "id": "system", "name": "系统搭建", "icon": "🧱", "group": "技术",
        "desc": "从零搭一套能跑的系统：架构、镜像、部署、开机自启",
        "experts": ["architect", "ops", "security", "accept"],
        "starters": [
            "从零搭一个能在这台机器上跑起来的系统，先出架构和文件清单再动手",
            "把这个项目做成开机自启的后台服务，带日志、崩溃重启和健康检查",
            "给我一套 Linux 镜像构建脚本，能在 ARM64 板子上跑起来",
        ],
    },
    {
        "id": "science", "name": "科学研究", "icon": "🔬", "group": "学术",
        "desc": "假设、实验设计、数据分析、统计检验、可复现",
        "experts": ["scientist", "data", "redteam", "reviewer"],
        "starters": [
            "我想验证这个假设，帮我设计实验：变量、对照组、样本量、统计方法",
            "分析这份实验数据，先做探索再看差异是否显著，别过度解读",
            "把这个研究做成可复现的仓库：数据、脚本、环境、结果图",
        ],
    },
    {
        "id": "biomed", "name": "生物医疗与长寿科技", "icon": "🧬", "group": "前沿",
        "desc": "生信分析、组学、靶点、临床文献、健康数据",
        "experts": ["scientist", "reviewer", "legal", "redteam"],
        "starters": [
            "分析这份表达矩阵：差异基因、通路富集、可解释的结论",
            "这个靶点的研究进展到什么程度？按证据等级列出来",
            "帮我把这份体检数据做成趋势看板，标出需要就医的指标",
        ],
    },
    {
        "id": "marketing", "name": "营销 GEO / SEO", "icon": "📣", "group": "商业",
        "desc": "被 AI 搜索引用、关键词布局、内容矩阵、投放复盘",
        "experts": ["pm", "data", "ux", "cost"],
        "starters": [
            "让我的这个页面更容易被 AI 搜索引用：结构、问答、schema、内链怎么改",
            "给我一份关键词矩阵：搜索意图、竞争度、对应落地页",
            "把这周的投放数据复盘：钱花在哪、哪条素材真的带来了转化",
        ],
    },
    {
        "id": "finance", "name": "金融服务", "icon": "💹", "group": "商业",
        "desc": "财报分析、估值、组合复盘、风险测算、数据看板",
        "experts": ["investor", "data", "redteam", "legal"],
        "starters": [
            "读这份财报：收入质量、现金流、应收、有没有雷",
            "用 DCF 和可比公司两种方法估值，把关键假设摊开给我看",
            "复盘我这个组合：收益归因、最大回撤、集中度风险",
        ],
    },
    {
        "id": "security", "name": "程序安全分析", "icon": "🛡️", "group": "技术",
        "desc": "代码审计、依赖漏洞、逆向、渗透复现、加固",
        "experts": ["security", "redteam", "architect", "accept"],
        "starters": [
            "审计这个项目的安全问题：按可利用性排序，每条给复现和修法",
            "检查依赖里的已知漏洞，哪些真的能被触发，哪些是误报",
            "分析这个二进制/脚本在干什么，画出行为链",
        ],
    },
]

_BY_ID = {s["id"]: s for s in SCENES}
_cache: dict[str, tuple[float, str]] = {}

# 每个场景的验收清单：交付前逐条打勾。这三条决定「做完」和「做好」的差别。
CHECKLISTS: dict[str, list[str]] = {
    "office": [
        "每个汇总数都能追到原始行；抽查 2 个数手工重算一致",
        "口径写进交付物：数据来源、时间范围、清洗规则、缺失项",
        "成品能直接用：列宽/分页/单位对，打开不用再调格式",
    ],
    "coding": [
        "项目能启动/脚本能跑，我实际执行过一次并贴出输出",
        "入口引用的每个 js/css/import 都真实存在（check_code 过）",
        "改动清单写清：改了哪几个文件、为什么、怎么验",
    ],
    "neural": [
        "算出显存/成本，并小步试跑过（loss 在降、没 OOM）",
        "测试集只碰一次；指标对比了基线，报绝对值 + 提升",
        "接口有超时、重试、限流、幂等，错误码给人看得懂",
    ],
    "robotics": [
        "急停在任何状态下都能立刻断输出（单独验证过）",
        "每个执行器有限位/超时/堵转保护，靠反馈确认到位",
        "接线表和上电检查清单能给第二个人照着做",
    ],
    "paper": [
        "一句话说清作者主张，并指出哪张表在支撑它",
        "区分了作者的话和实验证据，给证据强度评级",
        "可复现清单明确写出缺哪一环（数据/代码/超参/算力）",
    ],
    "imagegen": [
        "出了 3 版供选择，不是一版定稿",
        "尺寸/比例符合用途；同套图色调和风格一致",
        "给了一张「文件名 ↔ 用途」清单，不用逐个点开找",
    ],
    "writing": [
        "claim 能用一句话说清，每段都在为它服务",
        "图表数据来自脚本，正文引用的图和实际图号对得上",
        "局限（limitations）写了；负面结果没藏",
    ],
    "video": [
        "时长和比例符合平台要求；前 3 秒有钩子",
        "字幕与口播逐句对齐（抽 3 个时间点核对过）",
        "成片能播完整，最后一帧不是黑屏/水印",
    ],
    "system": [
        "一条命令能从零装到可用，重复执行不报错",
        "分层各验过：起得来、连得上、存得进、重启自启",
        "日志位置、健康检查、回滚方式写在 README 里",
    ],
    "science": [
        "假设可证伪：什么结果会证明它错，写清楚了",
        "分析计划先定，没有看到数据后换方法",
        "报效应量 + 置信区间 + 样本量，多重比较已校正",
    ],
    "biomed": [
        "结论没越级（动物/体外结果没说成对人有效）",
        "组学做了质控、归一化和 FDR 校正",
        "健康类输出带了「不构成医疗建议」和就医提醒",
    ],
    "marketing": [
        "一页只回答一个问题，开头 100 字给出完整结论",
        "每个数字带来源和时间；结构化（表格/FAQ/schema）已加",
        "能回答：停掉这条素材损失多少，加预算边际成本多少",
    ],
    "finance": [
        "写明数据来源/截止日/复权方式，至少看 5 年",
        "两种估值互校，假设表和敏感性分析都摊开",
        "风险指标齐全：最大回撤、集中度、流动性；带免责声明",
    ],
    "security": [
        "按可利用性排序，P0/P1 先说，不堆扫描器告警",
        "每条都有：位置、触发、影响、复现、修法",
        "误报已排除（依赖漏洞确认过调用路径）",
    ],
}


# 英文起手任务：非中文界面用它，否则英文界面里点开是三条中文示例，很割裂。
# 只做英文一档，其余语言回落到英文 —— 场景正文（md）仍然只有中文，
# 因为那是给模型看的作业纪律，不是给用户看的文案。
STARTERS_EN: dict[str, list[str]] = {
    "office": [
        "Summarize every sheet in this folder by department and produce a weekly report (Excel + one-page summary)",
        "Turn these meeting transcripts into minutes: decisions, action items, owners, deadlines",
        "Compare this contract with our standard template and list every changed clause and its risk",
    ],
    "coding": [
        "Add a feature to this project: …, read the existing code first, and make sure it runs afterwards",
        "This error keeps coming back — find the root cause, no guessing, show repro steps and evidence",
        "Refactor this module into something testable without changing behaviour, and add minimal tests",
    ],
    "neural": [
        "Run a LoRA fine-tune on my data: VRAM estimate, scripts, and eval results",
        "Wrap these model capabilities behind one API with retry, rate limit and fallback",
        "Build a RAG pipeline: chunk, embed, retrieve, rerank, then verify on 10 questions",
    ],
    "robotics": [
        "Build an obstacle-avoiding car with a Pi/ESP32: wiring diagram, firmware, host app",
        "Turn this robot's control program into a state machine; emergency stop must work in every state",
        "Debug servo jitter: list possible causes and eliminate them one by one with data",
    ],
    "paper": [
        "Read this paper: one-sentence claim, method breakdown, whether the experiments support it, what I can reproduce",
        "Find 10 key papers from the last two years and build a comparison matrix (method/data/metrics/limits)",
        "I can't derive this formula — walk through it and point out the assumptions",
    ],
    "imagegen": [
        "Make 3 hero images for this product in different styles, same palette, with copy space",
        "Turn this photo into a cyberpunk night scene, keep the pose",
        "Batch-generate avatars from this sheet, named to match each row",
    ],
    "writing": [
        "Help me draft the method section: structure first, then prose",
        "Rewrite my abstract to one claim, one method, one result, under 200 words",
        "Draft a response to reviewer 2's comment about missing baselines",
    ],
    "video": [
        "Write a 30-second script with a hook in the first 3 seconds and a shot list",
        "Generate a 5-second b-roll clip for this script",
        "Cut this long video into 3 short clips with captions",
    ],
    "system": [
        "Build a service that survives reboot on this machine: architecture, systemd unit, logs",
        "Dockerize this app and give me a one-command deploy that works on a fresh box",
        "Design the process model and data layout before writing any code",
    ],
    "science": [
        "Turn this question into a testable hypothesis and a minimal experiment",
        "Analyse this dataset: assumptions, test choice, effect size, and what would falsify it",
        "Make this analysis reproducible from raw data with one script",
    ],
    "biomed": [
        "Analyse this expression matrix: normalization, DE genes, and pathway enrichment",
        "Summarize the evidence for this target: in vitro, animal, human — keep the levels separate",
        "Turn my wearable data into a weekly trend report with caveats",
    ],
    "marketing": [
        "Write a page that AI search will cite: direct answer first, then evidence",
        "Build a keyword map for this product and a 4-week content matrix",
        "Review last month's ads: what worked, what to cut, next budget split",
    ],
    "finance": [
        "Analyse these financials: revenue quality, margins, cash flow, and 3 red flags",
        "Value this company two ways (DCF + comps) and explain the gap",
        "Review my portfolio: concentration, correlation, drawdown scenarios",
    ],
    "security": [
        "Audit this code for injection, auth and secret-handling issues, with line numbers",
        "Check this project's dependencies for known CVEs and rank by exploitability",
        "Reproduce this vulnerability in a sandbox and propose the fix",
    ],
}


def list_scenes() -> list[dict]:
    out = []
    for s in SCENES:
        out.append({**s, "chars": len(brief(s["id"])),
                    "starters_en": STARTERS_EN.get(s["id"], [])})
    return out


def get(sid: str | None) -> dict | None:
    return _BY_ID.get((sid or "").strip())


def brief(sid: str) -> str:
    """场景正文。文件被改过就重新读（用户可以直接改 md 调教这个场景）。"""
    s = _BY_ID.get(sid or "")
    if not s:
        return ""
    path = SCENE_DIR / f"{s['id']}.md"
    if not path.exists():
        return ""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    hit = _cache.get(s["id"])
    if hit and hit[0] == mtime:
        return hit[1]
    text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"^---\s*\n.*?\n---\s*\n", "", text, flags=re.S).strip()
    _cache[s["id"]] = (mtime, text)
    return text


def prompt(sid: str | None, limit: int = 7000) -> str:
    """注入系统提示的场景包。只注入当前场景，绝不把 14 个全塞进去。"""
    s = get(sid)
    if not s:
        return ""
    body = brief(s["id"])[:limit]
    head = (f"\n\n## 本次任务场景：{s['name']}\n"
            f"这个会话是「{s['name']}」任务，按下面这套纪律干，"
            f"交付前逐条对一遍验收清单。\n")
    if body:
        head += body + "\n"
    head += ("\n验收清单（交付前逐条打勾，没好就别说完事）：\n"
             + "\n".join(f"- {x}" for x in _checklist(s)))
    return head


def _checklist(s: dict) -> list[str]:
    return (CHECKLISTS.get(s["id"]) or s.get("checklist") or [
        "产物真的生成了，路径和大小/行数对得上",
        "关键结论有证据（数据、返回码、截图或原文），不是猜的",
        "用户拿到就能用：命名清楚、放在他能找到的地方",
    ])
