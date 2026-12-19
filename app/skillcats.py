# -*- coding: utf-8 -*-
"""技能分类：一套固定的目录，官方库和用户发布共用。

为什么固定：分类是给人「扫一眼就知道去哪找」的，如果每个提交者自己起名字，
半年后会同时存在「编程」「编程助手」「Coding」「代码」四个分类，
每个下面两三条 —— 目录就废了。所以分类写死，发布时必须选一个。

分类顺序也是设计的一部分：模型能干什么（智能体 / 机器人 / 设备）在前，
围绕模型的工程（MCP / 提示词 / 编程）居中，产出形态（图 / 视频 / 语音 /
数据 / 写作）在后，最后是模型本身与训练（大模型 / 微调 / 科研），
兜底的「其他」永远垫底。
"""
from __future__ import annotations

# (id, 图标, 名称, 一句话说明)
CATS: list[tuple[str, str, str, str]] = [
    ("agent", "🤖", "AI 智能体",
     "自己能规划、调用工具、完成多步任务的 Agent 与框架"),
    ("robot", "🦾", "智能机器人",
     "具身智能、机械臂、四足与人形机器人、ROS/仿真、视觉"),
    ("device", "📡", "智能设备",
     "智能家居、IoT、边缘盒子、可穿戴、车载与嵌入式 AI"),
    ("mcp", "🔌", "MCP 服务",
     "Model Context Protocol 服务器与客户端，把模型接上外部系统"),
    ("prompt", "💬", "提示词库",
     "系统提示词、角色设定、评测指令、提示词工程模板与精选集"),
    ("coding", "🖥️", "编程助手",
     "代码生成、重构、Review、补全与 AI 编程工具"),
    ("image", "🎨", "图像生成",
     "文生图、图生图、修图、换脸、ComfyUI 工作流"),
    ("video", "🎬", "视频生成",
     "文生视频、图生视频、数字人、视频剪辑自动化"),
    ("audio", "🎧", "语音与音频",
     "语音识别、TTS、变声、音乐生成、语音克隆"),
    ("data", "📊", "数据分析",
     "表格分析、BI、爬虫采集、SQL 智能体、可视化"),
    ("rag", "📚", "检索增强 RAG",
     "向量库、知识库问答、文档解析、Embedding 与检索"),
    ("automation", "⚙️", "自动化工作流",
     "浏览器自动化、RPA、低代码工作流、定时任务"),
    ("writing", "✍️", "写作与内容",
     "文案、翻译、摘要、小说、公众号与自媒体生产"),
    ("tools", "🧰", "开发工具",
     "SDK、CLI、插件、本地推理部署与工程化脚手架"),
    ("llm", "🧠", "开源大模型",
     "开源权重模型与发行版：Llama、Qwen、DeepSeek 等"),
    ("finetune", "🧪", "模型与微调",
     "微调、量化、蒸馏、推理加速、评测与模型转换工具"),
    ("science", "🧬", "神经网络与生物科技",
     "神经网络架构与认知计算研究，以及生物信息、基因组、蛋白结构"),
    ("other", "📦", "其他",
     "还没归类的技能"),
]

BY_ID: dict[str, dict] = {
    cid: {"id": cid, "icon": icon, "name": name, "desc": desc}
    for cid, icon, name, desc in CATS
}
ORDER: list[str] = [c[0] for c in CATS]
DEFAULT = "other"


class CatError(ValueError):
    """分类不合法。带上可选清单，前端可以直接显示。"""


def all_cats() -> list[dict]:
    return [dict(BY_ID[c]) for c in ORDER]


def normalize(raw: object, required: bool = True) -> str:
    """接受 id、中文名、或者带空格的写法，统一成 id。

    宽松一点是有意的：发布接口被脚本调用时常常直接填中文名，
    为了一个空格就回 400，人只会以为站坏了。
    """
    t = str(raw or "").strip()
    if not t:
        if required:
            raise CatError("请选一个分类 —— 目录里没有分类的技能，别人翻不到。")
        return DEFAULT
    low = t.lower()
    if low in BY_ID:
        return low
    for cid, c in BY_ID.items():
        if t == c["name"]:
            return cid
    # 「AI智能体」这种中间没空格的写法也认
    squash = t.replace(" ", "").replace("\u3000", "")
    for cid, c in BY_ID.items():
        if squash == c["name"].replace(" ", ""):
            return cid
    raise CatError(f"没有「{t}」这个分类。可选："
                   + "、".join(c["name"] for c in all_cats()))


def label(cid: str) -> str:
    return (BY_ID.get(cid) or BY_ID[DEFAULT])["name"]


def icon(cid: str) -> str:
    return (BY_ID.get(cid) or BY_ID[DEFAULT])["icon"]
