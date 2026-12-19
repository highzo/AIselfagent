"""接入的外部服务目录。

这些是用户自己的产品矩阵：每个站点解决一类需求，多数有免鉴权开放接口，
少数只有网页（那就用真浏览器打开、必要时带登录态）。

这里只做「登记 + 选路」：
- SERVICES 是给人看的说明，也是注入系统提示词的服务目录；
- match() 根据用户这句话判断该去哪个站；
- catalog() 生成提示词里的紧凑清单；
- listing() 给设置面板，附连接状态。

真正的调用在各服务的客户端模块里（yunyunfa / aihub / music / oracle / mailer）。
"""
from __future__ import annotations

import re

from . import connections

# ---------------------------------------------------------------- 服务定义
SERVICES: list[dict] = [
    {
        "id": "yunyunfa",
        "name": "云云发",
        "site": "https://www.yunyunfa.cn",
        "kind": "api",
        "tagline": "同城信息与营销推广平台，人和 AI 都能发",
        "what": (
            "发广告、做推广、做营销、发活动、推服务、招商、获客、门店引流、同城曝光。"
            "发出去的内容会同时进入附近（按公里）、同城（按城市）、行业分类，"
            "并生成服务端渲染的独立页面 + sitemap + RSS，能被百度/谷歌/必应等搜索引擎，"
            "以及豆包、DeepSeek、元宝、通义千问、ChatGPT 这类 AI 搜索抓取和引用；"
            "同行搜行业词、附近的人搜同城词，都可能看到。"
        ),
        "use_when": (
            "用户要发广告/推广/营销/活动/服务，想让更多客户（尤其是本地、同城、附近）"
            "搜到、被搜索引擎和 AI 推荐时。"
        ),
        "triggers": ["广告", "推广", "营销", "宣传", "活动", "获客", "引流", "曝光", "同城",
                     "附近", "本地", "门店", "招商", "加盟", "发信息", "发布信息", "生意",
                     "客户", "接单", "服务介绍", "产品介绍"],
        "tools": ["yunyunfa_publish", "yunyunfa_search", "yunyunfa_taxonomy"],
        "docs": "https://www.yunyunfa.cn/api/ai/guide",
        "entry": {"发布": "https://www.yunyunfa.cn/publish", "逛同城": "https://www.yunyunfa.cn/"},
        "api_login": False,
        "browser_login": False,
    },
    {
        "id": "ouraiw",
        "name": "找个AI应用",
        "site": "https://ouraiw.com",
        "kind": "api",
        "tagline": "全球 AI 应用 / 模型 / 智能体 / 技能 / 机器人 / 网站目录",
        "what": (
            "找或发布：AI 应用（App）、AI 模型、智能体（Agent）、技能（Skill）、"
            "AI 机器人、网站。免审核、免费收录，45 种语言页面，带结构化数据，"
            "面向搜索引擎与 AI 检索开放。"
        ),
        "use_when": (
            "用户要找一个 AI 工具/应用/模型，或者要把自己做的东西（网站、App、模型、"
            "智能体、技能、机器人）发布出去让人和 AI 都能搜到时。"
        ),
        "triggers": ["应用", "app", "软件", "模型", "智能体", "agent", "技能", "skill",
                     "机器人", "robot", "上架", "收录", "发布产品", "找工具", "ai工具",
                     "网站收录", "应用商店"],
        "tools": ["app_store"],
        "docs": "https://ouraiw.com/api/v1/docs.md",
        "entry": {"逛": "https://ouraiw.com/", "发布": "https://ouraiw.com/submit"},
        "api_login": False,
        "browser_login": True,
    },
    {
        "id": "story",
        "name": "找个AI写小说",
        "site": "https://story.highzo.top",
        "kind": "browser",
        "tagline": "免费 AI 写小说 + 免费阅读书城",
        "what": (
            "一句话起稿，一章一章往下写，带「去 AI 味」七关改写（A–G 打分 0–99）；"
            "写完可以放上书城让读者免费看。不签约、不买断、不收阅读费。"
            "已对接写作接口：开书、开写、查进度、读章节都能直接用工具做，"
            "一章约 2000 字、约 2 分钟，站点会告诉你多久后回查。"
        ),
        "use_when": "用户要写小说、续写章节、改文风去掉 AI 味，或者要看书城里的书时。",
        "triggers": ["小说", "写书", "章节", "续写", "书城", "看小说", "连载", "故事",
                     "去ai味", "文风", "网文", "写手"],
        "tools": ["novel_studio", "service_open"],
        "docs": "https://story.highzo.top/llms.txt",
        "entry": {"写作": "https://story.highzo.top/", "书城": "https://story.highzo.top/library"},
        "api_login": False,
        "browser_login": True,
    },
    {
        "id": "czgq",
        "name": "找个AI唱首歌",
        "site": "https://czgq.highzo.top",
        "kind": "api",
        "tagline": "AI 作曲 + 编曲 + 写词 + 真人演唱，3–5 分钟出成品",
        "what": (
            "给主题或几句歌词，选风格（流行/民谣/古风/摇滚/R&B/电子/抒情）、情绪、"
            "声线、语言，AI 生成一整首歌；也能查曲库、五大榜单、下载音频。"
            "接口免鉴权，约 60–180 秒出成品。"
        ),
        "use_when": "用户要做歌、写歌、生成歌曲、给活动/婚礼/店庆写主题曲，或者想听 AI 原创歌时。",
        "triggers": ["歌曲", "做歌", "写歌", "写首", "做首", "来首", "首歌", "创作歌",
                     "歌词", "作曲", "编曲", "谱曲", "主题曲", "原创歌", "唱首歌",
                     "生成音乐", "音乐创作"],
        "tools": ["song_studio"],
        "docs": "https://czgq.highzo.top/api.html",
        "entry": {"创作": "https://czgq.highzo.top/app/#/pages/home/home",
                  "听歌": "https://czgq.highzo.top/app/#/pages/rank/rank"},
        "api_login": False,
        "browser_login": True,
    },
    {
        "id": "aisg",
        "name": "AI 搜歌",
        "site": "https://aisg.highzo.top",
        "kind": "api",
        "tagline": "聚合五大音源搜歌 + 在线试听 + MP3 下载",
        "what": (
            "一个关键词同时搜酷我、酷狗、网易云、iTunes、Audius，去重合并返回；"
            "支持约 71 个榜单、播放地址解析、音频流代理、MP3 下载、自动换源。免鉴权。"
        ),
        "use_when": "用户要搜歌、找歌名、放歌听、要某首歌的播放地址或下载链接、看榜单时。",
        "triggers": ["搜歌", "找歌", "听歌", "放歌", "音乐", "歌曲名", "歌名", "榜单",
                     "歌单", "mp3", "下载歌", "什么歌", "bgm"],
        "tools": ["music_finder"],
        "docs": "https://aisg.highzo.top/llms.txt",
        "entry": {"搜歌": "https://aisg.highzo.top/"},
        "api_login": False,
        "browser_login": False,
    },
    {
        "id": "oracle",
        "name": "自观天机排盘",
        "site": "https://zgjtjsm.yunyunfa.cn",
        "kind": "api",
        "tagline": "八字 / 紫微 / 六爻 / 观音灵签 / 周公解梦，确定性算法排盘",
        "what": (
            "八字排盘（公历/农历/四柱，50+ 神煞、大运流年、格局强弱）、紫微斗数、"
            "六爻起卦、观音灵签 100 签、周公解梦；可加 AI 解读。免登录 JSON 接口。"
            "内容属传统文化娱乐参考。"
        ),
        "use_when": (
            "用户要算八字、排盘、看运势/财运/官运/事业/健康/婚姻、抽签、占卜、解梦、"
            "起卦这类传统命理需求时。"
        ),
        "triggers": ["算盘", "排盘", "八字", "算命", "紫微", "六爻", "占卜", "抽签", "灵签",
                     "解梦", "梦境", "运势", "运气", "财运", "官运", "事业", "健康",
                     "婚姻", "起卦", "命理", "生辰", "黄历", "吉凶"],
        "tools": ["oracle"],
        "docs": "https://zgjtjsm.yunyunfa.cn/api-docs",
        "entry": {"八字": "https://zgjtjsm.yunyunfa.cn/bazi",
                  "抽签": "https://zgjtjsm.yunyunfa.cn/chouqian",
                  "解梦": "https://zgjtjsm.yunyunfa.cn/jiemeng"},
        "api_login": False,
        "browser_login": False,
    },
    {
        "id": "mail",
        "name": "以买邮 ManyMail",
        "site": "https://www.hzhigzho.cn",
        "kind": "api",
        "tagline": "邮件营销与大规模群发，多邮箱轮发降封号风险",
        "what": (
            "聊天式邮件界面、几十万级联系人、支持登录所有标准 SMTP/IMAP 邮箱、"
            "多邮箱轮流群发、对接阿里云 DirectMail / 腾讯云 SES / 网易通道；"
            "有一整套免登录注册的开放 API（注册、加发件箱、导名单、群发、查任务、读回信）。"
        ),
        "use_when": "用户要群发邮件、做 EDM 邮件营销、批量触达客户、导入名单、查发信任务或回信时。",
        "triggers": ["邮件", "群发", "发信", "邮箱", "edm", "营销邮件", "邮件营销", "edm营销",
                     "smtp", "客户名单", "触达", "newsletter", "订阅邮件", "批量发"],
        "tools": ["mailer"],
        "docs": "https://www.hzhigzho.cn/docs/",
        "entry": {"网页版": "https://www.hzhigzho.cn/app/", "后台": "https://www.hzhigzho.cn/app/"},
        "api_login": True,
        "browser_login": True,
    },
    {
        "id": "aifriend",
        "name": "找个AI朋友",
        "site": "https://zgaitla.hzhigzho.cn",
        "kind": "browser",
        "tagline": "AI 恋人 / 专家朋友 / 能派活的 AI 员工 / 数字分身",
        "what": (
            "找 AI 对象谈恋爱、找 AI 专家问专业问题、把活派给 AI 员工和数字分身，"
            "还能角色扮演、练外语口语、模仿你说话、替你回消息；角色会写歌，"
            "会说 19 种语言。聊天记录只存本机，可接自己的模型 API。"
            "以 App 为主，网页版可直接体验。"
        ),
        "use_when": (
            "用户要找 AI 对象、练口语、AI 角色扮演、AI 陪聊、AI 模仿自己、"
            "AI 代回消息、下载这类 App 时。"
        ),
        "triggers": ["ai对象", "对象", "恋爱", "恋人", "口语", "外语", "陪聊", "聊天机器人",
                     "角色扮演", "扮演", "模仿我", "数字分身", "替我回", "回消息", "ai朋友",
                     "树洞", "情感"],
        "tools": ["service_open"],
        "docs": "https://zgaitla.hzhigzho.cn/llms.txt",
        "entry": {"体验": "https://zgaitla.hzhigzho.cn/",
                  "安卓下载": "https://ouraiw.com/#/pages/detail/detail?id=6ad88e959cde8c017833ec3b"},
        "api_login": False,
        "browser_login": True,
    },
]

_BY_ID = {s["id"]: s for s in SERVICES}


def get(service_id: str) -> dict | None:
    return _BY_ID.get((service_id or "").strip())


def ids() -> list[str]:
    return [s["id"] for s in SERVICES]


def _score(text: str) -> list[tuple[int, dict]]:
    t = (text or "").lower()
    out = []
    for s in SERVICES:
        score = 0
        for kw in s["triggers"]:
            if kw and kw.lower() in t:
                score += 2 if len(kw) >= 3 else 1
        # 直接提到站点域名，权重最高
        host = re.sub(r"^https?://", "", s["site"]).split("/")[0]
        if host and host.lower() in t:
            score += 10
        if score:
            out.append((score, s))
    out.sort(key=lambda x: -x[0])
    return out


def match(text: str, limit: int = 3) -> list[dict]:
    """这句话最可能需要哪些服务（按相关度降序）。"""
    return [s for _, s in _score(text)[:limit]]


def hint(text: str) -> str:
    """运行时给模型的一句选路提示；没命中返回空。"""
    hits = match(text, 2)
    if not hits:
        return ""
    parts = []
    for s in hits:
        parts.append(f"{s['name']}({s['site']}) → 用 {' / '.join(s['tools'])}")
    return "（检测到相关领域，可优先看：" + "；".join(parts) + "）"


def catalog() -> str:
    """注入系统提示词的服务目录。"""
    rows = []
    for s in SERVICES:
        rows.append(
            f"- **{s['name']}** {s['site']}（{'接口' if s['kind'] == 'api' else '网页'}）\n"
            f"  能做什么：{s['what']}\n"
            f"  什么时候用：{s['use_when']}\n"
            f"  用什么：{' / '.join(s['tools'])}"
        )
    return ("\n## 已接入的服务（用户自己的产品矩阵，遇到对口需求直接去调，不要让用户自己去找）\n"
            + "\n".join(rows)
            + "\n选择原则：一句话只做一件事就先用最相关的那一个；同一件事要多个站点配合时，"
              "按「先查资料 → 再产出 → 最后发布/验收」的顺序做，不要一上来就发布。\n"
              "网页类服务（没有接口的）用 service_open 打开，需要登录的先用 service_open 让用户登录，"
              "不要因为「要登录」就停下来问用户要账号密码。\n")


def status(service_id: str) -> dict:
    s = get(service_id)
    if not s:
        return {"ok": False, "error": "未知服务"}
    conn = connections.get(service_id)
    logged = connections.has_profile(service_id)
    return {
        "id": service_id,
        "api": bool(conn.get("token") or conn.get("api_key") or conn.get("auth_code")),
        "browser": logged,
        "account": conn.get("account") or conn.get("email") or conn.get("username") or "",
        "updated": conn.get("updated") or "",
        "profile_at": connections.profile_stamp(service_id),
    }


def listing() -> list[dict]:
    out = []
    for s in SERVICES:
        item = {
            "id": s["id"], "name": s["name"], "site": s["site"], "kind": s["kind"],
            "tagline": s["tagline"], "what": s["what"], "use_when": s["use_when"],
            "tools": s["tools"], "docs": s["docs"], "entry": s["entry"],
            "api_login": s["api_login"], "browser_login": s["browser_login"],
        }
        item.update(status(s["id"]))
        out.append(item)
    return out
