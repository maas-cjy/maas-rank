#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1 页面矩阵的共享定义。

gen_static.py（模型页里的厂商/对比内链）与 gen_matrix.py（页面生成）都从这里取：
- 厂商名归一（数据里存在「智谱 / 智谱AI」「阿里云 / 阿里巴巴」等写法）
- 厂商专题页清单（收录 >= 4 款模型的厂商，排序固定）
- 「A vs B」两两对比页清单（各厂商旗舰模型，两两组合）

所有规则都是确定性的：只要数据不变，生成的 URL 与上次完全一致。
"""
from collections import defaultdict
from itertools import combinations

SITE = "https://maasrank.com"

# 厂商名归一：原始写法 -> 规范名（规范名即页面展示名）
PROVIDER_ALIAS = {
    "智谱AI": "智谱",
    "阿里巴巴": "阿里云",
    "Bytedance": "字节跳动",
    "深度求索": "DeepSeek",
    "稀宇科技": "MiniMax",
    "Microsoft-Ai": "Microsoft",
    "Ibm": "IBM",
    "Ant-Group": "蚂蚁集团",
    "Inception-Ai": "Inception AI",
}

# 规范厂商名 -> URL slug（中文厂商用拼音/英文常用名）
PROVIDER_SLUGS = {
    "Google": "google",
    "OpenAI": "openai",
    "阿里云": "aliyun",
    "Anthropic": "anthropic",
    "Meta": "meta",
    "Mistral AI": "mistral",
    "xAI": "xai",
    "NVIDIA": "nvidia",
    "智谱": "zhipu",
    "DeepSeek": "deepseek",
    "腾讯": "tencent",
    "Microsoft": "microsoft",
    "Cohere": "cohere",
    "IBM": "ibm",
    "月之暗面": "moonshot",
    "Amazon": "amazon",
    "MiniMax": "minimax",
    "Allenai": "allenai",
    "小米": "xiaomi",
    "阶跃星辰": "stepfun",
    "Thinky": "thinky",
    "字节跳动": "bytedance",
    "百度": "baidu",
    "美团": "meituan",
    "蚂蚁集团": "ant-group",
    "Upstage": "upstage",
    "Inception AI": "inception-ai",
    "Reflection": "reflection",
    "其他": "other",
}

MIN_PROVIDER_MODELS = 4  # 少于 4 款模型的厂商页内容太薄，不出独立页


def canon_provider(p):
    p = (p or "其他").strip()
    return PROVIDER_ALIAS.get(p, p)


def provider_slug(p):
    p = canon_provider(p)
    if p in PROVIDER_SLUGS:
        return PROVIDER_SLUGS[p]
    import re
    s = p.strip().lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9\-]+", "-", s)
    return re.sub(r"-+", "-", s).strip("-") or "provider"


def elo_of(m):
    return m.get("elo") if m.get("elo") is not None else -1


def provider_groups(models):
    """规范厂商名 -> 模型列表（按 Elo 降序）。只返回模型数 >= MIN_PROVIDER_MODELS 的厂商。"""
    groups = defaultdict(list)
    for m in models:
        p = canon_provider(m.get("provider"))
        if p == "其他":
            continue
        groups[p].append(m)
    out = {}
    for p, ms in groups.items():
        if len(ms) >= MIN_PROVIDER_MODELS:
            out[p] = sorted(ms, key=lambda m: (-elo_of(m), m.get("id", "")))
    return out


def provider_pages(models):
    """厂商专题页清单，按模型数降序、同数按名称排序。"""
    groups = provider_groups(models)
    items = [{"name": p, "slug": provider_slug(p), "models": ms} for p, ms in groups.items()]
    items.sort(key=lambda d: (-len(d["models"]), d["name"]))
    return items


def provider_page_map(models):
    return {d["name"]: d for d in provider_pages(models)}


def provider_of_model(models):
    """模型 id -> 所属厂商页 dict（没有厂商页则为 None）。"""
    g = provider_groups(models)
    out = {}
    for p, ms in g.items():
        for m in ms:
            out[m["id"]] = p
    return out


def flagship_pairs(models, pair_count_nodes=10):
    """热门对比清单：取各厂商 Elo 最高的旗舰，按 Elo 排序后两两组合。

    节点池 = Elo 前 7 的旗舰 + DeepSeek 旗舰 + 国产热门旗舰（月之暗面 Kimi、字节跳动 豆包）。
    10 个节点 → C(10,2)=45 组，URL 形如 compare/<slugA>-vs-<slugB>.html（Elo 高者在前）。
    """
    import re

    def model_slug(mid):
        s = str(mid).strip().lower().replace(" ", "-")
        s = re.sub(r"[^a-z0-9.\-]+", "-", s)
        return re.sub(r"-+", "-", s).strip("-") or "model"

    groups = provider_groups(models)
    flags = []
    for p, ms in groups.items():
        # 同分时优先有公开定价 / 有上下文数据的型号（如 Anthropic 两个 1511 分并列，取有定价的 Opus）
        top = max(ms, key=lambda m: (elo_of(m), m.get("priceOut") is not None,
                                      m.get("priceIn") is not None, m.get("context") is not None))
        flags.append((top, p))
    flags.sort(key=lambda t: (-elo_of(t[0]), t[0].get("id", "")))
    nodes = flags[:7]
    # 确保以下热门旗舰入选（搜索量高、国产阵营代表）：
    # DeepSeek（价格战代表）、Kimi K3（月之暗面）、Doubao Seed 2.1 Pro（豆包，用户常用中文名搜索）
    # 注意：从全量模型里取，不受厂商页「至少 4 款」的门槛限制（字节跳动仅 3 款模型）；
    # 字节跳动 Elo 最高的是 Dola Seed 2.0（海外名），这里按搜索热度固定选豆包中文品牌型号。
    if not any(x == "DeepSeek" for _, x in nodes):
        cand = sorted([m for m in models if canon_provider(m.get("provider")) == "DeepSeek"],
                      key=lambda m: (-elo_of(m), m.get("id", "")))
        if cand:
            nodes.append((cand[0], "DeepSeek"))
    for mid, p in (("kimi-k3", "月之暗面"), ("doubao-seed-2.1-pro", "字节跳动")):
        hit = next((m for m in models if m["id"] == mid), None)
        if hit and not any(x["id"] == mid for x, _ in nodes):
            nodes.append((hit, p))
    nodes = nodes[:pair_count_nodes]

    # slug 去重表（与 gen_static.gen 的规则保持一致：同名 basename 按 id 排序追加 -2）
    slug_map = {}
    by_base = defaultdict(list)
    for m in models:
        by_base[model_slug(m["id"])].append(m["id"])
    for b, ids in by_base.items():
        for i, mid in enumerate(sorted(ids)):
            slug_map[mid] = b if i == 0 else f"{b}-{i + 1}"

    pairs, seen = [], set()
    for (ma, pa), (mb, pb) in combinations(nodes, 2):
        sa, sb = slug_map[ma["id"]], slug_map[mb["id"]]
        key = tuple(sorted((sa, sb)))
        if key in seen:
            continue
        seen.add(key)
        pairs.append({
            "a": ma, "b": mb, "prov_a": pa, "prov_b": pb,
            "slug": f"{sa}-vs-{sb}",
            "url": f"{SITE}/compare/{sa}-vs-{sb}.html",
            "label": f"{ma['name']} vs {mb['name']}",
        })
    return pairs


def pairs_for_model(pairs, mid, limit=6):
    """与某个模型相关的对比页（含该模型的组合），去掉自身后按对方 Elo 降序。"""
    out = [p for p in pairs if p["a"]["id"] == mid or p["b"]["id"] == mid]
    return out[:limit]


# 场景榜单（best/）：slug -> 元信息；具体筛选排序在 gen_matrix.py 里实现
SCENES = [
    {"slug": "cheapest", "short": "最便宜 API", "name": "最便宜的大模型 API 排行"},
    {"slug": "chinese", "short": "中文能力榜", "name": "中文能力最强的大模型排行"},
    {"slug": "coding", "short": "编程能力榜", "name": "编程能力最强的大模型排行"},
    {"slug": "long-context", "short": "长上下文榜", "name": "长上下文大模型排行"},
    {"slug": "open-source", "short": "开源模型榜", "name": "开源大模型排行榜"},
    {"slug": "domestic", "short": "国产模型榜", "name": "国产大模型排行榜"},
    # 以下为按「计费方式 / 能力细分 / 输出速度」补充的细分榜，覆盖更具体的长尾搜索需求
    {"slug": "value", "short": "性价比榜", "name": "大模型性价比排行榜"},
    {"slug": "cache-price", "short": "缓存命中价", "name": "大模型缓存命中价格对比"},
    {"slug": "dimensions", "short": "细分能力榜", "name": "大模型细分能力排行榜"},
    {"slug": "fastest", "short": "输出速度榜", "name": "大模型输出速度排行榜"},
]
