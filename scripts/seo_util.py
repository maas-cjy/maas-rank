# -*- coding: utf-8 -*-
"""SEO 标题/描述长度工具：按显示宽度控制，避免在搜索结果中被截断。

宽度口径：中文等全角字符记 2，英文/数字/标点记 1（近似半角单位）。
- 标题建议 <= 78（约 39 个汉字，桌面 SERP 一般 ~580px）
- 描述建议 <= 160（约 80 个汉字）
所有生成脚本共用，保证重新生成后仍然生效。
"""
import re

TITLE_MAX = 78
DESC_MAX = 160
BRAND_SUFFIXES = (" | MaaS Rank 大模型排行榜", " | MaaS Rank")


def disp_width(s):
    return sum(2 if ord(c) > 0x2E80 else 1 for c in (s or ""))


def _cut_width(s, budget):
    out, w = [], 0
    for ch in s:
        cw = 2 if ord(ch) > 0x2E80 else 1
        if w + cw > budget:
            break
        out.append(ch)
        w += cw
    return "".join(out)


def fit_title(title, max_w=TITLE_MAX):
    t = " ".join((title or "").split())
    if disp_width(t) <= max_w:
        return t
    # 1) 先尝试去掉品牌后缀（Google 本身会展示站点名，不必重复占标题长度）
    for suf in BRAND_SUFFIXES:
        if t.endswith(suf):
            t = t[: -len(suf)].rstrip(" ·|-")
            if disp_width(t) <= max_w:
                return t
            break
    # 2) 去掉末尾的时间限定（如「（2026年12月）」「（2026年12月更新）」）
    t2 = re.sub(r"[（(]\d{4}年\d{1,2}月(?:更新)?[）)]$", "", t).rstrip(" ·|-")
    if t2 and disp_width(t2) <= max_w:
        return t2
    t = t2 or t
    # 3) 兜底：按宽度截断，优先在分隔符处断句
    cut = _cut_width(t, max_w - 1)
    idx = max(cut.rfind(sep) for sep in ("：", "，", "；", " ", "·", "与"))
    if idx >= len(cut) * 0.6:
        cut = cut[:idx]
    return cut.rstrip(" ：，；·|-") + "…"


def _close_unbalanced(s):
    """截断后若留下未闭合的括号，回退到该括号前的分隔处，避免半截括注。"""
    for op, cl in (("（", "）"), ("(", ")")):
        while s.count(op) > s.count(cl):
            i = s.rfind(op)
            j = max(s.rfind("，", 0, i), s.rfind("；", 0, i), s.rfind(",", 0, i))
            s = s[:j] if j >= 0 else s[:i]
    return s


def fit_desc(desc, max_w=DESC_MAX):
    d = " ".join((desc or "").split())
    if disp_width(d) <= max_w:
        return d
    s = _cut_width(d, max_w - 1)
    # 优先在句末/分号/逗号处收尾，保留完整语义
    hit = False
    for sep in ("。", "；", "，"):
        i = s.rfind(sep)
        if i >= len(s) * 0.45:
            s = s[:i]
            hit = True
            break
    s = _close_unbalanced(s).rstrip("，；：、 ")
    if not hit:
        # 没有可用分隔符时去掉悬空的连接词，避免出现「…价格与。」这种半句
        s = re.sub(r"(?:[与和及或的对在为把被将向从于]|、)+$", "", s)
        return s + "…"
    return s + "。"
