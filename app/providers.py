"""Model provider registry and HTTP adapters (stdlib only).

Supported adapters:
  - openai    : OpenAI-compatible /chat/completions (most vendors)
  - anthropic : Claude /v1/messages
  - google    : Gemini generateContent
  - ollama    : local Ollama /api/chat
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterable, Iterator

from . import config


class ProviderError(Exception):
    pass


# ---------------------------------------------------------------------------
# Provider catalogue (defaults; users override base_url / key in Settings)
# ---------------------------------------------------------------------------
PROVIDERS: dict[str, dict] = {
    "openai": {
        "name": "OpenAI", "adapter": "openai", "group": "国际",
        "base_url": "https://api.openai.com/v1",
        "docs": "https://platform.openai.com/api-keys",
        "models": ["gpt-5.6", "gpt-5.4", "gpt-5", "gpt-4.1", "gpt-4o", "o3", "o4-mini"],
        "featured": [{"id": "gpt-5.6", "tag": "最新"}, {"id": "gpt-4o", "tag": "多模态"}],
    },
    "anthropic": {
        "name": "Anthropic Claude", "adapter": "anthropic", "group": "国际",
        "base_url": "https://api.anthropic.com",
        "docs": "https://console.anthropic.com/settings/keys",
        "models": ["claude-opus-4-7", "claude-opus-4", "claude-sonnet-4-5", "claude-haiku-4-5"],
        "featured": [{"id": "claude-opus-4-7", "tag": "最新"},
                     {"id": "claude-haiku-4-5", "tag": "省钱"}],
    },
    "google": {
        "name": "Google Gemini", "adapter": "google", "group": "国际",
        "base_url": "https://generativelanguage.googleapis.com",
        "docs": "https://aistudio.google.com/app/apikey",
        "models": ["gemini-3.1-pro", "gemini-2.5-pro", "gemini-2.5-flash"],
        "featured": [{"id": "gemini-3.1-pro", "tag": "最新"},
                     {"id": "gemini-2.5-flash", "tag": "免费额度"}],
    },
    "xai": {
        "name": "xAI Grok", "adapter": "openai", "group": "国际",
        "base_url": "https://api.x.ai/v1",
        "docs": "https://console.x.ai",
        "models": ["grok-5", "grok-4", "grok-3"],
        "featured": [{"id": "grok-5", "tag": "最新"}, {"id": "grok-3", "tag": "免费额度"}],
    },
    "deepseek": {
        "name": "DeepSeek 深度求索", "adapter": "openai", "group": "国内",
        "base_url": "https://api.deepseek.com/v1",
        "docs": "https://platform.deepseek.com/api_keys",
        "models": ["deepseek-flash", "deepseek-v4-pro"],
        "featured": [{"id": "deepseek-v4-pro", "tag": "最新"},
                     {"id": "deepseek-flash", "tag": "免费"}],
    },
    "zhipu": {
        "name": "智谱 GLM", "adapter": "openai", "group": "国内",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "docs": "https://bigmodel.cn/usercenter/apikeys",
        "models": ["glm-5.3", "glm-5.3-flash", "glm-5.2", "glm-5.1", "glm-5",
                   "glm-5-turbo", "glm-4.7", "glm-4.6", "glm-4.5", "glm-4.5-air"],
        "featured": [{"id": "glm-5.3", "tag": "最新"},
                     {"id": "glm-4.5-air", "tag": "免费"},
                     {"id": "glm-4.5", "tag": "多模态"}],
    },
    "qwen": {
        "name": "阿里通义千问", "adapter": "openai", "group": "国内",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "docs": "https://bailian.console.aliyun.com",
        "models": ["qwen3-max", "qwen3-235b-a22b", "qwen-plus", "qwen-turbo", "qwen2.5-vl-72b"],
        "featured": [{"id": "qwen3-max", "tag": "最新"},
                     {"id": "qwen-turbo", "tag": "免费额度"},
                     {"id": "qwen2.5-vl-72b", "tag": "看图"}],
    },
    "moonshot": {
        "name": "Moonshot Kimi", "adapter": "openai", "group": "国内",
        "base_url": "https://api.moonshot.cn/v1",
        "docs": "https://platform.moonshot.cn/console/api-keys",
        "models": ["kimi-k3", "kimi-k2", "moonshot-v1-128k"],
        "featured": [{"id": "kimi-k3", "tag": "最新"},
                     {"id": "moonshot-v1-128k", "tag": "长文"}],
    },
    "agnes": {
        "name": "Agnes AI (国际版)", "adapter": "openai", "group": "国际",
        # 国际版真实入口是 apihub.agnes-ai.com；填 agnes.ai 会直接 network error
        "base_url": "https://apihub.agnes-ai.com/v1",
        "base_urls": ["https://apihub.agnes-ai.com/v1"],
        "docs": "https://apihub.agnes-ai.com",
        "models": ["agnes-3.0-flash", "agnes-2.5-flash", "agnes-2.5-pro-beta",
                   "agnes-2.5-pro-alpha", "agnes-image-2.5-flash", "agnes-image-2.1-flash",
                   "agnes-image-2.0-flash", "agnes-video-2.5", "agnes-video-2.5-flash"],
        "chat_models": ["agnes-3.0-flash", "agnes-2.5-flash", "agnes-2.5-pro-beta",
                        "agnes-2.5-pro-alpha"],
        "featured": [{"id": "agnes-3.0-flash", "tag": "推荐"},
                     {"id": "agnes-2.5-flash", "tag": "推理·免费"}],
        "note": "没叫 agnes-1 / agnes-pro 这两个模型，旧版默认值会报 model_not_found。"
                "pro 系列要账户有额度。",
    },
    "amd": {
        "name": "AMD Radeon 开发者", "adapter": "openai", "group": "国内",
        "base_url": "https://developer.amd.com.cn/radeon/api/v1",
        "base_urls": ["https://developer.amd.com.cn/radeon/api/v1"],
        "docs": "https://developer.amd.com.cn/",
        # 网关本身就是 OpenAI 兼容层，/models 能拉到的都在这里。
        # Clef / d3 / d3-flash 是它内部的辅助路由服务（输出是 decision），
        # 混进候选池只会白撞一轮 400，所以不列。
        "models": ["DeepSeek-V4.1-Flash", "DeepSeek-V4-Flash", "GLM-5.3-Flash",
                   "Qwen3.8-27B", "MiniCPM-V-4.7-35B-A3B", "MiniCPM-V-4.7-1B",
                   "MiniCPM5-2B", "Gemma-4-31B-IT", "MiMo-V2.6-Flash"],
        "featured": [{"id": "DeepSeek-V4.1-Flash", "tag": "最新"},
                     {"id": "Qwen3.8-27B", "tag": "稳"},
                     {"id": "MiniCPM-V-4.7-35B-A3B", "tag": "看图"}],
        "note": "AMD Radeon 开发者平台，OpenAI 兼容。热门模型会排队"
                "（at capacity / 429 是并发限流，不是欠费），换个模型或等一会儿即可。",
    },
    "musespark": {
        "name": "Muse Spark", "adapter": "openai", "group": "国际",
        "base_url": "https://api.musespark.ai/v1",
        "docs": "https://musespark.ai",
        "models": ["muse-spark-1"],
        "featured": [{"id": "muse-spark-1", "tag": "最新"}],
        "note": "Muse Spark。若 base_url 与官方不符，请在设置里替换。",
    },
    "doubao": {
        "name": "豆包 / 火山方舟", "adapter": "openai", "group": "国内",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "docs": "https://console.volcengine.com/ark",
        "models": ["doubao-seed-1-6-250615", "doubao-1-5-pro-32k-250115",
                   "doubao-1-5-vision-pro-32k-250115"],
        "featured": [{"id": "doubao-seed-1-6-250615", "tag": "最新"}],
        # 方舟有两种填法：在线推理的模型名，或者你自建的「接入点 ID」（ep-xxxx）。
        # 自建推理点常见报 model_not_found，就是因为这里填了模型名而不是 ep id。
        "note": "方舟也支持填自建接入点 ID（ep-xxxx），两种都行。",
    },
    "siliconflow": {
        "name": "硅基流动 SiliconFlow", "adapter": "openai", "group": "国内",
        "base_url": "https://api.siliconflow.cn/v1",
        "docs": "https://cloud.siliconflow.cn/account/ak",
        "models": ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct",
                   "Qwen/Qwen2.5-7B-Instruct"],
        "featured": [{"id": "deepseek-ai/DeepSeek-V3", "tag": "常用"},
                     {"id": "Qwen/Qwen2.5-7B-Instruct", "tag": "免费额度"}],
        "note": "同一个 Key 能调很多开源模型，适合当备份。",
    },
    "openrouter": {
        "name": "OpenRouter", "adapter": "openai", "group": "国际",
        "base_url": "https://openrouter.ai/api/v1",
        "base_urls": ["https://openrouter.ai/api/v1"],
        "docs": "https://openrouter.ai/keys",
        # 这里默认只放 **:free 免费模型**。账户余额为 0 时，付费模型一律 402
        # （insufficient credits），混进候选池的结果就是每次任务先白撞几轮。
        # 充值之后想用付费模型，去设置里把这家的 models 加上
        # 比如 deepseek/deepseek-chat、anthropic/claude-sonnet-4.5 即可。
        "models": ["nvidia/nemotron-3-ultra-550b-a55b:free",
                   "recursive/flint-v1.0:free",
                   "cohere/north-mini-code:free",
                   "dots-studio/dots-3-note-preview:free",
                   "openrouter/free",
                   "google/gemma-4-31b-it:free",
                   "google/gemma-4-26b-a4b-it:free",
                   "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"],
        # 确定能聊的清单：只有这些算「敢放心交给它干活」的。
        # 刻意不放 lfm-1.7b / lfm-2.6b 这类超小模型 —— 它们连工具调用都调不对，
        # 顶上来只会一本正经地胡说八道，比直接报错更糟。
        "chat_models": ["nvidia/nemotron-3-ultra-550b-a55b:free",
                        "recursive/flint-v1.0:free",
                        "cohere/north-mini-code:free",
                        "dots-studio/dots-3-note-preview:free"],
        "featured": [{"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "tag": "免费·最强"},
                     {"id": "cohere/north-mini-code:free", "tag": "免费·代码"},
                     {"id": "openrouter/free", "tag": "免费·自动挑"}],
        "note": "余额为 0 时只有 :free 模型能跑，且每天有次数上限（不满 10 美元额度约 50 次/天）；"
                "充值 10 美元后上限提到 1000 次/天，付费模型也能用。"
                "一个 Key 打通多家，模型名带前缀（vendor/model）。",
    },
    "ollama": {
        "name": "Ollama (本地)", "adapter": "ollama", "group": "本地",
        "base_url": "http://localhost:11434",
        "docs": "https://ollama.com",
        "models": ["qwen2.5:1.5b", "qwen2.5:0.5b", "llama3.2:1b", "minimind"],
        "featured": [{"id": "qwen2.5:1.5b", "tag": "本地免费"},
                     {"id": "llama3.2:1b", "tag": "轻量"}],
        "note": "要在本机真的装了 Ollama 并且正在跑（`ollama serve`），否则选它会报"
                "「11434 连不上」。这里的模型不吃额度、也不花钱，连不上只说明服务没起。",
    },
    "lmstudio": {
        "name": "LM Studio (本地)", "adapter": "openai", "group": "本地",
        "base_url": "http://localhost:1234/v1",
        "docs": "https://lmstudio.ai",
        "models": ["local-model"],
        "featured": [{"id": "local-model", "tag": "本地"}],
    },
    "local_train": {
        # 这一项不是接口，是本机训练产物的入口：models 在 _all() 里动态填
        "name": "我的 AI（本机训练）", "adapter": "localtrain", "group": "本地",
        "base_url": "local://train",
        "docs": "",
        "models": [],
        "featured": [],
        "note": "把 training/output 里练好的模型直接接进对话，完全离线。"
                "注意：现在的产物是从零练的 tiny 模型（约 4MB），能接话但说不成语，"
                "当玩具/看流程可以，真活请交给云端或 AMD 那些大模型。",
    },
}


def _all(settings: dict) -> dict:
    merged = {pid: dict(meta) for pid, meta in PROVIDERS.items()}
    # 本机训练产物是动态的：每次列 provider 都重新扫一遍 training/output
    try:
        from . import localtrain
        arts = localtrain.artifacts(settings)
        ids = [a["id"] for a in arts]
        merged["local_train"]["models"] = ids
        merged["local_train"]["featured"] = ([{"id": ids[0], "tag": "刚练好"}] if ids else [])
        merged["local_train"]["model_labels"] = {a["id"]: a["label"] for a in arts}
    except Exception:
        pass
    for cp in settings.get("custom_providers", []):
        pid = cp.get("id")
        if not pid:
            continue
        merged[pid] = {
            "name": cp.get("name", pid),
            "adapter": cp.get("adapter", "openai"),
            "group": cp.get("group", "自定义"),
            "base_url": cp.get("base_url", ""),
            "base_urls": cp.get("base_urls", []) or [],
            "docs": cp.get("docs", ""),
            "models": cp.get("models", []) or [],
            "chat_models": cp.get("chat_models", []) or [],
            "featured": cp.get("featured", []) or [],
            "note": cp.get("note", ""),
            "custom": True,
        }
    for pid, override in (settings.get("providers") or {}).items():
        if pid in merged:
            for k in ("base_url", "models"):
                if override.get(k):
                    merged[pid][k] = override[k]
    return merged


def _featured(meta: dict) -> list[dict]:
    """Curated short list for the composer menu: the newest model + the free one."""
    models = meta.get("models") or []
    picked = [f for f in (meta.get("featured") or []) if f.get("id") in models]
    if picked:
        return picked
    # no curation (e.g. a custom provider): first model only, keeps the menu short
    return [{"id": models[0], "tag": "默认"}] if models else []


def provider_list(settings: dict) -> list[dict]:
    merged = _all(settings)
    out = []
    for pid, meta in merged.items():
        cfg = (settings.get("providers") or {}).get(pid, {})
        key = (cfg.get("api_key") or "").strip()
        out.append({
            "id": pid,
            "name": meta["name"],
            "adapter": meta["adapter"],
            "group": meta.get("group", ""),
            "base_url": cfg.get("base_url") or meta["base_url"],
            "default_base_url": meta["base_url"],
            "base_urls": sorted({*(meta.get("base_urls") or []),
                                 meta["base_url"]}),
            "docs": meta.get("docs", ""),
            "models": meta.get("models", []),
            "chat_models": meta.get("chat_models") or meta.get("models", []),
            "featured": _featured(meta),
            "note": meta.get("note", ""),
            "configured": (bool(meta.get("models")) if meta["adapter"] == "localtrain"
                           else bool(key) or meta["adapter"] == "ollama"),
            "local_model": meta["adapter"] == "localtrain",
            "model_labels": meta.get("model_labels", {}),
            "has_key": bool(key),
            # 混合模式要按「家 × 钥匙 × 模型」铺开，前端得知道这家有几把钥匙，
            # 才能把「12 家 46 个模型 6 把钥匙」这种话算准。
            "key_count": len(keys_of(settings, pid)),
            "key_hint": (key[:4] + "…" + key[-4:]) if len(key) > 8 else "",
            "custom": meta.get("custom", False),
        })
    return out


# 本机/内网请求必须绕过系统代理。
# 开着 VPN / 全局代理时，urllib 会把 127.0.0.1:8000 也发给代理，
# 结果是「自己部署的模型明明在跑，程序说连不上」—— 这种坑排查起来极费时间。
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_local_url(url: str) -> bool:
    """是不是本机 / 内网地址。这类地址上的服务一般不要 key，也不该走代理。"""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"):
        return True
    if host.startswith("127.") or host.endswith(".local"):
        return True
    if host.startswith("192.168.") or host.startswith("10."):
        return True
    if host.startswith("172."):
        try:
            if 16 <= int(host.split(".")[1]) <= 31:
                return True
        except (IndexError, ValueError):
            pass
    return False


def keys_of(settings: dict, provider_id: str) -> list[str]:
    """这一家所有能用的 Key，主 Key 排第一。

    一个账号的额度是按「账号」算的，按「模型」算不了 —— 所以「混合模式」要
    真的扛住欠费，光换模型没用，必须能换 Key。同一家的第二个、第三个 Key
    写在 providers.<id>.api_keys 里（数组），这里合并去重。
    """
    cfg = (settings.get("providers") or {}).get(provider_id) or {}
    raw = [cfg.get("api_key") or ""]
    extra = cfg.get("api_keys")
    if isinstance(extra, str):
        raw.extend(re.split(r"[\s,;]+", extra))
    elif isinstance(extra, (list, tuple)):
        raw.extend(extra)
    out: list[str] = []
    for k in raw:
        k = str(k or "").strip()
        if k and k not in out:
            out.append(k)
    return out


def key_count(settings: dict, provider_id: str) -> int:
    return max(1, len(keys_of(settings, provider_id)))


def resolve(provider_id: str, model: str, settings: dict, key_index: int = 0) -> dict:
    merged = _all(settings)
    if provider_id not in merged:
        raise ProviderError(f"未知的模型提供商: {provider_id}")
    meta = merged[provider_id]
    cfg = (settings.get("providers") or {}).get(provider_id, {})
    base_url = (cfg.get("base_url") or meta["base_url"]).rstrip("/")
    keys = keys_of(settings, provider_id)
    api_key = keys[key_index % len(keys)] if keys else ""
    adapter = meta["adapter"]
    if adapter == "localtrain":
        return {"id": provider_id, "name": meta["name"], "adapter": adapter,
                "base_url": "local://train", "api_key": "",
                "model": model or (meta["models"] or [""])[0]}
    if not base_url:
        raise ProviderError(f"{meta['name']} 未配置 base_url")
    # 本地 / 内网自建服务（vLLM、Ollama、LM Studio、公司内网）通常不验 key。
    # 这里不要求填，否则「自己微调完部署在 127.0.0.1:8000」反而用不了。
    if adapter != "ollama" and not api_key and not _is_local_url(base_url):
        raise ProviderError(f"{meta['name']} 还没有填写 API Key。请到「模型」面板填入。")
    return {
        "id": provider_id, "name": meta["name"], "adapter": adapter,
        "base_url": base_url, "api_key": api_key, "model": model or (meta["models"] or [""])[0],
    }


def _local_generate(messages: list[dict], p: dict, temperature: float,
                    max_tokens: int) -> str:
    """Run the trained artifact on this machine. No system prompt, no tools —
    small local models drown in instructions and start babbling."""
    from . import localtrain
    plain = [m for m in messages
             if m.get("role") in ("user", "assistant") and not _is_tool_result(m)]
    try:
        res = localtrain.generate(plain[-8:], p["model"], temperature=temperature,
                                  max_tokens=min(int(max_tokens), 512))
    except localtrain.LocalModelError as e:
        raise ProviderError(str(e))
    return res.get("text") or ""


def _friendly(code: int, body: str) -> str:
    """把各家五花八门的错误体翻成人话 + 下一步怎么做。"""
    low = body.lower()
    if "model_not_found" in low or "model not found" in low or "not available for your current group" in low:
        return ("模型名不存在或这组 Key 用不了。点卡片上的「拉取模型」拿真实模型名再选，"
                f"原始返回：{body[:200]}")
    if "insufficient" in low or "quota" in low or "balance" in low or "余额" in body:
        return f"账户额度不足（模型在、钱不够）。换免费款或去控制台充值。原始返回：{body[:200]}"
    # 「排队」和「欠费」是两回事，别混。AMD 那类共享算力平台常见。
    # 混成一句「额度不足」会让人跑去充钱，其实等十几秒就好了。
    if "at capacity" in low or "concurrency_rate_limit" in low or "模型并发" in body:
        return ("这个模型现在排队满了（并发限流），不是欠费。"
                "换同一家的另一个模型，或者等十几秒再试。"
                f"原始返回：{body[:200]}")
    if code in (401, 403) and ("invalid" in low or "unauthorized" in low or "api key" in low):
        return f"API Key 无效或没有权限（{code}）。重新复制一遍 Key，注意别带空格。原始返回：{body[:200]}"
    if code == 404:
        return (f"接口地址不对（404）。Base URL 一般要带 /v1，且是官方给的那个域名。"
                f"原始返回：{body[:200]}")
    if code == 429:
        return ("模型接口限流了（429，免费额度常见）。我已经自动退避重试过还是不行，"
                "说明这一分钟内请求确实太多——别再连续查了，等 30–60 秒再动。"
                f"原始返回：{body[:200]}")
    # 智谱网关在高负载/被限流时会返回 500 加一句「Request method 'GET' not supported」。
    # 我们发的明明是 POST，这话跟真实原因没关系，照抄出来只会把人带去查错方向
    # （我为此白查了半天「为什么请求变成 GET 了」）。如实说清是网关侧的问题。
    if "request method" in low and "not supported" in low:
        return ("模型网关自己在报错（它说「不支持 GET」，但我们发的是 POST，"
                "这话是它内部转发失败时编的，不用管）。多半是同时在跑的请求太多被限流了，"
                "等半分钟再试，或者把并发降到 1。"
                f"原始返回：{body[:200]}")
    return f"HTTP {code}: {body[:400]}"


def _retry_after(headers, fallback: float) -> float:
    """优先听服务端的 Retry-After，没有就用自己的指数退避。"""
    try:
        raw = (headers or {}).get("Retry-After")
        if raw:
            return max(1.0, min(float(str(raw).strip()), 30.0))
    except Exception:
        pass
    return fallback


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------
def _post(url: str, headers: dict, payload: dict, timeout: int = 180, retries: int = 3):
    """POST 并自动扛住 429 / 502 这类瞬时故障。

    长任务里模型被自己高频轮询打到限流是常事，直接抛给用户最难看；
    这里先按 Retry-After 或指数退避自己重试几次，实在不行才报错。
    """
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    open_fn = _LOCAL_OPENER.open if _is_local_url(url) else urllib.request.urlopen
    delay = 5.0
    for attempt in range(retries + 1):
        try:
            return open_fn(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:800]
            transient = e.code in (429, 500, 502, 503, 504)
            if transient and attempt < retries:
                wait = _retry_after(e.headers, delay)
                time.sleep(wait)
                # 免费档被限流时，3 秒退 7 秒是等不回来的（限流窗口通常按分钟算）。
                # 步子放大，宁可多等一会儿，也别连着打三次全失败——
                # 那三个失败还会把真正的错因盖住。
                delay = min(delay * 3, 30)
                continue
            raise ProviderError(_friendly(e.code, body)) from None
        except urllib.error.URLError as e:
            _u = urllib.parse.urlparse(url)
            host = _u.netloc or url
            port = _u.port
            local_host = (_u.hostname or "").lower() in (
                "localhost", "127.0.0.1", "0.0.0.0", "::1")
            # 本机服务没起的时候，最忌讳的就是甩一句「请检查网络/代理」——
            # 网络好得很，是那个服务没开。这两种错因要分开说，不然用户会去查错方向。
            if local_host and port == 11434:
                raise ProviderError(
                    "本机 Ollama 没在运行（11434 端口连不上）。"
                    "先开一个命令行窗口执行 `ollama serve` 让它跑起来，"
                    "再执行 `ollama pull qwen2.5:1.5b` 把模型拉下来；"
                    "装好之后这里不用改任何配置。"
                    f"（原始错误：{e.reason}）") from None
            if local_host and port == 1234:
                raise ProviderError(
                    "本机 LM Studio 服务没开（1234 端口连不上）。"
                    "打开 LM Studio → 左侧「Local Server」→ Start Server，"
                    "再在这里重试。"
                    f"（原始错误：{e.reason}）") from None
            raise ProviderError(
                f"网络错误：连不上 {host}（{e.reason}）。"
                f"请检查 Base URL 是否填成了官网域名（要填 API 域名，通常以 /v1 结尾），"
                f"以及本机网络/代理是否可用。"
            ) from None
        except TimeoutError:
            raise ProviderError(f"请求超时：{url} 超过 {timeout}s 没响应，"
                                f"换快一点的模型或稍后再试。") from None


def _get(url: str, headers: dict, timeout: int = 30):
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        raise ProviderError(f"HTTP {e.code}: {body}") from None
    except urllib.error.URLError as e:
        raise ProviderError(f"网络错误: {e.reason}") from None


def list_remote_models(provider_id: str, settings: dict | None = None) -> list[str]:
    """Ask the provider itself which models the key can actually use."""
    settings = settings or config.load_settings()
    merged = _all(settings)
    if provider_id not in merged:
        raise ProviderError(f"未知的模型提供商: {provider_id}")
    meta = merged[provider_id]
    cfg = (settings.get("providers") or {}).get(provider_id, {})
    base = (cfg.get("base_url") or meta["base_url"]).rstrip("/")
    key = (cfg.get("api_key") or "").strip()
    adapter = meta["adapter"]

    if adapter == "localtrain":
        from . import localtrain
        return localtrain.model_ids(settings)

    if adapter == "ollama":
        root = base[:-3] if base.endswith("/v1") else base
        with _get(root + "/api/tags", {}) as r:
            data = json.loads(r.read().decode("utf-8"))
        return sorted({m.get("name") for m in data.get("models", []) if m.get("name")})

    if not key:
        raise ProviderError(f"{meta['name']} 还没有填写 API Key。")

    if adapter == "anthropic":
        with _get(base + "/v1/models?limit=100",
                  {"x-api-key": key, "anthropic-version": "2023-06-01"}) as r:
            data = json.loads(r.read().decode("utf-8"))
        return [m.get("id") for m in data.get("data", []) if m.get("id")]

    if adapter == "google":
        url = base + "/v1beta/models?pageSize=200&key=" + urllib.parse.quote(key)
        with _get(url, {}) as r:
            data = json.loads(r.read().decode("utf-8"))
        out = []
        for m in data.get("models", []):
            name = (m.get("name") or "").replace("models/", "")
            if name:
                out.append(name)
        return out

    with _get(base + "/models", {"Authorization": "Bearer " + key}) as r:
        data = json.loads(r.read().decode("utf-8"))
    ids = [m.get("id") for m in data.get("data", []) if m.get("id")]
    # 生图/生视频的模型排后面：聊天用不上，排前面会让人误选
    media = ("image", "video", "embed", "tts", "whisper", "rerank")
    ids.sort(key=lambda m: 1 if any(k in m.lower() for k in media) else 0)
    return ids


def _split_system(messages: list[dict]) -> tuple[str, list[dict]]:
    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
    rest = [m for m in messages if m.get("role") != "system"]
    return system, rest


# ---------------------------------------------------------------------------
# Vision: attach images to the user turn that started this task
# ---------------------------------------------------------------------------
def _is_tool_result(m: dict) -> bool:
    return m.get("role") == "user" and str(m.get("content") or "").lstrip().startswith("<tool_result")


def with_images(messages: list[dict], images: list[dict] | None, adapter: str) -> list[dict]:
    """Rewrite the originating user message so it carries image parts.

    images = [{"mime": "image/png", "data": "<base64>"}]. Tool results are
    skipped when looking for the target, otherwise step 2+ of the agent loop
    would attach the picture to a shell output blob.
    """
    imgs = [i for i in (images or []) if i.get("data")]
    if not imgs:
        return messages
    out = [dict(m) for m in messages]
    target = None
    for m in reversed(out):
        if m.get("role") == "user" and not _is_tool_result(m):
            target = m
            break
    if target is None:
        return messages

    text = target.get("content") or ""
    if isinstance(text, list):
        text = " ".join(p.get("text", "") for p in text if isinstance(p, dict))
    if adapter == "openai":
        parts = [{"type": "text", "text": text}]
        parts += [{"type": "image_url",
                   "image_url": {"url": f"data:{i.get('mime', 'image/png')};base64,{i['data']}"}}
                  for i in imgs]
        target["content"] = parts
    elif adapter == "anthropic":
        parts = [{"type": "image",
                  "source": {"type": "base64", "media_type": i.get("mime", "image/png"),
                             "data": i["data"]}} for i in imgs]
        parts.append({"type": "text", "text": text})
        target["content"] = parts
    elif adapter == "google":
        target["content"] = {"parts":
                             [{"inline_data": {"mime_type": i.get("mime", "image/png"),
                                               "data": i["data"]}} for i in imgs]
                             + [{"text": text}]}
    elif adapter == "ollama":
        target["images"] = [i["data"] for i in imgs]
    else:
        return messages
    return out


def _google_contents(rest: list[dict]) -> list[dict]:
    out = []
    for m in rest:
        c = m.get("content")
        if isinstance(c, dict) and "parts" in c:
            parts = c["parts"]
        elif isinstance(c, list):
            parts = c
        else:
            parts = [{"text": c or ""}]
        out.append({"role": ("model" if m["role"] == "assistant" else "user"), "parts": parts})
    return out


# ---------------------------------------------------------------------------
# 实测速度 + 自动切换
#
# 有的中转站会把整包生成完才回数据（实测某个 flash 模型回两个字的「收到」
# 要 44 秒才出第一个字节）。这种站一旦被选为当前模型，用户看到的就是
# 「点了没反应，过几分钟报一个 180s 超时」。所以这里做三件事：
#   ① 记下每家实测的首字节耗时，按快的排前面；
#   ② 当前这家超时/连不上，自动换下一家继续，并把换家的事实告诉用户；
#   ③ 单次请求的超时压到能忍的范围（默认 110s），不再干等 180s。
# ---------------------------------------------------------------------------
_SPEED_FILE = config.DATA_DIR / "provider_speed.json"
_SPEED: dict[str, float] = {}


def _load_speed() -> None:
    global _SPEED
    if _SPEED:
        return
    try:
        if _SPEED_FILE.exists():
            raw = json.loads(_SPEED_FILE.read_text(encoding="utf-8"))
            _SPEED = {str(k): float(v) for k, v in raw.items()}
    except Exception:
        _SPEED = {}


def note_speed(provider_id: str, seconds: float) -> None:
    """记一次真实耗时（指数平滑，别让一次抖动把结论带偏）。"""
    _load_speed()
    old = _SPEED.get(provider_id)
    _SPEED[provider_id] = round(seconds if old is None else old * 0.6 + seconds * 0.4, 2)
    try:
        _SPEED_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SPEED_FILE.write_text(json.dumps(_SPEED, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def speed_report() -> dict:
    _load_speed()
    return dict(sorted(_SPEED.items(), key=lambda kv: kv[1]))


# ---------------------------------------------------------------------------
# 健康度 / 失败冷却
#
# 「自动换家」原来是个半截功能：换过去就完了，下一轮还从挂掉的那家开始撞。
# 实测 Agnes 中转会连续 110 秒不吐首字节，于是每一轮都先白等 110 秒才换家 ——
# 用户感受是「每次都卡两分钟」，而日志里明明写着「已自动换家」。
# 现在挂过的家进冷却期，冷却期内排到最后：别人能顶就不去撞它。
# ---------------------------------------------------------------------------
_HEALTH_FILE = config.DATA_DIR / "provider_health.json"
_HEALTH: dict[str, dict] = {}       # pid -> {until, reason, fails, ok_at, last_error}


def _load_health() -> None:
    global _HEALTH
    if _HEALTH:
        return
    try:
        if _HEALTH_FILE.exists():
            raw = json.loads(_HEALTH_FILE.read_text(encoding="utf-8"))
            _HEALTH = {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        _HEALTH = {}


def _save_health() -> None:
    try:
        _HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        _HEALTH_FILE.write_text(json.dumps(_HEALTH, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    except Exception:
        pass


def _cooldown_for(e: Exception) -> tuple[int, str]:
    """挂一次，多久之内别再拿它当第一选择。

    分类是因为代价不一样：Key 错、余额空，冷却期内重试一百次也是错的；
    而一次超时很可能只是网络抖，90 秒后该给它机会。
    """
    msg = str(e)
    low = msg.lower()
    if "key 无效" in low or "401" in msg or "403" in msg:
        return 600, "Key 无效或无权限"
    if "额度" in msg or "余额" in msg or "quota" in low or "balance" in low:
        return 900, "额度不足"
    if "429" in msg or "限流" in msg:
        return 45, "限流"
    if "超时" in msg or "timed out" in low or "timeout" in low:
        return 90, "超时"
    return 60, "调用失败"


def note_failure(provider_id: str, e: Exception) -> None:
    _load_health()
    sec, why = _cooldown_for(e)
    rec = _HEALTH.setdefault(provider_id, {})
    rec["until"] = round(time.time() + sec, 1)
    rec["reason"] = why
    rec["fails"] = int(rec.get("fails") or 0) + 1
    rec["last_error"] = str(e)[:300]
    _save_health()


def note_success(provider_id: str) -> None:
    """成功一次就把冷却清掉 —— 冷却是为了少撞墙，不是为了记仇。"""
    _load_health()
    rec = _HEALTH.get(provider_id)
    if rec:
        rec.pop("until", None)
        rec.pop("reason", None)
        rec["ok_at"] = round(time.time(), 1)
        rec["fails"] = 0
        _save_health()


def cooldown_left(provider_id: str) -> float:
    """还剩多少秒冷却。0 表示现在就能用。"""
    _load_health()
    rec = _HEALTH.get(provider_id) or {}
    try:
        left = float(rec.get("until") or 0) - time.time()
    except (TypeError, ValueError):
        return 0.0
    return round(left, 1) if left > 0 else 0.0


def health_report(settings: dict | None = None) -> list[dict]:
    """给界面看：每家现在能不能用、为什么不能用、多久之后解封。"""
    settings = settings or config.load_settings()
    merged = _all(settings)
    _load_health()
    _load_speed()
    out = []
    for pid, meta in merged.items():
        cfg = (settings.get("providers") or {}).get(pid) or {}
        has_key = bool((cfg.get("api_key") or "").strip())
        rec = _HEALTH.get(pid) or {}
        left = cooldown_left(pid)
        out.append({
            "id": pid, "name": meta.get("name", pid), "has_key": has_key,
            "adapter": meta.get("adapter", ""),
            "cooldown_sec": left,
            "cooling": left > 0,
            "reason": rec.get("reason") or "",
            "fails": int(rec.get("fails") or 0),
            "speed": _SPEED.get(pid),
            "active": pid == settings.get("active_provider"),
        })
    out.sort(key=lambda r: (not r["active"], r["cooling"], r["speed"] or 999))
    return out


def _req_timeout(settings: dict, provider_id: str | None = None) -> int:
    """这一家这次最多等多久。

    一刀切 110 秒对两类公司都不合适。实测（data/provider_speed.json）：
      deepseek 平均 17 秒 —— 等 110 秒纯属白等，卡住了也要拖两分钟才换家；
      agnes    平均 51 秒 —— 110 秒常年踩线，一超就换家，换完又是 110 秒。
    所以按这家自己的实测平均 ×3 给：快的快速换家，慢的不误杀。
    """
    try:
        base = max(20, min(int(settings.get("request_timeout") or 110), 600))
    except Exception:
        base = 110
    if not provider_id:
        return base
    try:
        _load_speed()
        sp = _SPEED.get(provider_id)
    except Exception:
        sp = None
    if not sp or sp <= 0:
        return base
    # 封顶 300 秒：5 分钟连第一个字节都吐不出来，基本等于这家挂了，
    # 再等下去只是把用户的耐心拿去陪葬。
    # 下限给 90 秒：写一个几 KB 的文件要连续吐 2000+ token，实测均值×3 常常
    # 落在 60 秒上下，正好卡在「快写完了」的位置上被误杀 —— 这是最气人的一种失败：
    # 文件没写成，模型还以为自己写完了。
    return max(90, min(300, int(sp * 3)))


def _note_if_timeout(provider_id: str, e: Exception, settings: dict) -> None:
    """超时也是一种「耗时观测」：它至少花了这么久。

    没有这个，超时的代价只落在用户身上。实测症状：agnes 对长上下文的
    大请求连续超时三次，每轮白等 110 秒，换了家还是同样的额度 ——
    因为超时的请求从来没被记进速度表。把超时值当成一次真实耗时记下来，
    下次给这家的额度就会自动放大，直到它能出字为止。
    成功一次之后，note_speed 按真实耗时平滑回落，不会一直卡在封顶值。
    """
    msg = str(e)
    if not (isinstance(e, TimeoutError) or "超时" in msg
            or "timed out" in msg.lower() or "第一个字节" in msg):
        return
    try:
        note_speed(provider_id, float(_req_timeout(settings, provider_id)))
    except Exception:
        pass


def _retriable(e: Exception) -> bool:
    """值得换一家再试吗。

    原来 401/403 不换家，理由是「key 错换谁都一样」—— 这句在单家世界上成立，
    在多家里是错的：Agnes 的 key 失效，不代表智谱也不能用。用户要的正是
    「一家不行换另一家」，所以 Key 类错误也必须换。
    """
    msg = str(e)
    if isinstance(e, TimeoutError) or "超时" in msg or "timed out" in msg.lower():
        return True
    for token in ("429", "500", "502", "503", "504", "连不上", "网络错误",
                  "Connection", "temporarily", "overloaded",
                  "401", "403", "Key 无效",
                  "没有 choices", "rate limit", "限流", "空响应"):
        if token in msg:
            return True
    # 404 也换一家试试：实测同一家的网关会时不时回
    # 「Invalid URL (GET /v1/chat/completions)」这种 404，过几秒又好了。
    # 真配错的 Base URL 换一家也是对的处置。代价只是多试一次，比整轮任务
    # 因为一次抽风直接中断划算得多。
    if "404" in msg:
        return True
    return False


def _net_error(e: Exception, settings: dict, provider_id: str | None = None) -> ProviderError:
    """把 socket 层异常翻译成能看懂的话。

    读取阶段超时抛的是 TimeoutError（不是 ProviderError），如果不转换，
    自动切换那一层根本接不住，用户只会看到一个裸的 Python 报错。
    """
    if isinstance(e, TimeoutError) or "timed out" in str(e).lower():
        return ProviderError(
            f"模型 {_req_timeout(settings, provider_id)} 秒没返回第一个字节。"
            f"这种「先攒完再一次性发」的中转站不适合当主模型，"
            f"建议换成能边算边吐的（DeepSeek 官方 / 智谱），已尝试自动换一家。")
    return ProviderError(f"网络中断：{type(e).__name__} {str(e)[:200]}")


_WEAK_HINT = re.compile(r"(flash|mini|tiny|nano|lite|air|small|turbo|fast)", re.I)
_STRONG_HINT = re.compile(r"(pro|max|plus|ultra|reasoner|coder|code|opus|sonnet|4\.6|4\.7|v4)", re.I)


def _model_rank(name: str) -> int:
    """同一家里挑谁顶上去：优先 coder/pro，其次避开 flash/air 这类轻量版。"""
    score = 0
    if _STRONG_HINT.search(name):
        score += 2
    if _WEAK_HINT.search(name):
        score -= 3
    if "coder" in name.lower() or "code" in name.lower():
        score += 3
    return score


def _pick_model(pid: str, models: list[str], settings: dict) -> str:
    """挑一家能顶上的模型：先看实测过能用的，再按强弱排。"""
    models = [m for m in models if m]
    if not models:
        return ""
    usable = ((settings.get("model_speed") or {}).get(pid) or {})
    def key(m: str):
        return (-(usable.get(m) or 0), -_model_rank(m), len(m))
    return sorted(models, key=key)[0]


HYBRID = "hybrid"
# 「这些模型不能聊」的黑名单词。生图生视频混进候选池，每次都要白等一轮 400。
_MEDIA_MODEL = re.compile(r"(image|video|embed|tts|whisper|rerank|ocr|speech)", re.I)


# 「上一轮是谁干成的」。混合模式每一轮都会重排候选表，如果不记住上一轮的结果，
# 一个要做 8 轮工具调用的任务会在 8 家模型之间来回跳：
# 上下文风格突变、工具调用格式对不上，最后连文件都写不完。
# 记住 10 分钟，够覆盖一个任务；用户换任务时也基本会重新点一次。
_LAST_GOOD: dict = {}
_LAST_GOOD_TTL = 600.0


def _note_good(pid: str, model: str) -> None:
    _LAST_GOOD.clear()
    _LAST_GOOD.update({"pid": pid, "model": model, "t": time.time()})


def _last_good() -> tuple[str, str] | None:
    try:
        if time.time() - float(_LAST_GOOD.get("t") or 0) > _LAST_GOOD_TTL:
            return None
        pid = _LAST_GOOD.get("pid") or ""
        return (pid, _LAST_GOOD.get("model") or "") if pid else None
    except Exception:
        return None


def hybrid_on(settings: dict) -> bool:
    return (settings.get("routing_strategy") == HYBRID
            or (settings.get("active_provider") in ("hybrid", "auto")
                and settings.get("routing_strategy") != "primary"))


def _chat_models_of(pid: str, meta: dict, settings: dict) -> list[str]:
    """这家能拿来聊的模型，强的在前。

    混合模式要「所有模型自动接力」，所以这里给出的是**整张表**而不是挑一个：
    强的先上，弱的垫底。生图 / 生视频 / 向量化这些一定剔掉 —— 它们一旦被选中，
    每次都是先白等一轮 400 才换人，用户看到的就是「莫名其妙卡十几秒」。
    """
    cfg = (settings.get("providers") or {}).get(pid) or {}
    raw = list(cfg.get("models") or meta.get("models") or [])
    named = [str(m) for m in (meta.get("chat_models") or []) if m]
    out: list[str] = []
    for m in raw:
        m = str(m or "")
        if not m or _MEDIA_MODEL.search(m) or m in out:
            continue
        out.append(m)
    # chat_models 是「确定能聊」的清单：不在清单里的排后面垫底，
    # 但不清除 —— 用户自己刷出来的新模型可能比清单还新。
    def key(m: str):
        return (0 if (not named or m in named) else 1, -_model_rank(m), len(m))
    return sorted(out, key=key)


_KEY_ERR = ("401", "403", "429", "402", "余额", "欠费", "quota", "insufficient",
            "额度", "key 无效", "invalid api key", "unauthorized", "rate limit",
            "限流", "too many requests", "billing")


# 同一把钥匙连续失败几个不同模型，才认定「这把钥匙不行」。
# 为什么不失败一次就判定？Agnes 的 pro 系列是「模型单独要额度」，
# 报错和「账户欠费」长得一模一样（都是 insufficient_user_quota）。
# 一次就判死，会把整家跳过 —— 而它的 agnes-3.0-flash 明明好好的。
# 换成「同一把钥匙挂了 4 个不同模型才判死」，两种情形都能过。
_KEY_FAIL_LIMIT = 4

_AUTH_ERR = ("401", "403", "key 无效", "invalid api key", "unauthorized",
             "无权限", "authentication")


def _is_auth_error(e: Exception) -> bool:
    low = str(e).lower()
    return any(t in low for t in _AUTH_ERR)


def _is_key_error(e: Exception) -> bool:
    """这次失败是「这把钥匙不行」还是「这个模型不行」。

    这个区分决定了要不要继续拿同一把钥匙试别的模型：
      · 余额 / 限流 / Key 无效  → 换模型没用，同一家会一起挂，得换钥匙或换家；
      · 模型名不存在 / 参数错   → 换钥匙没用，得换模型。
    不区分的话，混合模式会在一个欠费账号上把十几个模型挨个试一遍，
    每次都等一轮超时 —— 那正是「混合模式反而更慢」的根源。
    """
    msg = str(e).lower()
    return any(t in msg for t in _KEY_ERR)


def _interleave(models: list[str]) -> list[str]:
    """大模型和小模型交替排：强 → 便宜 → 强 → 便宜。

    只按强弱排（全部大模型在前）有个致命副作用：有的账号是「大模型要额外
    额度、小模型免费」，大模型连挂四个，混合模式就把这把钥匙判死了，
    根本轮不到那个免费的。交替之后，第二个候选就是便宜款 —— 账号到底
    「全欠费」还是「只是大模型欠费」，一步就能分清。
    """
    strong = [m for m in models if not _WEAK_HINT.search(m)]
    weak = [m for m in models if _WEAK_HINT.search(m)]
    out: list[str] = []
    while strong or weak:
        if strong:
            out.append(strong.pop(0))
        if weak:
            out.append(weak.pop(0))
    return out


def _failover_order(settings: dict, pid: str, model: str,
                    images: list[dict] | None = None,
                    hybrid: bool | None = None) -> list[tuple[str, str, int]]:
    """依次尝试的候选表：(提供商, 模型, 第几把钥匙)。

    三种策略（settings.routing_strategy）：
      · primary（默认）：固定的主力 + 备份。主力没问题就一直用它 ——
        换来换去会让同一个任务的上下文在不同模型间漂移，输出风格突变，
        工具调用格式也可能对不上。
      · round_robin：每次换下一家当主力，用来摊额度、或比较两家质量。
      · hybrid：主力只是「排第一」，后面把**所有已配置家的所有聊天模型**
        按强弱铺开，再叠上每一家的多把钥匙。一家干不了就换下一家，
        一把钥匙欠费就换下一把。代价是偶尔会用上弱模型，换来的是
        「任务不会因为某一家欠费就整个停摆」。
    """
    merged = _all(settings)
    _load_health()
    _load_speed()
    if hybrid is None:
        hybrid = hybrid_on(settings)
    if pid in ("hybrid", "auto", ""):
        pid, model = "", ""

    # 用户选了本机模型，就只在本机跑，不往云端接力。
    # 以前它会一路接力到云端，而云端那家恰好欠费，最后抛给用户的是
    # 「账户额度不足（模型在、钱不够）」—— 看着像「本地模型也要钱」，
    # 其实是 Ollama 压根没启动。本地模型的意义就是免费、数据不出门，
    # 悄悄转云端既花钱又违背用户的明确选择，还盖住了真正的错因。
    _local_pid = bool(pid) and (merged.get(pid) or {}).get("adapter") in (
        "ollama", "localtrain", "lmstudio")

    def _base_of(other: str, meta: dict) -> str:
        return (((settings.get("providers") or {}).get(other) or {}).get("base_url")
                or meta.get("base_url") or "")

    healthy: list[str] = []
    cooling: list[str] = []
    for other, meta in merged.items():
        adapter = meta.get("adapter")
        # 本机 ollama 没起的时候连不上，白白拖时间：只有它当前被选中才用
        if adapter == "ollama" and other != pid:
            continue
        # LM Studio 同理，而且更坑：它的 base_url 是 127.0.0.1，会被下面那条
        # 「本机服务不需要 key」放进来当备胎。主力一失败就换它，换完报
        # 「连不上 localhost:1234」—— 把真正的错因（key 过期 / 429）盖得严严实实。
        if other == "lmstudio" and other != pid:
            continue
        # 没有 key 的一律跳过 —— 除非它是本机/内网的自建服务（本地服务通常不验 key）。
        # 以前这里无条件跳过，导致「自己微调完部署在 127.0.0.1」永远轮不到。
        # 本机训练产物也走这条路：它的 base_url 是 local://train，
        # 按 URL 判断不算「本机」，以前会被当成「没配 Key」直接踢掉 ——
        # 结果用户选中「我的 AI（本机训练）」时一个候选都没有，只回一句
        # 「所有模型提供商都不可用」。适配器是 localtrain 就不用 key。
        if (not keys_of(settings, other)
                and not _is_local_url(_base_of(other, meta))
                and meta.get("adapter") != "localtrain"):
            continue
        # 本机小模型不进接力池：它顶上来只会一本正经地胡说八道，
        # 比直接报错更糟 —— 用户要的是「任务做完」，不是「有回复」。
        # 只有用户自己明确选了它，才让它上场。
        if adapter == "localtrain" and other != pid:
            continue
        if adapter == "localtrain" and not (meta.get("models")):
            continue
        (cooling if cooldown_left(other) > 0 else healthy).append(other)

    # 主力在健康名单里就排第一（primary 策略）；不在就去冷却堆里待着
    if settings.get("routing_strategy") == "round_robin" and len(healthy) > 1:
        start = _bump_cursor(len(healthy))
        healthy = healthy[start:] + healthy[:start]
    else:
        # 注意这里的 it 是 **provider id 字符串**，不是 (id, model) 元组。
        # 以前写成 it[0] 取的是首字母（"z" / "a" / "o"），于是「主力排第一」
        # 和「按实测速度排」这两条全都没生效 —— 顺序退化成注册表顺序，
        # 用户明明把别家设成主力，请求却还是先撞 PROVIDERS 里第一个。
        healthy.sort(key=lambda it: (it != pid, _SPEED.get(it, 999)))

    # 冷却中的按「谁先解封」排，全挂的时候至少先用快解封的
    cooling.sort(key=lambda it: cooldown_left(it))

    want_vision = bool(images)
    # 每家的完整尝试序列，先按家单独排好，最后再决定怎么交织。
    homes: list[list[tuple[str, str, int]]] = []
    n_healthy = 0
    for hi, other in enumerate(healthy + cooling):
        if hi == len(healthy):
            n_healthy = len(homes)
        meta = merged[other]
        if hybrid:
            models = _chat_models_of(other, meta, settings)
        else:
            one = model if other == pid else _pick_model(
                other, list(meta.get("models") or []), settings)
            models = [one] if one else []
        if other == pid and model and hybrid:
            models = [model] + [m for m in models if m != model]
        if not models:
            continue
        # 带图的时候让能看图的先上：不然第一轮必然白瞎一次 400，
        # 白等十几秒还看不出是「模型不支持图片」还是「网络挂了」。
        if want_vision:
            models.sort(key=lambda m: (0 if _looks_vision(m) else 1))
        nk = key_count(settings, other)
        if hybrid:
            models = _interleave(models)
        # 钥匙放在外层：先把这个家的模型在一把钥匙上过一遍，再换下一把。
        # 反过来（模型在外层）会有一个很贵的毛病：钥匙余额空了，同一个模型
        # 会拿三把钥匙各撞一次，用户看到的就是「换了三次还在报同一个错」。
        seq: list[tuple[str, str, int]] = []
        for ki in range(nk):
            for m in models:
                seq.append((other, m, ki))
        if seq:
            homes.append(seq)

    def _weave(group: list[list[tuple[str, str, int]]]) -> list[tuple[str, str, int]]:
        """一家一家倒干净（group 只有一家 / 非混合模式）。"""
        if not group:
            return []
        if not hybrid or len(group) < 2:
            return [x for s in group for x in s]
        # 混合模式按「轮次」交织：每家先出 1 号种子，再各家出 2 号种子……
        # 为什么不能一家倒干净再换下一家？因为预算是有限的（默认 24 次），
        # 而智谱一家就占了 12 个模型 × 3 把钥匙 = 36 个候选。家在外层时，
        # 预算会在智谱一家身上耗光，后面排着的 Agnes / OpenRouter 一次都
        # 轮不到 —— 用户看到的就是「明明还有好几家能用，它却一直报同一家」。
        # 交织之后，5 家 × 4~5 轮正好吃满预算，每家都有机会上场。
        out: list[tuple[str, str, int]] = []
        depth = max(len(x) for x in group)
        for r in range(depth):
            for s in group:
                if r < len(s):
                    out.append(s[r])
        return out

    # 冷却中的家（刚欠费 / Key 错）排在健康家之后，只在前面全挂时才登场，
    # 不然它们每轮都吃一次预算，24 次里能被几个必然失败的请求吃掉不少。
    order = _weave(homes[:n_healthy]) + _weave(homes[n_healthy:])

    if _local_pid:
        order = [t for t in order if t[0] == pid]

    # 上一轮干成的那一对排第一：任务中途不换人，风格和工具格式才稳。
    pref = _last_good() if hybrid else None
    if pref:
        for idx, (p_, m_, _k) in enumerate(order):
            if (p_, m_) == pref:
                order.insert(0, order.pop(idx))
                break
    return order


def _looks_vision(model: str) -> bool:
    low = (model or "").lower()
    return any(h in low for h in ("-vl", "vision", "glm-4.5v", "glm-4.6v",
                                  "gpt-4o", "gpt-5", "gemini", "claude",
                                  "qwen-vl", "omni", "minicpm-v"))


_ROUTE_FILE = config.DATA_DIR / "route_cursor.json"


def _bump_cursor(total: int) -> int:
    """轮换用的游标。落盘是为了重启之后接着轮，不从第一格重来。"""
    idx = 0
    try:
        if _ROUTE_FILE.exists():
            idx = int(json.loads(_ROUTE_FILE.read_text(encoding="utf-8")).get("i") or 0)
    except Exception:
        idx = 0
    idx = (idx + 1) % max(1, total)
    try:
        _ROUTE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _ROUTE_FILE.write_text(json.dumps({"i": idx}), encoding="utf-8")
    except Exception:
        pass
    return idx


# ---------------------------------------------------------------------------
# Non-streaming completion
# ---------------------------------------------------------------------------
def complete(messages: list[dict], settings: dict | None = None,
             provider_id: str | None = None, model: str | None = None,
             temperature: float | None = None, max_tokens: int | None = None,
             images: list[dict] | None = None,
             tools: list[dict] | None = None,
             tool_choice: str | None = None,
             allow_failover: bool = True) -> dict:
    """拿一次完整回复。当前这家超时会自动换下一家，换过就写进 failover 字段。

    这一点很关键：用户看到的「跑了一半没反应」常常就是某家中转站吞了请求，
    干等着只会让人以为程序死了。宁可换一家、并在界面说清楚。
    """
    settings = settings or config.load_settings()
    base_pid = provider_id or settings["active_provider"]
    base_model = model or settings["active_model"]
    hybrid = allow_failover and provider_id is None and hybrid_on(settings)
    if allow_failover:
        order = _failover_order(settings, base_pid, base_model, images, hybrid=hybrid)
    else:
        order = [(base_pid, base_model, 0)]
    last: Exception | None = None
    first: Exception | None = None
    dead_keys: set[tuple[str, int]] = set()
    dead_pids: set[str] = set()
    tried_for_key: dict[tuple[str, int], set[str]] = {}
    tried: list[str] = []
    budget = _try_budget(settings, hybrid)
    t_start = time.time()
    deadline = _time_budget(settings, hybrid)
    for i, (pid, mdl, ki) in enumerate(order):
        # 这把钥匙这一轮已经证明不行（欠费 / 无效），换模型也是白试
        if pid in dead_pids or (pid, ki) in dead_keys:
            continue
        if len(tried) >= budget or time.time() - t_start > deadline:
            break
        t0 = time.time()
        try:
            res = _complete_once(messages, settings, pid, mdl, temperature, max_tokens,
                                 images, ki, retries=(1 if hybrid else 3),
                                 tools=tools, tool_choice=tool_choice)
            note_speed(pid, time.time() - t0)
            note_success(pid)
            if hybrid:
                _note_good(pid, mdl)
            if pid != base_pid or ki > 0 or (hybrid and tried):
                used = _all(settings).get(pid, {})
                name = used.get("name") or pid
                keynote = f"（第 {ki + 1} 把钥匙）" if ki else ""
                chain = _short_chain(tried)
                if hybrid:
                    # 没有失败链时别写成「接力：，最后用的是」——那半截标点很扎眼
                    head = f"混合模式接力：{chain} → " if chain else "混合模式："
                    res["failover"] = f"{head}{name} / {mdl}{keynote}"
                else:
                    left = cooldown_left(base_pid)
                    rec = (_HEALTH.get(base_pid) or {}) if left else {}
                    main_name = _all(settings).get(base_pid, {}).get("name") or base_pid
                    why = (f"主力 {main_name} 刚失败过（{rec.get('reason')}），"
                           f"{left:.0f} 秒后自动解封；" if left else "")
                    res["failover"] = f"{why}这一次用的是 {name} / {mdl}{keynote}"
                res["failover_from"] = base_pid
            res.setdefault("provider_id", pid)
            res.setdefault("key_index", ki)
            return res
        except ProviderError as e:
            last = e
            if first is None:
                first = e
            note_failure(pid, e)
            _note_if_timeout(pid, e, settings)
            _mark_key_fail(pid, ki, mdl, e, dead_keys, dead_pids,
                           tried_for_key, settings)
            tried.append(f"{pid}/{mdl}{('#' + str(ki + 1)) if ki else ''}")
            if _hopeless(e) or (not _retriable(e) and not hybrid):
                raise
        except Exception as e:
            conv = _net_error(e, settings, pid)
            if first is None:
                first = conv
            note_failure(pid, conv)
            _note_if_timeout(pid, conv, settings)
            _mark_key_fail(pid, ki, mdl, conv, dead_keys, dead_pids,
                           tried_for_key, settings)
            tried.append(f"{pid}/{mdl}")
            if _hopeless(conv) or (not _retriable(conv) and not hybrid):
                raise conv from None
            last = conv
    if last is None:
        raise ProviderError("所有模型提供商都不可用")
    # 全挂了的时候，别只把「最后一站」的错甩出来。
    # 用户设的主力是 A，最后报的却是 C 欠费 —— 会让人以为 A 也要钱。
    # 把主力的原始错因放在最前面，接力情况跟在后面。
    if first is not None and str(first) != str(last):
        _n = _all(settings).get(base_pid, {}).get("name") or base_pid
        raise ProviderError(
            f"主力 {_n} 失败：{first}\n"
            f"自动接力又试了 {max(0, len(tried) - 1)} 家，最后一站也失败：{last}")
    raise last


def _short_chain(tried: list[str], keep: int = 3) -> str:
    """失败链只留最后几站，不然界面上一行字能拉出一屏。"""
    if not tried:
        return ""
    tail = tried[-keep:]
    head = "等 " + str(len(tried)) + " 次失败 → " if len(tried) > keep else ""
    return head + " → ".join(tail)


# 这些错「换谁都一样」：上下文爆了、内容被审、请求体不合法。
# 混合模式如果对它们也无脑往下换，一个本来该 5 秒报错的任务会拖成 5 分钟。
# 注意：不能把 "invalid_request_error" 放进来。错误文案会把原始返回体一起带上，
# 而 DeepSeek 的「余额不足」恰恰也标着 invalid_request_error ——
# 放进来会让「欠费」被误判成「请求本身有问题」，于是当场放弃、不再换家，
# 正好把混合模式要救的那一类故障给挡在门外。
_HOPELESS = ("context_length", "context length", "maximum context", "too many tokens",
             "413", "content policy", "content_filter", "审核", "敏感")


def _hopeless(e: Exception) -> bool:
    msg = str(e).lower()
    return any(t in msg for t in _HOPELESS)


def _mark_key_fail(pid: str, ki: int, mdl: str, e: Exception,
                   dead_keys: set, dead_pids: set,
                   tried_for_key: dict, settings: dict) -> None:
    """给「这把钥匙还行不行」记账。

    两条线分开判：
      · 认证类（401/403/Key 无效）—— 一把钥匙一次就够，直接判死；
      · 额度 / 限流类 —— 必须挂满 4 个**不同**模型才算，否则 Agnes 那种
        「pro 系列要单独额度」会被误判成「整个账号欠费」，把能用的家跳过，
        而它的 agnes-3.0-flash 明明好好的。
    同一家的钥匙全判死 → 整家跳过。不跳的话，一个有 12 个模型的欠费账号
    会把尝试预算全吃光，后面能用的家一个也轮不到。
    """
    if not _is_key_error(e):
        return
    if _is_auth_error(e):
        dead_keys.add((pid, ki))
    else:
        seen = tried_for_key.setdefault((pid, ki), set())
        seen.add(mdl)
        if len(seen) >= _KEY_FAIL_LIMIT:
            dead_keys.add((pid, ki))
    if all((pid, k) in dead_keys for k in range(key_count(settings, pid))):
        dead_pids.add(pid)


def _try_budget(settings: dict, hybrid: bool) -> int:
    """这一轮最多试几个候选。

    混合模式的理论池子能有几十个（家 × 模型 × 钥匙），真全试完要几十分钟，
    用户早就以为卡死了。上限默认 24 次 —— 得让「某家三把钥匙全欠费」这种
    最坏情况也走得过去：一把钥匙连挂 4 个模型才判死，3 把就是 12 次，
    再留一点给下一家。设成 12 正好卡在换家前一步用光，白等一圈。
    """
    if not hybrid:
        return 1 << 30
    try:
        n = int(settings.get("hybrid_max_tries") or 24)
    except Exception:
        n = 24
    return max(4, min(n, 80))


def _time_budget(settings: dict, hybrid: bool) -> float:
    """这一轮最多耗多久（秒）。次数管不住的是「每次都很慢」：
    8 家轮流超时 90 秒，次数还没到，用户已经等了十分钟。"""
    if not hybrid:
        return 1e9
    try:
        n = float(settings.get("hybrid_timeout") or 240)
    except Exception:
        n = 240.0
    return max(60.0, min(n, 1200.0))


# 原生函数调用只在真正支持的适配器上开。
# anthropic / google 的 tools 格式要单独转换，没做之前一律走文本标签，功能不丢只是更容易写歪。
_TOOL_ADAPTERS = ("openai", "ollama")


def supports_tools(settings: dict | None = None, provider_id: str | None = None) -> bool:
    """这家能不能吃 OpenAI 格式的 tools（`[{"type":"function",...}]`）。"""
    try:
        settings = settings or config.load_settings()
        pid = provider_id or settings.get("active_provider")
        meta = _all(settings).get(pid) or {}
        return (meta.get("adapter") or "") in _TOOL_ADAPTERS
    except Exception:
        return False


# 名字里带这些的，基本都能看图。名字判断不完美，但比「一律当能看」安全：
# 给纯文本模型发图，运气好是报错，运气不好是把图当乱码塞进上下文。
def supports_vision(settings: dict | None = None, provider_id: str | None = None,
                    model: str | None = None) -> bool:
    """当前（或指定）模型能不能读图片。

    判断顺序：显式白/黑名单 > 名字特征。
    用户可以在 settings 里写 vision_models: ["xxx"] 白名单，或
    vision_none: ["zzz"] 黑名单 —— 名字判断总有例外，得留个手动开关。
    """
    try:
        settings = settings or config.load_settings()
        mdl = str(model or settings.get("active_model") or "").lower()
        allow = [str(x).lower() for x in (settings.get("vision_models") or []) if str(x).strip()]
        deny = [str(x).lower() for x in (settings.get("vision_none") or []) if str(x).strip()]
        if any(a in mdl for a in allow):
            return True
        if any(d in mdl for d in deny):
            return False
        if not mdl:
            return False
        core = mdl.split("/")[-1]
        # "v" 单独一个字母太容易误伤（deepseek-v4 里就有 v），所以只认这些片段
        hints = ("vl", "vision", "omni", "gpt-4o", "gemini", "claude", "minicpm-v",
                 "glm-4v", "glm-5v", "internvl", "llava", "pixtral", "-v-", "qwen2.5-vl")
        return any(h in core for h in hints)
    except Exception:
        return False


def _openai_tool_calls(msg: dict) -> list[dict]:
    """把 OpenAI 风格的 tool_calls 洗成统一的 {"name","args","id"}。

    arguments 有的是 JSON 字符串、有的网关直接给对象、还有给 "null" 的。
    一律洗成 dict：宁可给空参数让上层报「缺参数」，也不要抛异常把整轮吞掉。
    """
    out: list[dict] = []
    for tc in (msg.get("tool_calls") or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        raw = fn.get("arguments")
        if isinstance(raw, dict):
            args = raw
        elif isinstance(raw, str):
            try:
                args = json.loads(raw or "{}")
            except Exception:
                args = {}
        else:
            args = {}
        if not isinstance(args, dict):
            args = {}
        out.append({"name": name, "args": args, "id": str(tc.get("id") or "")})
    return out


def _ollama_tool_calls(msg: dict) -> list[dict]:
    """ollama 的 tool_calls 结构差不多，但 arguments 常常直接是对象。"""
    return _openai_tool_calls({"tool_calls": msg.get("tool_calls") or []})


def _complete_once(messages: list[dict], settings: dict,
                   provider_id: str, model: str,
                   temperature: float | None, max_tokens: int | None,
                   images: list[dict] | None, key_index: int = 0,
                   retries: int = 3,
                   tools: list[dict] | None = None,
                   tool_choice: str | None = None) -> dict:
    if temperature is None:
        temperature = settings.get("temperature", 0.7)
    model = model or settings["active_model"]
    max_tokens = settings.get("max_tokens", 2048) if max_tokens is None else max_tokens
    p = resolve(provider_id, model, settings, key_index)
    messages = with_images(messages, images, p["adapter"])
    tmo = _req_timeout(settings, provider_id)

    if p["adapter"] == "localtrain":
        text = _local_generate(messages, p, temperature, max_tokens)
        return {"text": text, "usage": {}, "provider": p["name"], "model": p["model"]}

    if p["adapter"] == "openai":
        headers = {"Content-Type": "application/json"}
        # 本地 / 内网服务通常不验 key，别硬塞一个空的 Bearer 头 —— 有些实现会因此 401
        if p["api_key"]:
            headers["Authorization"] = f"Bearer {p['api_key']}"
        payload = {"model": p["model"], "messages": messages,
                   "temperature": temperature, "max_tokens": max_tokens}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        with _post(p["base_url"] + "/chat/completions", headers, payload,
                   timeout=tmo, retries=retries) as r:
            data = json.loads(r.read().decode("utf-8"))
        # 有的网关会用 200 回一个 error body，或者给一个空的 choices 数组。
        # 直接 data["choices"][0] 会炸成 KeyError，外层只看到「网络中断」，
        # 真正的原因（限流 / 余额 / 内容审核）全丢了，排查时等于瞎猜。
        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            if isinstance(err, dict):
                detail = err.get("message") or json.dumps(err, ensure_ascii=False)[:300]
                code = err.get("code") or err.get("type") or ""
            else:
                detail, code = str(err)[:300], ""
            raise ProviderError(
                f"{p['name']} 返回了错误{'（' + str(code) + '）' if code else ''}：{detail}")
        choices = data.get("choices") if isinstance(data, dict) else None
        if not choices:
            raise ProviderError(
                f"{p['name']} 的响应里没有 choices，原始内容："
                f"{json.dumps(data, ensure_ascii=False)[:300]}")
        msg = (choices[0] or {}).get("message") or {}
        # 推理型模型（如 agnes-2.5-flash）正文可能为空、先写 reasoning_content
        text = msg.get("content") or msg.get("reasoning_content") or ""
        return {"text": text, "usage": data.get("usage", {}), "provider": p["name"],
                "model": p["model"], "tool_calls": _openai_tool_calls(msg)}

    if p["adapter"] == "anthropic":
        system, rest = _split_system(messages)
        headers = {"Content-Type": "application/json", "x-api-key": p["api_key"],
                   "anthropic-version": "2023-06-01"}
        payload = {"model": p["model"], "max_tokens": max_tokens,
                   "temperature": temperature, "messages": rest}
        if system:
            payload["system"] = system
        with _post(p["base_url"] + "/v1/messages", headers, payload, timeout=tmo,
                   retries=retries) as r:
            data = json.loads(r.read().decode("utf-8"))
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        return {"text": text, "usage": data.get("usage", {}), "provider": p["name"], "model": p["model"]}

    if p["adapter"] == "google":
        system, rest = _split_system(messages)
        contents = _google_contents(rest)
        payload = {"contents": contents,
                   "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        url = f"{p['base_url']}/v1beta/models/{p['model']}:generateContent?key={p['api_key']}"
        with _post(url, {"Content-Type": "application/json"}, payload,
                   timeout=tmo, retries=retries) as r:
            data = json.loads(r.read().decode("utf-8"))
        cands = data.get("candidates") or []
        text = ""
        if cands:
            text = "".join(part.get("text", "") for part in cands[0]["content"].get("parts", []))
        return {"text": text, "usage": data.get("usageMetadata", {}), "provider": p["name"], "model": p["model"]}

    if p["adapter"] == "ollama":
        payload = {"model": p["model"], "messages": messages, "stream": False,
                   **_ollama_extra(p["model"], temperature)}
        if tools:
            payload["tools"] = tools
        with _post(p["base_url"] + "/api/chat", {"Content-Type": "application/json"},
                   payload, timeout=tmo, retries=retries) as r:
            data = json.loads(r.read().decode("utf-8"))
        om = data.get("message", {}) or {}
        # 有些模型（qwen3 等）会把思考过程混进正文，工具解析会被带偏
        return {"text": _THINK_RE.sub("", om.get("content", "") or ""), "usage": {},
                "provider": p["name"], "model": p["model"],
                "tool_calls": _ollama_tool_calls(om)}

    raise ProviderError(f"不支持的适配器: {p['adapter']}")


# ---------------------------------------------------------------------------
# Streaming completion — yields text deltas
# ---------------------------------------------------------------------------
def stream(messages: list[dict], settings: dict | None = None,
           provider_id: str | None = None, model: str | None = None,
           temperature: float | None = None, max_tokens: int | None = None,
           images: list[dict] | None = None) -> Iterator[str]:
    settings = settings or config.load_settings()
    base_pid = provider_id or settings["active_provider"]
    base_model = model or settings["active_model"]
    temperature = settings.get("temperature", 0.7) if temperature is None else temperature
    max_tokens = settings.get("max_tokens", 2048) if max_tokens is None else max_tokens

    hybrid = provider_id is None and hybrid_on(settings)
    order = _failover_order(settings, base_pid, base_model, images, hybrid=hybrid)
    last: Exception | None = None
    first: Exception | None = None
    dead_keys: set[tuple[str, int]] = set()
    dead_pids: set[str] = set()
    tried_for_key: dict[tuple[str, int], set[str]] = {}
    tried: list[str] = []
    budget = _try_budget(settings, hybrid)
    t_start = time.time()
    deadline = _time_budget(settings, hybrid)
    for i, (pid, mdl, ki) in enumerate(order):
        if pid in dead_pids or (pid, ki) in dead_keys:
            continue
        if len(tried) >= budget or time.time() - t_start > deadline:
            break
        p = resolve(pid, mdl, settings, ki)
        msgs = with_images(messages, images, p["adapter"])
        t0 = time.time()
        emitted = 0
        try:
            if p["adapter"] == "localtrain":
                text = _local_generate(msgs, p, temperature, max_tokens)
                # 本地推理是整段出来的，切成小片喂给前端，打字机效果跟云端一致
                for k in range(0, len(text), 12):
                    yield text[k:k + 12]
                note_success(pid)
                return

            gen = None
            tmo = _req_timeout(settings, pid)
            rt = 1 if hybrid else 3
            if p["adapter"] == "openai":
                gen = _stream_openai(p, msgs, temperature, max_tokens, timeout=tmo, retries=rt)
            elif p["adapter"] == "ollama":
                gen = _stream_ollama(p, msgs, temperature, timeout=tmo, retries=rt)
            elif p["adapter"] == "anthropic":
                gen = _stream_anthropic(p, msgs, temperature, max_tokens, timeout=tmo, retries=rt)
            elif p["adapter"] == "google":
                gen = _stream_google(p, msgs, temperature, max_tokens, timeout=tmo, retries=rt)

            if gen is not None:
                for piece in gen:
                    emitted += 1
                    yield piece
                note_speed(pid, max(0.05, time.time() - t0))
                # 流式这条路上原来没有 note_success，后果是：主 Key 欠费挂了
                # 一次 → 整家进 15 分钟冷却 → 后面每一轮都把它排到最后，
                # 哪怕第二把 Key 明明好好地出了字。成功一次就该把冷却清掉。
                note_success(pid)
                if hybrid:
                    _note_good(pid, mdl)
                return
        except ProviderError as e:
            last = e
            if first is None:
                first = e
            note_failure(pid, e)
            _mark_key_fail(pid, ki, mdl, e, dead_keys, dead_pids,
                           tried_for_key, settings)
            tried.append(f"{pid}/{mdl}{('#' + str(ki + 1)) if ki else ''}")
            # 已经吐出字了就不能悄悄换人（会接出半截话）；没吐过才允许换一家重来
            if emitted or _hopeless(e) or (not _retriable(e) and not hybrid):
                raise
            continue
        except Exception as e:
            conv = _net_error(e, settings, pid)
            if first is None:
                first = conv
            note_failure(pid, conv)
            _mark_key_fail(pid, ki, mdl, conv, dead_keys, dead_pids,
                           tried_for_key, settings)
            tried.append(f"{pid}/{mdl}")
            if emitted or _hopeless(conv) or (not _retriable(conv) and not hybrid):
                raise conv from None
            last = conv
            continue

        # 适配器不支持流式：退回非流式，再切片
        result = complete(msgs, settings, pid, mdl, temperature, max_tokens,
                          allow_failover=False)
        text = result.get("text", "")
        for k in range(0, len(text), 24):
            yield text[k:k + 24]
        return

    if last is None:
        raise ProviderError("所有模型提供商都不可用")
    if first is not None and str(first) != str(last):
        _n = _all(settings).get(base_pid, {}).get("name") or base_pid
        raise ProviderError(
            f"主力 {_n} 失败：{first}\n"
            f"自动接力又试了 {max(0, len(tried) - 1)} 家，最后一站也失败：{last}")
    raise last


def _iter_lines(resp) -> Iterable[str]:
    for raw in resp:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line:
            yield line


def _stream_openai(p, messages, temperature, max_tokens,
                   timeout: int = 180, retries: int = 3) -> Iterator[str]:
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {p['api_key']}"}
    payload = {"model": p["model"], "messages": messages, "temperature": temperature,
               "max_tokens": max_tokens, "stream": True}
    think: list[str] = []       # reasoning_content 先攒着
    answered = False
    finish = ""
    with _post(p["base_url"] + "/chat/completions", headers, payload,
               timeout=timeout, retries=retries) as r:
        for line in _iter_lines(r):
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                obj = json.loads(chunk)
                choice = obj["choices"][0]
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]
                delta = choice.get("delta", {})
                piece = delta.get("content")
                if piece:
                    answered = True
                    yield piece
                elif delta.get("reasoning_content"):
                    think.append(delta["reasoning_content"])
            except Exception:
                continue
    # 推理把 token 吃光了、正文一个字都没出：至少把思考内容交出去，别给用户一个空壳
    if not answered and think:
        if finish == "length":
            yield ("（这一轮 max_tokens 被思考内容吃完了，正文还没开始就被截断，"
                   "所以没能调用工具。把设置里的「最大输出」调大一点，"
                   "或者把这个任务拆成小题再发。）\n\n它想到的地方：\n"
                   + "".join(think)[:1200])
        else:
            yield "".join(think)


def _ollama_extra(model: str, temperature: float) -> dict:
    """ollama 请求的补充参数。

    关键是 num_ctx：不设的话 ollama 只给几千 token 的上下文，超出部分会被**静默截掉**，
    小模型看到的是半截提示词。其余：keep_alive 让模型常驻内存（免得每次重新加载），
    num_predict 防止小模型一直说下去，think=false 关掉 Qwen3 的思考（家用电脑上太慢）。
    settings: ollama_num_ctx(默认 8192) / ollama_num_predict(2048) / ollama_keep_alive("30m")
              / ollama_think(不填=只对 qwen3 自动关闭；true/false 强制)
    """
    try:
        s = config.load_settings()
    except Exception:
        s = {}
    try:
        ctx = max(2048, int(s.get("ollama_num_ctx") or 8192))
    except Exception:
        ctx = 8192
    try:
        pred = max(256, int(s.get("ollama_num_predict") or 2048))
    except Exception:
        pred = 2048
    extra = {"options": {"temperature": temperature, "num_ctx": ctx, "num_predict": pred},
             "keep_alive": s.get("ollama_keep_alive") or "30m"}
    think = s.get("ollama_think")
    if think is None:
        if "qwen3" in str(model).lower():
            extra["think"] = False
    else:
        extra["think"] = bool(think)
    return extra


def _strip_think(pieces: Iterable[str]) -> Iterator[str]:
    """流式去掉 <think>…</think>（部分模型会把思考过程混进正文，工具解析会被带偏）。"""
    buf, in_think = "", False
    for piece in pieces:
        buf += piece
        out = []
        while buf:
            if in_think:
                j = buf.find("</think>")
                if j < 0:
                    buf = buf[-8:]
                    break
                buf = buf[j + 8:]
                in_think = False
                continue
            i = buf.find("<think>")
            if i >= 0:
                if i:
                    out.append(buf[:i])
                buf = buf[i + 7:]
                in_think = True
                continue
            keep = 0
            for k in range(min(6, len(buf)), 0, -1):
                if "<think>".startswith(buf[-k:]):
                    keep = k
                    break
            if keep:
                out.append(buf[:-keep])
                buf = buf[-keep:]
            else:
                out.append(buf)
                buf = ""
            break
        if out:
            yield "".join(out)
    if buf and not in_think:
        yield buf


_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)


def _stream_ollama(p, messages, temperature,
                   timeout: int = 180, retries: int = 3) -> Iterator[str]:
    yield from _strip_think(_stream_ollama_raw(p, messages, temperature, timeout, retries))


def _stream_ollama_raw(p, messages, temperature,
                       timeout: int = 180, retries: int = 3) -> Iterator[str]:
    payload = {"model": p["model"], "messages": messages, "stream": True,
               **_ollama_extra(p["model"], temperature)}
    with _post(p["base_url"] + "/api/chat", {"Content-Type": "application/json"}, payload,
               timeout=timeout, retries=retries) as r:
        for line in _iter_lines(r):
            try:
                obj = json.loads(line)
                piece = obj.get("message", {}).get("content")
                if piece:
                    yield piece
                if obj.get("done"):
                    break
            except Exception:
                continue


def _stream_anthropic(p, messages, temperature, max_tokens,
                      timeout: int = 180, retries: int = 3) -> Iterator[str]:
    system, rest = _split_system(messages)
    headers = {"Content-Type": "application/json", "x-api-key": p["api_key"],
               "anthropic-version": "2023-06-01"}
    payload = {"model": p["model"], "max_tokens": max_tokens, "temperature": temperature,
               "messages": rest, "stream": True}
    if system:
        payload["system"] = system
    with _post(p["base_url"] + "/v1/messages", headers, payload,
               timeout=timeout, retries=retries) as r:
        for line in _iter_lines(r):
            if not line.startswith("data:"):
                continue
            try:
                obj = json.loads(line[5:].strip())
                if obj.get("type") == "content_block_delta":
                    piece = obj.get("delta", {}).get("text")
                    if piece:
                        yield piece
                elif obj.get("type") == "message_stop":
                    break
            except Exception:
                continue


def _stream_google(p, messages, temperature, max_tokens,
                   timeout: int = 180, retries: int = 3) -> Iterator[str]:
    system, rest = _split_system(messages)
    contents = _google_contents(rest)
    payload = {"contents": contents,
               "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    url = (f"{p['base_url']}/v1beta/models/{p['model']}:streamGenerateContent"
           f"?alt=sse&key={p['api_key']}")
    with _post(url, {"Content-Type": "application/json"}, payload,
               timeout=timeout, retries=retries) as r:
        for line in _iter_lines(r):
            if not line.startswith("data:"):
                continue
            try:
                obj = json.loads(line[5:].strip())
                for cand in obj.get("candidates", []):
                    for part in cand.get("content", {}).get("parts", []):
                        if part.get("text"):
                            yield part["text"]
            except Exception:
                continue
