#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SEO 静态化生成器：核心页预渲染 + 全量模型静态详情页。

为什么要做：
  1. 首页 / 排行榜 / 价格表 / 文章中心原先的正文完全由 JS 读取 JSON 后渲染，
     爬虫（尤其百度）拿到的是空表格。本脚本在构建期把数据直接写进 HTML，
     JS 加载后仍会重绘交互视图，人机两头都不误。
  2. 454 个模型此前共用 model.html?id=xxx 一个模板页，canonical / title 全部相同，
     长尾词没有可收录的落地页。现在为每个模型生成独立的 /models/<slug>.html，
     带独立标题、描述、结构化数据、FAQ 与内链。

运行时机：数据抓取与文章生成之后、sitemap 生成之前。幂等，可反复执行。

    python scripts/gen_static.py
"""
import html as _html
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import matrix_defs as MX  # noqa: E402
from seo_util import fit_title, fit_desc, disp_width  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://maasrank.com"
USD_CNY = 7.2
MODELS_DIR = os.path.join(ROOT, "models")

# ----------------------------------------------------------------------------
# 数据加载
# ----------------------------------------------------------------------------

def load_json(rel, default):
    p = os.path.join(ROOT, rel)
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


DATA = load_json("data/models.json", {})
META = DATA.get("meta", {})
MODELS = DATA.get("models", [])
PREV = load_json("data/prev.json", {})
ARTICLES = load_json("data/articles.json", [])
BY_ID = {m["id"]: m for m in MODELS}
# 同名模型（如 claude-opus-4-8 / claude-opus-4.8 两个榜单变体）标题需带 id 区分，避免重复 title
_NAME_COUNTS = {}
for _m in MODELS:
    _n = (_m.get("name") or "").strip().lower()
    _NAME_COUNTS[_n] = _NAME_COUNTS.get(_n, 0) + 1
USD_CNY = float(META.get("exchangeRate") or USD_CNY)


# ----------------------------------------------------------------------------
# 基础格式化（与 js/common.js 保持同一口径）
# ----------------------------------------------------------------------------

def esc(s):
    return _html.escape("" if s is None else str(s), quote=True)


def fmt_num(v):
    if v is None:
        return "—"
    try:
        n = float(v)
        if n.is_integer():
            return f"{int(n):,}"
        return f"{n:,.1f}"
    except Exception:
        return "—"


def fmt_usd(v):
    return "—" if v is None else f"${float(v):.2f}"


def fmt_cny(v):
    return "—" if v is None else f"¥{float(v) * USD_CNY:.2f}"


def price_to_cny(m, field):
    v = m.get(field)
    if v is None:
        return None
    return float(v) if m.get("priceCurrency") == "CNY" else float(v) * USD_CNY


def fmt_price(m, field):
    v = price_to_cny(m, field)
    return "—" if v is None else f"¥{v:.2f}"


def fmt_ctx(v):
    if v is None:
        return "—"
    if v >= 1000000:
        n = v / 1000000
        s = f"{int(n):,}" if n.is_integer() else f"{n:,.1f}"
        return s + "M"
    if v >= 1000:
        n = v / 1000
        s = f"{int(n):,}" if n.is_integer() else f"{n:,.1f}"
        return s + "K"
    return fmt_num(v)


def fmt_speed(v):
    return "—" if v is None else fmt_num(v) + " tok/s"


def fmt_bench(v):
    return "—" if v is None else f"{float(v):.1f}"


def est_mark(m, key=None):
    est = m.get("est")
    if not est:
        return ""
    if key and not est.get(key):
        return ""
    return '<span class="est-mark" title="估算值，以官方发布为准">*</span>'


def badge_open(m):
    if m.get("open"):
        return '<span class="badge open">开源</span>'
    return '<span class="badge closed">闭源</span>'


def badge_region(m):
    if m.get("region") == "china":
        return '<span class="badge cn">国内</span>'
    return '<span class="badge" style="color:#6a7180;border-color:#e0e3ea;background:#f8f9fb;">海外</span>'


def region_name(r):
    return "国内" if r == "china" else "海外"


def price_field_info():
    return (META.get("fieldInfo") or {}).get("price") or {}


def price_date_raw(m):
    return (m or {}).get("priceDate") or price_field_info().get("date") or ""


def price_date_iso(m):
    hit = re.search(r"(\d{4})\D+(\d{1,2})", price_date_raw(m))
    return f"{hit.group(1)}-{int(hit.group(2)):02d}" if hit else ""


def price_date_text(m=None):
    raw = price_date_raw(m)
    iso = price_date_iso(m)
    if raw and "年" in raw:
        return raw
    if iso:
        y, mo = iso.split("-")
        return f"{y}年{int(mo)}月"
    return raw or "未知"


def price_asof_short(m):
    iso = price_date_iso(m)
    return f"{iso[5:]}月" if iso else ""


def price_age_months(m=None):
    iso = price_date_iso(m)
    if not iso:
        return None
    y, mo = [int(x) for x in iso.split("-")]
    now = date.today()
    months = (now.year - y) * 12 + (now.month - mo)
    return max(months, 0)


def price_orig_html(m, field):
    """官方原币种括注（与 common.js priceOrigHtml 一致）：美元报价折合 ¥ 后括号保留原价。"""
    v = m.get(field)
    if v is None or v == 0 or m.get("priceCurrency") == "CNY":
        return ""
    return (f'<span class="price-orig" title="官方原币种报价（按 $1≈¥{USD_CNY:g} 折算为人民币展示）">'
            f' (${float(v):.2f})</span>')


def price_cell(m, field):
    """与 common.js priceCell 一致的表格价格单元格：折合 ¥ + 括号内官方原币种。"""
    if m.get(field) is None:
        return ('<span class="price-missing" title="未收录官方定价：可能未公开报价、需按量询价，或本期尚未核验；'
                '不代表免费">未收录</span>')
    short = price_asof_short(m)
    d = price_date_text(m)
    src_mark = ('<span class="src-official" title="价格直采自厂商官网（' + esc(d) + '核验）">官网</span>'
                if m.get("priceSource") == "官网" else "")
    if m.get(field) == 0:
        disp = '<span class="price-free" title="官方限时免费：恢复收费请以厂商官网现价为准">限时免费</span>'
    else:
        disp = fmt_price(m, field) + price_orig_html(m, field)
    return (disp
            + (f'<span class="price-asof" title="官方定价核验于 {esc(d)}">{esc(short)}</span>' if short else "")
            + src_mark)


def price_note():
    age = price_age_months()
    cov = price_coverage()
    return ("价格核验于 " + price_date_text()
            + (f"（约 {age} 个月前）" if age is not None else "")
            + f"，仅覆盖 {cov['priced']} / {cov['total']} 款模型；未收录不代表免费，调价请以厂商官网为准。")


def priced_models():
    return [m for m in MODELS if m.get("priceIn") is not None or m.get("priceOut") is not None]


def price_coverage():
    return {"priced": len(priced_models()), "total": len(MODELS)}


def dim_list(m):
    keys = [("math", "数理推理"), ("hallu", "幻觉控制"), ("science", "科学推理"),
            ("ifollow", "精确指令遵循"), ("coding", "智能体编程"), ("plan", "任务规划"),
            ("longctx", "超长上下文")]
    dims = m.get("dims") or {}
    return [{"label": label, "value": dims[k]} for k, label in keys if dims.get(k) is not None]


# ----------------------------------------------------------------------------
# URL / slug（与 js/common.js 的 slug 规则保持一致）
# ----------------------------------------------------------------------------

def base_slug(mid):
    s = str(mid).strip().lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9.\-]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s or "model"


SLUG_MAP = {}


def build_slug_map():
    groups = defaultdict(list)
    for m in MODELS:
        groups[base_slug(m["id"])].append(m["id"])
    for base, ids in groups.items():
        ids_sorted = sorted(ids)
        for i, mid in enumerate(ids_sorted):
            SLUG_MAP[mid] = base if i == 0 else f"{base}-{i + 1}"


def slug_of(mid):
    return SLUG_MAP.get(mid) or base_slug(mid)


def model_href(m, prefix=""):
    return f"{prefix}models/{slug_of(m['id'])}.html"


# 排名（与前端排序保持一致）
def rank_maps():
    elo_rank, cn_rank, out_price_rank = {}, {}, {}
    with_elo = sorted([m for m in MODELS if m.get("elo") is not None],
                      key=lambda m: (-m["elo"], m["id"]))
    for i, m in enumerate(with_elo):
        elo_rank[m["id"]] = i + 1
    with_cn = sorted([m for m in MODELS if m.get("superclue") is not None],
                     key=lambda m: (-m["superclue"], m["id"]))
    for i, m in enumerate(with_cn):
        cn_rank[m["id"]] = i + 1
    with_price = sorted(priced_models(),
                        key=lambda m: (price_to_cny(m, "priceOut") if m.get("priceOut") is not None else 1e18,
                                       price_to_cny(m, "priceIn") if m.get("priceIn") is not None else 1e18))
    for i, m in enumerate(with_price):
        out_price_rank[m["id"]] = i + 1
    return elo_rank, cn_rank, out_price_rank, len(with_elo), len(with_cn), len(with_price)


ELO_RANK, CN_RANK, OUT_PRICE_RANK, N_ELO, N_CN, N_PRICED_OUT = rank_maps()


# ----------------------------------------------------------------------------
# HTML 片段生成（复刻前端渲染结构，保证 JS 重绘前后样式一致）
# ----------------------------------------------------------------------------

def rank_row(m, idx):
    rank = idx + 1
    rcls = "r1" if rank == 1 else "r2" if rank == 2 else "r3" if rank == 3 else ""
    row_cls = ' class="row-top3"' if rank <= 3 else ""
    rank_html = f'<span class="rank {rcls}">{rank}</span>'

    def rank_price_cell(field):
        if m.get(field) is None:
            return ('<a class="price-missing" href="pricing.html" '
                    'title="本站未收录该模型定价：可能未公开报价或需按量询价，不代表免费；价格口径见价格表页">未收录</a>')
        return price_cell(m, field)

    return (f"<tr{row_cls}>"
            f"<td>{rank_html}</td>"
            f'<td><div class="mname"><a href="{model_href(m)}">{esc(m["name"])}</a></div>'
            f'<div class="mprov">{esc(m.get("provider", ""))} · {region_name(m.get("region"))}</div></td>'
            f'<td class="num">{fmt_num(m.get("elo"))}{est_mark(m, "elo")}</td>'
            f'<td class="num">{fmt_bench(m.get("bench"))}{est_mark(m, "bench")}</td>'
            f'<td class="num">{fmt_num(m.get("superclue"))}{est_mark(m, "superclue")}</td>'
            f'<td class="num">{rank_price_cell("priceIn")}{est_mark(m, "priceIn")}</td>'
            f'<td class="num">{rank_price_cell("priceOut")}{est_mark(m, "priceOut")}</td>'
            f'<td class="num">{fmt_ctx(m.get("context"))}</td>'
            f'<td class="num">{fmt_speed(m.get("speed"))}{est_mark(m, "speed")}</td>'
            f'<td>{badge_open(m)} {badge_region(m)}</td>'
            f"</tr>")


def pricing_row(m):
    note = (f'<div class="p-note" title="{esc(m.get("priceNote"))}">{esc(m.get("priceNote"))}</div>'
            if m.get("priceNote") else "")
    er = ELO_RANK.get(m["id"])
    elo_link = (f'<div class="p-note"><a href="rank.html?key=elo" title="竞技场 Elo 排名，见排行榜">'
                f'能力榜第 {er} 名 →</a></div>' if er else "")

    def cell_price(field):
        v = m.get(field)
        if v is None:
            return '<span class="price-missing" title="未收录官方定价：不代表免费">—</span>'
        return price_cell(m, field)

    cache = (price_cell(m, "priceCacheHit") if m.get("priceCacheHit") is not None
             else '<span class="price-missing" title="未收录缓存命中价：仅官网直采模型有该字段">—</span>')
    src = ('<span class="src-official" title="直采自厂商官方定价页">官网</span>'
           if m.get("priceSource") == "官网"
           else '<span class="src-sc" title="SuperCLUE 价格库">价格表</span>')
    return ("<tr>"
            f'<td><a href="{model_href(m)}">{esc(m["name"])}</a>'
            f'<div class="mprov">{esc(m.get("provider", ""))}</div>{note}{elo_link}</td>'
            f'<td class="num">{fmt_ctx(m.get("context"))}</td>'
            f'<td class="num">{cell_price("priceIn")}</td>'
            f'<td class="num">{cell_price("priceOut")}</td>'
            f'<td class="num">{cache}</td>'
            f'<td class="num">{esc(price_date_text(m))}</td>'
            f"<td>{src}</td>"
            "</tr>")


def sources_html():
    out = []
    for s in META.get("sources", []):
        link = (f' · <a href="{esc(s.get("url"))}" target="_blank" rel="noopener">访问官网</a>'
                if s.get("url") else "")
        out.append(f'<li><span class="src-name">{esc(s.get("name"))}</span>'
                   f'<span class="src-desc">{esc(s.get("desc"))}{link}</span></li>')
    return "".join(out)


def field_info_html():
    fi = META.get("fieldInfo") or {}
    order = ["elo", "superclue", "dims", "price", "context", "speed"]
    kind_label = {"实测": "kind-measured", "官方": "kind-official", "估算": "kind-est"}
    rows = []
    for k in order:
        f = fi.get(k)
        if not f:
            continue
        note = f'<span class="fi-note">{esc(f.get("note"))}</span>' if f.get("note") else ""
        rows.append(
            "<tr>"
            f'<th scope="row">{esc(f.get("label"))}</th>'
            f'<td>{esc(f.get("source"))}</td>'
            f'<td class="num">{esc(f.get("date") or "—")}</td>'
            f'<td><span class="fi-kind {kind_label.get(f.get("kind"), "")}">{esc(f.get("kind"))}</span>{note}</td>'
            "</tr>")
    if not rows:
        return ""
    return ('<h3>各字段数据日期与口径</h3>'
            '<div class="table-wrap"><table class="fi-table">'
            '<thead><tr><th scope="col">字段</th><th scope="col">来源</th><th scope="col">数据期</th><th scope="col">口径</th></tr></thead>'
            "<tbody>" + "".join(rows) + "</tbody></table></div>")


def freshness_html():
    """复刻 home.js / pricing.js 的数据时效条。"""
    fi = META.get("fieldInfo") or {}
    items = [{"label": "快照", "date": META.get("updated", "")}]

    def add(label, field):
        if not field or not field.get("date"):
            return
        stale = field.get("stale")
        if stale is None:
            note = field.get("note") or ""
            stale = ("沿用" in note and "官网直采" not in note)
        items.append({"label": label, "date": field["date"], "stale": bool(stale), "note": field.get("note")})

    add("Elo 数据期", fi.get("elo"))
    add("中文测评", fi.get("superclue"))
    add("价格数据截至", fi.get("price"))
    age = price_age_months()
    parts = []
    for it in items:
        extra = f'<span class="df-age">约 {age} 个月前</span>' if (it["label"] == "价格数据截至" and age is not None) else ""
        mark = '<span class="df-mark" aria-hidden="true">※</span>' if it.get("stale") else ""
        title = f' title="{esc(it["note"])}"' if it.get("note") else ""
        parts.append(f'<span class="df-item{" df-stale" if it.get("stale") else ""}"{title}>'
                     f'{esc(it["label"])} <b>{esc(it["date"])}</b>{extra}{mark}</span>')
    has_stale = any(it.get("stale") for it in items)
    out = ('<span class="df-label">数据时效</span>'
           + '<span class="df-sep" aria-hidden="true"> · </span>'.join(parts))
    if has_stale:
        out += '<span class="df-foot">注：带 ※ 的指标本期未更新，沿用最近一次可用数据</span>'
    return out


def disclaimer_dates_text():
    fi = META.get("fieldInfo") or {}
    elo = (fi.get("elo") or {}).get("date") or META.get("updated", "")
    sc = (fi.get("superclue") or {}).get("date")
    pr = (fi.get("price") or {}).get("date")
    basis = META.get("basisChange") if (META.get("basisChange") or {}).get("field") == "superclue" else None
    txt = f"Elo 来自 LMArena 公开快照（数据期 {elo}）"
    if sc:
        txt += f"，中文能力来自 SuperCLUE {sc}测评"
        if basis:
            txt += "（本期起为新评分口径，与此前数值不可比）"
    if pr:
        txt += f"，API 价格核验于 {pr}"
    txt += "，上下文窗口取自厂商公开资料，输出速度为公开评测汇总并标注为估算值。"
    return txt


# ----------------------------------------------------------------------------
# 按元素 id 替换 innerHTML（标准库 HTMLParser 记录偏移，支持嵌套）
# ----------------------------------------------------------------------------

VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
             "meta", "param", "source", "track", "wbr"}


class InnerHTMLInjector(HTMLParser):
    def __init__(self, targets):
        super().__init__(convert_charrefs=False)
        self.targets = set(targets)
        self.stack = []          # [(tag, is_target)]
        self.spans = {}          # id -> (start, end)

    def handle_starttag(self, tag, attrs):
        if tag in VOID_TAGS:
            return
        d = dict(attrs)
        tid = d.get("id")
        is_target = bool(tid in self.targets and not any(s[1] for s in self.stack))
        if is_target:
            self.spans[tid] = [self.getpos(), None]
        self.stack.append((tag, is_target, tid))

    def handle_startendtag(self, tag, attrs):
        return

    def handle_endtag(self, tag):
        if not self.stack:
            return
        # pop to matching tag (tolerant to malformed HTML)
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                _, is_target, tid = self.stack[i]
                if is_target and tid in self.spans:
                    self.spans[tid][1] = self.getpos()
                del self.stack[i:]
                break


def _line_col_to_offset(text, pos):
    line, col = pos
    lines = text.split("\n")
    return sum(len(l) + 1 for l in lines[: line - 1]) + col


def inject_ids(doc, mapping):
    """把 mapping 里 {id: inner_html} 写入 doc 对应元素内部。"""
    missing = [k for k in mapping if k not in doc]
    if missing:
        raise RuntimeError(f"inject: 文档中找不到 id {missing}")
    injector = InnerHTMLInjector(mapping.keys())
    injector.feed(doc)
    injector.close()
    replaced = set()
    result = doc
    # 从后往前替换，避免偏移失效
    spans = []
    for tid, (sp, ep) in injector.spans.items():
        if ep is None:
            continue
        start = _line_col_to_offset(doc, sp)
        # 跳过开始标签本身：找到 '>' 之后
        start = doc.find(">", start) + 1
        end = _line_col_to_offset(doc, ep)
        spans.append((start, end, tid))
    spans.sort(key=lambda x: x[0], reverse=True)
    for start, end, tid in spans:
        result = result[:start] + mapping[tid] + result[end:]
        replaced.add(tid)
    miss2 = set(mapping) - replaced
    if miss2:
        raise RuntimeError(f"inject: 未能定位元素 {sorted(miss2)}")
    return result



def inject_jsonld(doc, blocks):
    """把 JSON-LD 写入 </head> 前（用 LD 标记保证重复运行幂等）。"""
    doc = re.sub(r"\s*<!-- LD:START -->.*?<!-- LD:END -->", "", doc, flags=re.S)
    payload = "".join('<script type="application/ld+json">' + json.dumps(b, ensure_ascii=False)
                      + "</script>\n" for b in blocks)
    block = "<!-- LD:START -->\n" + payload + "<!-- LD:END -->\n"
    return doc.replace("</head>", block + "</head>", 1)

def set_head(doc, title=None, desc=None):
    """重写 title / description / og / twitter 标题描述。幂等。"""
    if title is not None:
        title = fit_title(title)
        t = esc(title)
        doc = re.sub(r"<title>.*?</title>", f"<title>{t}</title>", doc, count=1, flags=re.S)
        doc = re.sub(r'(<meta\s+property="og:title"\s+content=")[^"]*(")', lambda m: m.group(1) + t + m.group(2), doc, count=1)
        doc = re.sub(r'(<meta\s+name="twitter:title"\s+content=")[^"]*(")', lambda m: m.group(1) + t + m.group(2), doc, count=1)
    if desc is not None:
        d = esc(fit_desc(desc))
        doc = re.sub(r'(<meta\s+name="description"\s+content=")[^"]*(")', lambda m: m.group(1) + d + m.group(2), doc, count=1)
        doc = re.sub(r'(<meta\s+property="og:description"\s+content=")[^"]*(")', lambda m: m.group(1) + d + m.group(2), doc, count=1)
        doc = re.sub(r'(<meta\s+name="twitter:description"\s+content=")[^"]*(")', lambda m: m.group(1) + d + m.group(2), doc, count=1)
    return doc


def prev_index(prev_models):
    """上一期快照按当前 aliases 归一：旧 ID 映射到合并后的规范 ID，避免误判退出/新增。"""
    alias = {}
    for m in MODELS:
        for a in (m.get("aliases") or []):
            alias[a] = m["id"]
    out = {}
    for p in prev_models or []:
        cid = alias.get(p["id"], p["id"])
        old = out.get(cid)
        if old is None:
            out[cid] = p
        elif p["id"] == cid:
            out[cid] = p
        elif old.get("id") != cid and (p.get("elo") or 0) > (old.get("elo") or 0):
            out[cid] = p
    return out


def ym_text():
    upd = META.get("updated") or date.today().isoformat()
    hit = re.match(r"(\d{4})-(\d{2})", upd)
    return f"{hit.group(1)}年{int(hit.group(2))}月" if hit else upd


# ----------------------------------------------------------------------------
# 页面预渲染：首页 / 排行榜 / 价格表 / 文章中心
# ----------------------------------------------------------------------------

def prerender_index():
    path = os.path.join(ROOT, "index.html")
    with open(path, encoding="utf-8") as f:
        doc = f.read()
    models = MODELS
    total = len(models)
    doc = set_head(
        doc,
        title=f"大模型排行榜与 API 价格对比（{ym_text()}更新）：{total} 个模型能力排名 | MaaS Rank",
        desc=f"聚合 LMArena Elo 与 SuperCLUE 榜单，收录 {total} 个模型，对比 API 价格、上下文与速度；每周更新，覆盖 GPT、Claude、Gemini、DeepSeek、通义、Kimi 等主流模型。",
    )
    cov = price_coverage()
    updated = META.get("updated", "")
    ym = ym_text()

    title = f"大模型排行榜与 API 价格对比（{ym}更新）：{total} 个模型能力排名 | MaaS Rank"
    desc = (f"聚合 LMArena Elo 与 SuperCLUE 榜单，收录 {total} 个模型，"
            f"对比 API 价格、上下文与速度；每周更新，覆盖 GPT、Claude、Gemini、DeepSeek、通义、Kimi 等主流模型。")
    doc = set_head(doc, title, desc)

    # Top 3
    top3 = sorted(models, key=lambda m: (-(m.get("elo") or 0), m["id"]))[:3]
    top3_html = "".join(
        f'<a class="top3-item r{i + 1}" href="{model_href(m)}">'
        f'<div class="top3-medal">{i + 1}</div>'
        f'<div class="top3-info"><div class="top3-rank">NO.{i + 1}</div>'
        f'<div class="top3-name">{esc(m["name"])}</div>'
        f'<div class="top3-meta">{esc(m.get("provider", "–"))} · {region_name(m.get("region"))}</div></div>'
        f'<div class="top3-elo">{m.get("elo") or "–"}<small>Elo</small></div></a>'
        for i, m in enumerate(top3))

    # 最新变化（对比 prev.json 上一期快照）
    cur_map = {m["id"]: m for m in models}
    prev_models = (PREV or {}).get("models") or []
    prev_date = (PREV or {}).get("date") or ""
    up, down, new, out = [], [], [], []
    if prev_models and prev_date:
        prev_map = prev_index(prev_models)
        for m in models:
            pm = prev_map.get(m["id"])
            if not pm:
                new.append(m)
                continue
            d = (m.get("elo") or 0) - (pm.get("elo") or 0)
            if d >= 1:
                up.append((m, d))
            elif d <= -1:
                down.append((m, d))
        for pid, pm in prev_map.items():
            if pid not in cur_map:
                out.append(pm)
        up.sort(key=lambda x: -x[1])
        down.sort(key=lambda x: x[1])
        new.sort(key=lambda m: -(m.get("elo") or 0))
        out.sort(key=lambda m: -(m.get("elo") or 0))

    def wk_list(items, kind):
        if not items:
            return '<li class="weekly-empty" style="border:none;padding:8px 0">暂无</li>'
        lis = []
        for it in items[:5]:
            if kind in ("up", "down"):
                m, d = it
                delta = f"+{d}" if kind == "up" else f"{d}"
                jump = "†" if abs(d) >= 100 else ""
                d_str = f'<span class="wk-delta">{delta} Elo{jump}</span>'
            else:
                m = it
                label = "+新" if kind == "new" else ""
                d_str = f'<span class="wk-delta">{label}</span>' if label else ""
            lis.append(f'<li><span class="wk-name"><a href="{model_href(m)}">{esc(m["name"])}</a>'
                       f'<small>{esc(m.get("provider", ""))}</small></span>{d_str}</li>')
        if kind == "new" and len(items) < 5:
            lis.append(f'<li class="weekly-empty" style="border:none;padding:8px 0">本期仅 {len(items)} 款新进模型</li>')
        return "".join(lis)

    total_changes = len(up) + len(down) + len(new) + len(out)
    up_title, new_title, down_title = "涨幅 Top 5", "新进模型 Top 5", "跌幅 Top 5"
    if prev_models and prev_date:
        weekly_range = f"{prev_date} → {updated}"
        if total_changes == 0:
            weekly_sub = "与上期快照相比，本期榜单保持稳定"
            up_title, new_title, down_title = "竞技场 Top 5", "综合能力 Top 5", "低价 Top 5"
            # 稳定期用 Top 列表兜底（保持页面有内容、对爬虫也友好）
            top_elo = sorted(models, key=lambda m: -(m.get("elo") or 0))[:5]
            top_bench = sorted([m for m in models if m.get("bench") is not None], key=lambda m: -m["bench"])[:5]
            low_price = sorted([m for m in models if m.get("priceIn") is not None],
                               key=lambda m: (price_to_cny(m, "priceIn") or 0))[:5]
            weekly_up = wk_list(top_elo, "plain")
            weekly_new = wk_list(top_bench, "plain")
            weekly_down = wk_list(low_price, "plain")
        else:
            _parts = [f"{len(up)} 涨", f"{len(down)} 跌"]
            if new:
                _parts.append(f"{len(new)} 新进")
            if out:
                _parts.append(f"{len(out)} 退出")
            weekly_sub = f"对比 {prev_date} 快照：" + " / ".join(_parts) + "。"
            weekly_up = wk_list(up, "up")
            weekly_new = wk_list(new, "new")
            weekly_down = wk_list(down, "down") if down else wk_list(out, "out")
            down_title = "跌幅 Top 5" if down else ("退出模型 Top 5" if out else "跌幅 Top 5")
    else:
        weekly_range = "暂无对比数据"
        weekly_sub = "对比依赖上一期快照，本期暂无上期数据。"
        weekly_up = weekly_new = weekly_down = '<li class="weekly-empty">暂无</li>'

    # KPI 卡片
    def pick_by(key, direction, converted=False):
        cand = [m for m in models if m.get(key) is not None]
        if not cand:
            return None
        return sorted(cand, key=lambda m: ((price_to_cny(m, key) if converted else m[key])
                                           * (1 if direction > 0 else -1), -len(m)))[0]

    def kpi_val(m, field):
        if m.get(field) == 0:
            return "限时免费"
        return fmt_price(m, field)

    kpis = [
        ("竞技场 Elo 第一", pick_by("elo", -1), lambda m: m.get("elo"), "Elo", "elo", None),
        ("综合能力第一", pick_by("bench", -1), lambda m: fmt_bench(m.get("bench")), "分", "bench", None),
        ("中文能力第一", pick_by("superclue", -1), lambda m: m.get("superclue"), "分", "superclue", None),
        ("输入价最低", pick_by("priceIn", 1, True), lambda m: kpi_val(m, "priceIn"), "/ 百万输入 tok", "priceIn",
         lambda m: ("官方限时免费，恢复收费请以官网为准 · " if m.get("priceIn") == 0 else "输入价，不含输出与缓存 · ")
                   + f"该模型价格核验于 {price_date_text(m)} · 仅 {cov['priced']} 款有公开定价"),
        ("上下文最长", pick_by("context", -1), lambda m: fmt_ctx(m.get("context")), "tokens", "context", None),
    ]
    kpi_html = []
    for label, m, valf, unit, tab, foot in kpis:
        if not m:
            continue
        v = valf(m)
        foot_html = f'<div class="kpi-foot">{esc(foot(m))}</div>' if foot else ""
        kpi_html.append(
            f'<div class="card kpi-card kpi" data-tab="{tab}"><a href="{model_href(m)}">'
            f'<div class="kpi-label">{label}</div>'
            f'<div class="kpi-num">{esc(str(v))}<span class="kpi-unit"> {unit}</span></div>'
            f'<div class="kpi-name">{esc(m["name"])}</div>'
            f'<div class="kpi-sub">{esc(m.get("provider") or "–")} · {region_name(m.get("region"))}</div>'
            f'{foot_html}</a></div>')

    def n(key):
        return sum(1 for m in models if m.get(key) is not None)

    caveat = (f"各项「第一」仅在有对应数据的模型中比较：竞技场 Elo {n('elo')} 款、综合能力 {n('bench')} 款、"
              f"中文能力 {n('superclue')} 款、价格 {n('priceIn')} 款、上下文 {n('context')} 款。"
              f"收录模型共 {total} 款，未收录指标不代表该模型能力为零。")

    # 最新解读
    arts = [a for a in ARTICLES if not a.get("draft") and not a.get("noindex")][:3]
    art_html = ""
    for a in arts:
        tags = "".join(f'<span class="art-tag">{esc(t)}</span>' for t in a.get("tags", []))
        issue = f' · 第 {a["issue"]} 期' if a.get("issue") else ""
        art_html += (f'<a class="art-card" href="articles/{esc(a["file"])}">'
                     f'<div class="art-date">{esc(a.get("date"))}{issue}</div>'
                     f'<h2 class="art-title">{esc(a.get("title"))}</h2>'
                     f'<p class="art-summary">{esc(a.get("summary"))}</p>'
                     + (f'<div class="art-tags">{tags}</div>' if tags else "") + "</a>")

    mapping = {
        "dataDate": esc(updated),
        "modelCount": str(total),
        "priceCoverage": f"{cov['priced']} / {cov['total']} 款",
        "footDate": esc(updated),
        "dataFreshness": freshness_html(),
        "top3Meta": esc(f"快照 {updated}"),
        "top3Grid": top3_html,
        "weeklyRange": esc(weekly_range),
        "weeklySub": esc(weekly_sub),
        "weeklyUpTitle": esc(up_title),
        "weeklyNewTitle": esc(new_title),
        "weeklyDownTitle": esc(down_title),
        "weeklyUp": weekly_up,
        "weeklyNew": weekly_new,
        "weeklyDown": weekly_down,
        "latestDate": esc("最近更新 " + arts[0]["date"]) if arts else "暂无已发布内容",
        "latestGrid": art_html or '<p class="dim-note">解读文章尚未生成。</p>',
        "kpiSection": "".join(kpi_html),
        "kpiCaveat": esc(caveat),
        "sources": sources_html(),
        "disclaimerDates": esc(disclaimer_dates_text()),
    }
    doc = inject_ids(doc, mapping)
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"[ok] index.html 预渲染：Top3 / 最新变化 / KPI / 最新解读（{total} 个模型）")


def prerender_rank():
    path = os.path.join(ROOT, "rank.html")
    with open(path, encoding="utf-8") as f:
        doc = f.read()
    total = len(MODELS)
    cov = price_coverage()
    updated = META.get("updated", "")
    ym = ym_text()
    title = f"大模型排行榜 {ym}：{total} 个大模型能力、价格与上下文排名 | MaaS Rank"
    desc = (f"全量展示 {total} 个大模型 API 的竞技场 Elo、综合能力、中文能力、价格、上下文与输出速度排名，"
            f"支持搜索与厂商/产地/开源闭源多维筛选，每周自动更新。")
    doc = set_head(doc, title, desc)

    ordered = sorted(MODELS, key=lambda m: (-(m.get("elo") or -1), m["id"]))
    rows = "".join(rank_row(m, i) for i, m in enumerate(ordered))

    # 筛选 chip（与 rank.js 同顺序）
    provider_order = ["OpenAI", "Anthropic", "Google", "xAI", "DeepSeek", "阿里云", "字节跳动",
                      "月之暗面", "MiniMax", "智谱", "腾讯", "百度", "Meta", "Mistral AI", "NVIDIA",
                      "Amazon", "零一万物", "阶跃星辰", "小米", "美团"]
    counts = defaultdict(int)
    for m in MODELS:
        if m.get("provider"):
            counts[m["provider"]] += 1
    provs = [p for p, c in counts.items() if c >= 2]
    provs.sort(key=lambda p: (provider_order.index(p) if p in provider_order else 999, -len(p)))
    prov_html = "".join(
        f'<button class="filter-chip" data-type="provider" data-val="{esc(p)}">{esc(p)} '
        f'<small style="opacity:.6">{counts[p]}</small></button>' for p in provs)
    reg_html = ('<button class="filter-chip" data-type="region" data-val="china">国产</button>'
                '<button class="filter-chip" data-type="region" data-val="overseas">海外</button>')
    open_html = ('<button class="filter-chip" data-type="open" data-val="open">开源</button>'
                 '<button class="filter-chip" data-type="open" data-val="closed">闭源</button>')

    fi = (META.get("fieldInfo") or {}).get("price") or {}
    price_asof = "逐模型标注" if ("官网直采" in (fi.get("note") or "")) else "截至 " + price_date_text()
    doc = re.sub(r'(<span class="th-asof js-price-asof" data-field="priceIn">)[^<]*(</span>)',
                 lambda m: m.group(1) + price_asof + m.group(2), doc)
    doc = re.sub(r'(<span class="th-asof js-price-asof" data-field="priceOut">)[^<]*(</span>)',
                 lambda m: m.group(1) + price_asof + m.group(2), doc)
    # 正文里过期的「仅 35 款有公开报价」与旧模型数
    doc = re.sub(r"仅 \d+ 款有公开报价", f"仅 {cov['priced']} 款有公开报价", doc)

    mapping = {
        "dataDate": esc(updated),
        "modelCount": str(total),
        "priceDate": esc(price_date_text()),
        "priceCoverage": esc(f"{cov['priced']} / {cov['total']} 款"),
        "footDate": esc(updated),
        "filterProviders": prov_html,
        "filterRegions": reg_html,
        "filterOpens": open_html,
        "rankBody": rows,
        "priceNote": esc(price_note()),
        "sources": sources_html(),
        "fieldInfo": field_info_html(),
    }
    doc = inject_ids(doc, mapping)

    top20 = ordered[:20]
    ld_rank = [
        {"@context": "https://schema.org", "@type": "Dataset",
         "name": f"大模型能力与价格排行榜（{ym}）",
         "description": desc,
         "url": f"{SITE}/rank.html",
         "creator": {"@type": "Organization", "name": "MaaS Rank", "url": SITE},
         "dateModified": updated,
         "temporalCoverage": ym,
         "license": "https://creativecommons.org/licenses/by/4.0/",
         "variableMeasured": ["竞技场 Elo 得分", "SuperCLUE 智能指数", "输入价格（元/百万 tokens）",
                              "输出价格（元/百万 tokens）", "上下文窗口（tokens）", "输出速度（tokens/秒）"]},
        {"@context": "https://schema.org", "@type": "BreadcrumbList",
         "itemListElement": [
             {"@type": "ListItem", "position": 1, "name": "首页", "item": f"{SITE}/"},
             {"@type": "ListItem", "position": 2, "name": "大模型排行榜", "item": f"{SITE}/rank.html"}]},
        {"@context": "https://schema.org", "@type": "ItemList",
         "name": f"{ym} 大模型 Elo 排行榜 Top 20",
         "numberOfItems": len(top20),
         "itemListOrder": "https://schema.org/ItemListOrderDescending",
         "itemListElement": [
             {"@type": "ListItem", "position": i + 1, "name": x["name"],
              "url": f"{SITE}/models/{slug_of(x['id'])}.html"} for i, x in enumerate(top20)]},
    ]
    doc = inject_jsonld(doc, ld_rank)
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"[ok] rank.html 预渲染：{total} 行榜单 + 筛选 chip + 字段口径表")


def prerender_pricing():
    path = os.path.join(ROOT, "pricing.html")
    with open(path, encoding="utf-8") as f:
        doc = f.read()
    priced = priced_models()
    ym = ym_text()
    updated = META.get("updated", "")
    title = f"大模型 API 价格表（{ym}）：{len(priced)} 款模型输入/输出/缓存价格对比 | MaaS Rank"
    desc = (f"大模型 API 价格表：对比 {len(priced)} 款模型的输入、输出与缓存命中价，"
            f"统一折合人民币并保留官方原币种报价，标注核验日期与来源，{ym}更新。")
    doc = set_head(doc, title, desc)
    official = sum(1 for m in priced if m.get("priceSource") == "官网")
    rows = "".join(pricing_row(m) for m in sorted(
        priced, key=lambda m: (price_to_cny(m, "priceIn") if m.get("priceIn") is not None else 1e18,
                              price_to_cny(m, "priceOut") if m.get("priceOut") is not None else 1e18)))
    mapping = {
        "pricedCount": str(len(priced)),
        "officialCount": str(official),
        "matchHint": esc(f"{len(priced)} / {len(priced)} 款有定价模型"),
        "priceBody": rows,
        "dataFreshness": freshness_html(),
        "footDate": esc(updated),
    }
    doc = inject_ids(doc, mapping)

    ordered_priced = sorted(
        priced, key=lambda m: (price_to_cny(m, "priceIn") if m.get("priceIn") is not None else 1e18,
                               price_to_cny(m, "priceOut") if m.get("priceOut") is not None else 1e18))
    ld_pricing = [
        {"@context": "https://schema.org", "@type": "Dataset",
         "name": f"大模型 API 价格表（{ym}）",
         "description": desc,
         "url": f"{SITE}/pricing.html",
         "creator": {"@type": "Organization", "name": "MaaS Rank", "url": SITE},
         "dateModified": updated,
         "temporalCoverage": ym,
         "license": "https://creativecommons.org/licenses/by/4.0/",
         "variableMeasured": ["输入价格（折合人民币，元/百万 tokens）", "输出价格（折合人民币，元/百万 tokens）", "缓存命中价格（折合人民币，元/百万 tokens）"]},
        {"@context": "https://schema.org", "@type": "BreadcrumbList",
         "itemListElement": [
             {"@type": "ListItem", "position": 1, "name": "首页", "item": f"{SITE}/"},
             {"@type": "ListItem", "position": 2, "name": "大模型 API 价格表", "item": f"{SITE}/pricing.html"}]},
        {"@context": "https://schema.org", "@type": "ItemList",
         "name": f"{ym} 大模型 API 价格表（{len(priced)} 款）",
         "numberOfItems": len(ordered_priced),
         "itemListOrder": "https://schema.org/ItemListOrderAscending",
         "itemListElement": [
             {"@type": "ListItem", "position": i + 1, "name": x["name"],
              "url": f"{SITE}/models/{slug_of(x['id'])}.html"} for i, x in enumerate(ordered_priced)]},
    ]
    doc = inject_jsonld(doc, ld_pricing)
    # 价格表页此前漏挂统计脚本，顺手补上（analytics.js 内部即百度统计，不重复加载）
    if "js/analytics.js" not in doc:
        doc = doc.replace("</body>", '<script src="js/analytics.js"></script>\n</body>')
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"[ok] pricing.html 预渲染：{len(priced)} 行价格表（官网直采 {official} 款）")


def prerender_articles():
    path = os.path.join(ROOT, "articles.html")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        doc = f.read()
    arts = [a for a in ARTICLES if not a.get("draft") and not a.get("noindex")]
    cards = []
    for a in arts:
        tags = "".join(f'<span class="art-tag">{esc(t)}</span>' for t in a.get("tags", []))
        issue = f' · 第 {a["issue"]} 期' if a.get("issue") else ""
        cards.append(f'<a class="art-card" href="articles/{esc(a["file"])}">'
                     f'<div class="art-date">{esc(a.get("date"))}{issue}</div>'
                     f'<h2 class="art-title">{esc(a.get("title"))}</h2>'
                     f'<p class="art-summary">{esc(a.get("summary"))}</p>'
                     + (f'<div class="art-tags">{tags}</div>' if tags else "") + "</a>")
    mapping = {
        "artCount": esc(f"{len(arts)} 篇文章"),
        "artLatest": esc("最近更新 " + arts[0]["date"]) if arts else "暂无文章",
        "artList": "".join(cards),
        "footDate": esc(META.get("updated", "")),
    }
    doc = inject_ids(doc, mapping)
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"[ok] articles.html 预渲染：{len(arts)} 篇文章卡片")


# ----------------------------------------------------------------------------
# 模型详情静态页
# ----------------------------------------------------------------------------

NAV_TEMPLATE = """<header class="nav">
  <div class="nav-inner">
    <a class="brand" href="../"><svg class="brand-mark" viewBox="0 0 64 64" width="22" height="22" aria-hidden="true" focusable="false"><rect width="64" height="64" rx="16" fill="#1E1B4B"/><text x="19.5" y="44.5" font-size="34" fill="#FFFFFF" text-anchor="middle" font-family="-apple-system,BlinkMacSystemFont,'PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif">M</text><rect x="33" y="39" width="4.5" height="11.5" rx="2.2" fill="#8B5CF6"/><rect x="40" y="32" width="4.5" height="18.5" rx="2.2" fill="#8B5CF6"/><rect x="47" y="25" width="4.5" height="25" rx="2.2" fill="#8B5CF6"/></svg>MaaS Rank</a>
    <button class="nav-toggle" aria-label="打开导航" aria-expanded="false">☰</button>
    <nav>
      <a href="../">首页</a>
      <a href="../rank.html">排行榜</a>
      <a href="../pricing.html">价格表</a>
      <a href="../compare.html">模型对比</a>
      <a href="../cost.html">成本计算</a>
      <a href="../report.html">榜单周报</a>
      <a href="../articles.html">榜单解读</a>
      <a href="../about.html">数据说明</a>
    </nav>
    <div class="nav-extra">
      <a href="https://github.com/maas-cjy/maas-rank" target="_blank" rel="noopener">GitHub</a>
    </div>
  </div>
</header>"""


def param_price_text(m, field):
    if m.get(field) is None:
        return ('<span class="price-missing" title="未收录官方定价：可能未公开报价、需按量询价，或本期尚未核验；'
                '不代表免费">未收录官方定价</span>')
    asof = (f'<span class="price-asof" title="官方定价核验于 {esc(price_date_text(m))}">'
            f'{esc(price_asof_short(m))} 核验</span>') if price_asof_short(m) else ""
    v = m[field]
    if v == 0:
        return '<span class="price-free">限时免费</span>（官方标注限时免费，恢复收费请以官网现价为准）' + asof
    if m.get("priceCurrency") == "CNY":
        return f"¥{float(v):.2f}（官方人民币报价，约 {fmt_usd(float(v) / USD_CNY)}）{asof}"
    return f"{fmt_usd(v)}（约 {fmt_cny(v)}）{asof}"


def official_price_str(m, field):
    """按厂商官方币种展示单价：国产人民币原样，海外保留美元。"""
    v = m.get(field)
    if v is None:
        return "未收录"
    if v == 0:
        return "限时免费"
    if m.get("priceCurrency") == "CNY":
        return f"¥{float(v):.2f}"
    return f"${float(v):.2f}"


def model_price_summary(m):
    if m.get("priceIn") is None and m.get("priceOut") is None:
        return None
    parts = []
    note = ""
    if m.get("priceCurrency") != "CNY":
        note = "（官方美元报价，按 $1≈¥7.2 折算参考）"
    for label, field in (("输入", "priceIn"), ("输出", "priceOut")):
        v = m.get(field)
        if v is None:
            parts.append(f"{label}价未收录")
        elif v == 0:
            parts.append(f"{label}限时免费")
        else:
            parts.append(f"{label} {official_price_str(m, field)}/百万 tokens")
    return "，".join(parts) + note


def faq_price_text(m):
    """FAQ 用分项报价：美元原价 + 人民币参考折算 / 人民币官方报价，缓存命中价单列。"""
    is_cny = m.get("priceCurrency") == "CNY"
    bits = []
    for label, field in (("输入", "priceIn"), ("输出", "priceOut"), ("缓存命中", "priceCacheHit")):
        v = m.get(field)
        if v is None:
            continue
        if v == 0:
            bits.append(f"{label}限时免费")
        elif is_cny:
            bits.append(f"{label} ¥{float(v):.2f}")
        else:
            bits.append(f"{label} ${float(v):.2f}（≈¥{float(v) * USD_CNY:.2f}）")
    return "、".join(bits)


def build_model_page(m):
    mid = m["id"]
    slug = slug_of(mid)
    url = f"{SITE}/models/{slug}.html"
    name = m["name"]
    provider = MX.canon_provider(m.get("provider") or "未知厂商")
    prov_page = MX.provider_page_map(MODELS).get(provider)
    prov_url_rel = f"../providers/{prov_page['slug']}.html" if prov_page else None
    prov_param = (f'<a href="{prov_url_rel}">{esc(provider)}</a>' if prov_url_rel else esc(provider))
    updated = META.get("updated", "")
    ym = ym_text()
    p_in_short = None if m.get("priceIn") is None else official_price_str(m, "priceIn")
    p_out_short = None if m.get("priceOut") is None else official_price_str(m, "priceOut")

    # ---- 标题 / 描述 ----
    title_name = name if _NAME_COUNTS.get(name.strip().lower(), 1) == 1 else f"{name}（{mid}）"
    if p_in_short is not None or p_out_short is not None:
        title = (f"{title_name} API 价格（输入 {p_in_short or '未收录'} / 输出 {p_out_short or '未收录'}）"
                 f"与 Elo 排名 · {provider} | MaaS Rank")
        if disp_width(title) > 78:
            title = (f"{title_name} API 价格 {p_in_short or '未收录'}/{p_out_short or '未收录'}"
                     f" · {provider} | MaaS Rank")
    else:
        title = f"{title_name}（{provider}）Elo 排名、上下文与评测 · API 价格 | MaaS Rank"
        if disp_width(title) > 78:
            title = f"{title_name}（{provider}）Elo 排名与评测 | MaaS Rank"
    title = fit_title(title)

    # meta description：控制在约 160 半角单位内，优先保留 Elo、价格、上下文
    price_txt = model_price_summary(m)
    desc_bits = [f"{name}（{provider}）"]
    if m.get("elo") is not None:
        desc_bits.append(f"竞技场 Elo {fmt_num(m['elo'])}（全榜第 {ELO_RANK.get(mid, '—')}）")
    if m.get("superclue") is not None:
        desc_bits.append(f"SuperCLUE 中文能力 {fmt_num(m['superclue'])} 分")
    if m.get("priceIn") is not None or m.get("priceOut") is not None:
        pbits = []
        is_cny = m.get("priceCurrency") == "CNY"
        for lab, fld in (("输入", "priceIn"), ("输出", "priceOut")):
            v = m.get(fld)
            if v is None:
                pbits.append(f"{lab}价未收录")
            elif v == 0:
                pbits.append(f"{lab}限时免费")
            elif is_cny:
                pbits.append(f"{lab} ¥{float(v):.2f}")
            else:
                pbits.append(f"{lab} ¥{float(v) * USD_CNY:.2f}（${float(v):.2f}）")
        desc_bits.append("API 价格 " + "、".join(pbits) + " /百万 tokens")
    else:
        desc_bits.append("官方 API 价格暂未收录")
    if m.get("context") is not None:
        desc_bits.append(f"上下文窗口 {fmt_ctx(m['context'])}")
    if m.get("speed") is not None:
        desc_bits.append(f"输出速度 {m['speed']} tok/s")
    desc = "；".join(desc_bits) + "。"
    if m.get("priceIn") is None and m.get("priceOut") is None:
        desc += "查看 Elo 排名、上下文与同类模型对比。"
    elif disp_width(desc) < 120:
        desc += "价格每周核验，数据自动更新。"
    desc = fit_desc(desc)

    model_desc = (m.get("desc") or "").strip()
    if re.match(r"^来自.+的模型，竞技场 Elo", model_desc) or "数据每周自动更新" in model_desc:
        model_desc = ""
    # 页面上展示的简介：自动生成的模板句容易带旧分数，换成由结构化字段拼出的口径
    if not model_desc:
        visible_desc = (f"{name} 是 {provider} 的{'开源' if m.get('open') else '闭源'}大模型"
                        + (f"，竞技场 Elo {fmt_num(m['elo'])} 分（全榜第 {ELO_RANK.get(mid, '—')}）" if m.get("elo") is not None else "")
                        + (f"，SuperCLUE 智能指数 {fmt_num(m['superclue'])} 分" if m.get("superclue") is not None else "")
                        + (f"，{price_txt}" if price_txt else "")
                        + (f"，上下文窗口 {fmt_ctx(m['context'])} tokens" if m.get("context") is not None else "")
                        + "。")
    else:
        visible_desc = model_desc
    quant_m = re.search(r"(?i)\b(nvfp4|bf16|fp8|fp4|int4|int8|awq|gptq)\b", name)
    variant_note_html = ""
    if quant_m:
        tag = quant_m.group(1).upper()
        variant_note_html = (
            f'<p class="m-desc" id="mVariantNote">该条目为 {tag} 量化/精度部署版本：'
            "与同系列非量化版本分别收录，能力评测相同或相近，计费按该部署版本的官方刊例价。</p>"
        )

    # ---- KPI 卡片 ----
    kpis = []
    kpis.append(f'<div class="card kpi-card"><div class="kpi-label">竞技场 Elo</div>'
                f'<div class="kpi-num">{fmt_num(m.get("elo"))}<span class="kpi-unit"> 分</span></div>'
                f'<div class="kpi-sub">全榜第 {ELO_RANK.get(mid, "—")} 名 · 共 {len(MODELS)} 个</div>'
                + (f'<div class="kpi-extra"><span class="est-note"><span class="est-mark">*</span>估算值</span></div>'
                   if est_mark(m, "elo") else "") + "</div>")
    if m.get("superclue") is not None:
        kpis.append(f'<div class="card kpi-card"><div class="kpi-label">SuperCLUE 智能指数</div>'
                    f'<div class="kpi-num">{fmt_num(m["superclue"])}<span class="kpi-unit"> 分</span></div>'
                    f'<div class="kpi-sub">中文榜第 {CN_RANK.get(mid, "—")} 名 · 共 {N_CN} 个有效评分</div></div>')
    else:
        kpis.append('<div class="card kpi-card"><div class="kpi-label">SuperCLUE 智能指数</div>'
                    '<div class="kpi-num"><span class="kpi-missing">未收录</span></div>'
                    '<div class="kpi-sub">本期未参加中文测评，不参与该列排序</div>'
                    '<div class="kpi-extra">未收录不等于能力为零</div></div>')
    if m.get("priceIn") is None and m.get("priceOut") is None:
        kpis.append('<div class="card kpi-card"><div class="kpi-label">API 价格 · 每百万 tokens</div>'
                    '<div class="kpi-num"><span class="kpi-missing">未收录</span></div>'
                    '<div class="kpi-sub">未收录官方定价，不代表免费</div>'
                    '<div class="kpi-extra">可能未公开报价或需按量询价</div></div>')
    else:
        out_disp = "限时免费" if m.get("priceOut") == 0 else fmt_price(m, "priceOut")
        in_disp = "限时免费" if m.get("priceIn") == 0 else fmt_price(m, "priceIn")
        kpis.append(f'<div class="card kpi-card"><div class="kpi-label">API 价格 · 每百万 tokens</div>'
                    f'<div class="kpi-num">{out_disp}'
                    + ("" if m.get("priceOut") == 0 else '<span class="kpi-unit"> /M</span>') + '</div>'
                    f'<div class="kpi-sub">输出价第 {OUT_PRICE_RANK.get(mid, "—")} 低（{N_PRICED_OUT} 款有定价）· 输入 {in_disp}</div>'
                    f'<div class="kpi-extra">价格核验 {esc(price_date_text(m))}'
                    + (" · 官方限时免费，恢复收费请以官网现价为准" if m.get("priceIn") == 0 else " · 输入价不含输出与缓存")
                    + "</div></div>")
    kpis.append(f'<div class="card kpi-card"><div class="kpi-label">上下文窗口</div>'
                f'<div class="kpi-num">{fmt_ctx(m.get("context"))}<span class="kpi-unit"> tokens</span></div>'
                f'<div class="kpi-sub">输出速度 {fmt_speed(m.get("speed"))}</div></div>')
    kpi_html = "".join(kpis)

    # ---- 六维 ----
    dims = dim_list(m)
    if dims:
        dims_html = "".join(
            f'<div class="dim-row"><span class="dim-label">{esc(d["label"])}</span>'
            f'<div class="dim-track"><div class="dim-fill" style="width:{max(0, min(100, float(d["value"]))):.1f}%"></div></div>'
            f'<span class="dim-val">{float(d["value"]):.1f}</span></div>' for d in dims)
    else:
        basis = META.get("basisChange") or {}
        dims_html = ('<p class="dim-note">该模型暂无 SuperCLUE 六维评测数据（海外模型多为参考值）。'
                     + (f' 自 {esc(basis.get("period"))} 起采用新评分口径，未参加该期测评的模型暂无分数。'
                        if basis.get("field") == "superclue" else "") + "</p>")

    # ---- 参数表 ----
    if m.get("priceIn") is None and m.get("priceOut") is None:
        price_src = "未收录公开定价（可能未公开报价或需按量询价，不代表免费）"
    elif m.get("priceSource") == "官网":
        price_src = (f'<span class="src-official">官网直采</span> {esc(price_date_text(m))} 核验 · '
                     f'{esc(m.get("priceNote") or "高峰时段刊例价")}')
    else:
        price_src = f'SuperCLUE 价格库 {esc(price_date_text(m))}（官方人民币报价）'
    params = [
        ("模型 ID", f"<code>{esc(mid)}</code>"),
        ("厂商", prov_param),
        ("开源 / 闭源", badge_open(m)),
        ("属地", badge_region(m)),
        ("发布时间", esc(m.get("release") or "—")),
        ("竞技场 Elo", fmt_num(m.get("elo")) + est_mark(m, "elo")),
        ("SuperCLUE 智能指数", fmt_num(m.get("superclue")) + est_mark(m, "superclue")),
        ("综合能力分", fmt_bench(m.get("bench")) + est_mark(m, "bench")),
        ("输入价格", param_price_text(m, "priceIn") + est_mark(m, "priceIn")),
        ("输出价格", param_price_text(m, "priceOut") + est_mark(m, "priceOut")),
        ("缓存命中价格", param_price_text(m, "priceCacheHit") if m.get("priceCacheHit") is not None
         else '<span class="price-missing">未收录</span>'),
        ("价格来源", price_src),
        ("上下文窗口", fmt_ctx(m.get("context"))),
        ("输出速度", fmt_speed(m.get("speed")) + est_mark(m, "speed")),
    ]
    param_html = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in params)

    # ---- FAQ ----
    faq = []
    if price_txt:
        faq_price = faq_price_text(m)
        cur_note = ("均为人民币官方报价" if m.get("priceCurrency") == "CNY"
                    else "其中美元为官方原价，人民币按 $1≈¥7.2 折算参考")
        price_answer = (f"截至 {price_date_text(m)}，{name} 的官方 API 报价（每百万 tokens）为："
                        f"{faq_price}。{cur_note}。")
        if m.get("priceNote"):
            price_answer += f"价格来源：{m.get('priceNote')}。"
        price_answer += "具体价格以厂商官网现价为准。"
        faq.append((f"{name} 的 API 价格是多少？", price_answer))
    else:
        faq.append((f"{name} 的 API 价格是多少？",
                    f"本站目前未收录 {name} 的官方 API 定价，不代表免费——可能是厂商未公开报价、需要按量询价，或本期尚未完成核验。"
                    f"可前往 <a href=\"../pricing.html\">API 价格表</a> 查看已收录定价的 {price_coverage()['priced']} 款模型，或访问 {provider} 官网定价页确认。"))
    faq.append((f"{name} 的上下文窗口有多大？",
                (f"{name} 的最大上下文窗口为 {fmt_ctx(m['context'])} tokens。"
                 f"支持更长上下文意味着一次能处理的文档或对话历史越多，但实际成本会随输入 token 数线性上升。")
                if m.get("context") is not None else
                f"本站暂未收录 {name} 的上下文窗口数据，建议以 {provider} 官方文档为准。"))
    if m.get("elo") is not None:
        faq.append((f"{name} 在竞技场 Elo 排名第几？",
                    f"在 MaaS Rank 收录的 {len(MODELS)} 个模型中，{name} 的 LMArena 竞技场 Elo 为 {fmt_num(m['elo'])} 分，"
                    f"排在全榜第 {ELO_RANK.get(mid, '—')} 名（共 {N_ELO} 个有 Elo 评分的模型）。"
                    + (f"中文能力方面，SuperCLUE 智能指数为 {fmt_num(m['superclue'])} 分，中文榜第 {CN_RANK.get(mid, '—')} 名。"
                       if m.get("superclue") is not None else "")
                    + "Elo 来自 LMArena 人类盲测投票，分差 25 分以内通常属于噪声区间。"))
    faq.append((f"{name} 是开源模型还是闭源模型？",
                f"{name} 由 {provider} 提供，属于{'开源' if m.get('open') else '闭源'}模型，"
                f"{'国内' if m.get('region') == 'china' else '海外'}厂商。"
                f"如需与其他厂商同价位模型对比，可查看 <a href=\"../rank.html\">完整排行榜</a> 或使用 <a href=\"../compare.html?m={esc(mid)}\">模型对比工具</a>。"))
    faq_html = "".join(
        f'<details class="faq-item"' + (" open" if i == 0 else "") + f'><summary>{q}</summary><p>{a}</p></details>'
        for i, (q, a) in enumerate(faq))

    # ---- 同厂商 / 相关模型内链 ----
    same = sorted([x for x in MODELS if MX.canon_provider(x.get("provider")) == provider and x["id"] != mid],
                  key=lambda x: -(x.get("elo") or 0))[:12]
    if same:
        same_html = "".join(
            f'<a class="link-item" href="{slug_of(x["id"])}.html">{esc(x["name"])}'
            f'<span>{fmt_num(x.get("elo"))} Elo'
            + (f' · {fmt_price(x, "priceIn")}/M 输入' if x.get("priceIn") is not None else "")
            + "</span></a>" for x in same)
    else:
        same_html = '<p class="dim-note">暂无同厂商其他已收录模型，可在 <a href="../rank.html">排行榜</a> 查看全部。</p>'

    # 竞品/相关：同属地且 Elo 最接近的 6 个模型
    peers = sorted([x for x in MODELS if x["id"] != mid and x.get("elo") is not None and x.get("region") == m.get("region")],
                   key=lambda x: abs((x.get("elo") or 0) - (m.get("elo") or 0)))[:6]
    peers_html = "".join(
        f'<a class="link-item" href="{slug_of(x["id"])}.html">{esc(x["name"])}'
        f'<span>Elo {fmt_num(x.get("elo"))} · {esc(x.get("provider", ""))}</span></a>' for x in peers)

    # ---- 相关对比与专题（P1 页面矩阵内链）----
    related_links = []
    if prov_page:
        related_links.append(
            f'<a class="link-item" href="{prov_url_rel}">{esc(provider)} 全部 {len(prov_page["models"])} 款模型'
            f'<span>厂商专题</span></a>')
    _pairs = MX.flagship_pairs(MODELS)
    for _p in MX.pairs_for_model(_pairs, mid, limit=4):
        related_links.append(
            f'<a class="link-item" href="../compare/{_p["slug"]}.html">{esc(_p["label"])}'
            f'<span>对比</span></a>')
    if not any(p["a"]["id"] == mid or p["b"]["id"] == mid for p in _pairs):
        related_links.append(
            '<a class="link-item" href="../compare.html?m=' + esc(mid) + '">与其他模型两两对比'
            '<span>对比工具</span></a>')
    _rel_scenes = []
    if m.get("priceIn") is not None or m.get("priceOut") is not None:
        _rel_scenes.append("cheapest")
    if m.get("priceCacheHit") is not None:
        _rel_scenes.append("cache-price")
    if m.get("dims"):
        _rel_scenes.append("dimensions")
    if m.get("speed") is not None:
        _rel_scenes.append("fastest")
    if m.get("region") == "china":
        _rel_scenes.append("domestic")
    if m.get("open"):
        _rel_scenes.append("open-source")
    if m.get("superclue") is not None:
        _rel_scenes.append("chinese")
    if (m.get("dims") or {}).get("coding") is not None:
        _rel_scenes.append("coding")
    if m.get("context") is not None:
        _rel_scenes.append("long-context")
    for _s in MX.SCENES:
        if len(_rel_scenes) >= 5:
            break
        if _s["slug"] not in _rel_scenes:
            _rel_scenes.append(_s["slug"])
    _scene_map = {s["slug"]: s for s in MX.SCENES}
    for _slug in _rel_scenes[:5]:
        related_links.append(
            f'<a class="link-item" href="../best/{_slug}.html">{esc(_scene_map[_slug]["name"])}'
            f'<span>场景榜</span></a>')
    related_html = "".join(related_links)

    # ---- JSON-LD ----
    ld_app = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": name,
        "alternateName": mid,
        "applicationCategory": "AIApplication",
        "operatingSystem": "API",
        "description": visible_desc,
        "url": url,
        "provider": {"@type": "Organization", "name": provider},
        "offers": ({
            "@type": "Offer",
            "price": str(m["priceIn"]),
            "priceCurrency": "CNY" if m.get("priceCurrency") == "CNY" else "USD",
            "description": "每百万输入 tokens 价格"
        } if m.get("priceIn") is not None else None),
    }
    ld_app = {k: v for k, v in ld_app.items() if v is not None}
    crumbs = [
        {"@type": "ListItem", "position": 1, "name": "首页", "item": f"{SITE}/"},
        {"@type": "ListItem", "position": 2, "name": "大模型排行榜", "item": f"{SITE}/rank.html"},
        {"@type": "ListItem", "position": 3, "name": provider,
         "item": (f"{SITE}/providers/{prov_page['slug']}.html" if prov_page else f"{SITE}/rank.html?key=elo")},
        {"@type": "ListItem", "position": 4, "name": name, "item": url},
    ]
    ld_faq = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q,
             "acceptedAnswer": {"@type": "Answer", "text": re.sub(r"<[^>]+>", "", a)}}
            for q, a in faq
        ],
    }
    ld_all = [ld_app, {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": crumbs}, ld_faq]

    # 顶部标签
    prov_chip = (f'<a class="chip" href="{prov_url_rel}">厂商 <b>{esc(provider)}</b></a>'
                 if prov_url_rel else f'<span class="chip">厂商 <b>{esc(provider)}</b></span>')
    prov_more = (f' · <a href="{prov_url_rel}">查看厂商专题 →</a>' if prov_url_rel else "")
    prov_crumb_nav = (f'<a href="{prov_url_rel}">{esc(provider)}</a>'
                      if prov_url_rel else f'<span>{esc(provider)}</span>')
    chips = [prov_chip,
             f'<span class="chip">发布时间 <b>{esc(m.get("release") or "—")}</b></span>']
    if m.get("priceIn") is not None or m.get("priceOut") is not None:
        chips.append(f'<span class="chip">价格核验 <b>{esc(price_date_text(m))}</b></span>')
    else:
        chips.append('<span class="chip">价格 <b>未收录</b></span>')
    chips.append(f'<span class="chip">{badge_open(m)}</span>')
    chips.append(f'<span class="chip">{badge_region(m)}</span>')

    baidu_stat = """<script>
var _hmt = _hmt || [];
(function() {
  var hm = document.createElement("script");
  hm.src = "https://hm.baidu.com/hm.js?d3e2eb9c2ec97fd57da3493e0b6788f3";
  var s = document.getElementsByTagName("script")[0];
  s.parentNode.insertBefore(hm, s);
})();
</script>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{esc(desc)}">
<meta name="keywords" content="{esc(name)},{esc(provider)},大模型API价格,大模型排行榜,Elo,SuperCLUE,上下文长度,模型对比">
<meta name="robots" content="index, follow">
<link rel="canonical" href="{url}">
<meta name="theme-color" content="#1E1B4B">
<link rel="icon" type="image/svg+xml" href="../assets/logo.svg">
<title>{esc(title)}</title>
<meta property="og:type" content="article">
<meta property="og:site_name" content="MaaS Rank">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{SITE}/assets/og-image.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="MaaS Rank · {esc(name)} 模型详情">
<meta property="og:url" content="{url}">
<meta property="og:locale" content="zh_CN">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(desc)}">
<meta name="twitter:image" content="{SITE}/assets/og-image.png">
{''.join('<script type="application/ld+json">' + json.dumps(ld, ensure_ascii=False) + '</script>' for ld in ld_all)}
<link rel="stylesheet" href="../css/style.css">
</head>
<body>

{NAV_TEMPLATE}

<main id="main">
  <nav class="crumbs" aria-label="面包屑">
    <a href="../">首页</a><span>›</span>
    <a href="../rank.html">大模型排行榜</a><span>›</span>
    {prov_crumb_nav}<span>›</span>
    <span class="crumb-current">{esc(name)}</span>
  </nav>

  <section class="hero">
    <h1>{esc(name)}</h1>
    <div class="hero-meta">{''.join(chips)}</div>
    <p id="mDesc" class="m-desc">{esc(visible_desc)}</p>
    {variant_note_html}
    <div class="hero-actions">
      <a class="act-btn act-btn-lg" href="../compare.html?m={esc(mid)}">加入模型对比</a>
      <a class="act-btn act-btn-lg" href="../rank.html">查看完整榜单</a>
      <a class="act-btn act-btn-lg" href="../pricing.html">API 价格表</a>
    </div>
  </section>

  <section class="kpi-grid">{kpi_html}</section>

  <section class="card">
    <h2>详细参数</h2>
    <p class="sub">数据快照 {esc(updated)} · 标注 <span class="est-mark">*</span> 的字段为合理估算值</p>
    <div class="table-wrap">
      <table id="paramTable">
        <thead><tr><th scope="col">参数</th><th scope="col">数值</th></tr></thead>
        <tbody>{param_html}</tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>SuperCLUE 能力六维</h2>
    <p class="sub">数理推理 / 科学推理 / 智能体编程 / 指令遵循 / 幻觉控制 / 任务规划 · 满分 100</p>
    {dims_html}
  </section>

  <section class="card">
    <h2>常见问题：{esc(name)}</h2>
    <div class="faq-list">{faq_html}</div>
  </section>

  <section class="grid2">
    <div class="card">
      <h2>同厂商模型</h2>
      <p class="sub">{esc(provider)} 旗下已收录的其他模型{prov_more}</p>
      <div class="link-list">{same_html}</div>
    </div>
    <div class="card">
      <h2>能力相近的模型</h2>
      <p class="sub">同属地 Elo 最接近的模型 · 便于横向比较</p>
      <div class="link-list">{peers_html}</div>
    </div>
  </section>

  <section class="card">
    <h2>相关对比与专题</h2>
    <p class="sub">同厂商专题页、热门 A vs B 对比与场景榜单</p>
    <div class="link-list">{related_html}</div>
  </section>

  <section class="card">
    <h2>数据说明</h2>
    <ul class="text-block note-list">
      <li><b>竞技场 Elo</b>：来自 LMArena 人类盲测投票公开快照，数据期 {esc(((META.get("fieldInfo") or {}).get("elo") or {}).get("date") or updated)}，分数越高代表真实用户偏好越强。</li>
      <li><b>SuperCLUE 智能指数 / 六维</b>：来自 SuperCLUE 公开测评，海外模型多为参考值；{esc((META.get("basisChange") or {}).get("note") or "以官方口径为准")}</li>
      <li><b>API 价格</b>：{esc(price_note())}</li>
      <li><b>上下文与速度</b>：上下文取自厂商公开资料，输出速度为公开评测汇总，部分为估算值。</li>
    </ul>
    <p class="disclaimer"><b>免责声明：</b>本页面为第三方聚合展示，非官方发布，与 {esc(provider)}、LMArena、SuperCLUE 无隶属关系。所有数据仅供选型参考，正式决策请以官方发布为准。完整口径见<a href="../about.html">数据说明</a>。</p>
  </section>
</main>

<footer>
  <div>MaaS Rank · 大模型排行榜 · 数据快照 {esc(updated)} · <a href="../about.html">数据说明</a> · 开源数据，标注来源引用</div>
</footer>

<script src="../js/site.js"></script>
<script src="../js/common.js"></script>
{baidu_stat}
<script src="../js/analytics.js"></script>
</body>
</html>
"""


def _redirect_page(target_file):
    """已合并重复实体/改名的旧模型页：保留兼容入口，canonical 指向新页并立即跳转。"""
    url = f"{SITE}/models/{target_file}"
    return (
        "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<title>模型页面已迁移 | MaaS Rank</title>\n"
        "<meta name=\"robots\" content=\"noindex, follow\">\n"
        f"<link rel=\"canonical\" href=\"{url}\">\n"
        f"<meta http-equiv=\"refresh\" content=\"0; url={url}\">\n"
        f"<script>location.replace({json.dumps(url)});</script>\n"
        "</head>\n<body>\n"
        f"<p>该模型条目已合并到 <a href=\"{url}\">{url}</a>，正在跳转…</p>\n"
        "</body>\n</html>\n"
    )


def gen_model_pages():
    os.makedirs(MODELS_DIR, exist_ok=True)
    valid = {slug_of(m["id"]) + ".html" for m in MODELS}
    # 合并后的旧 ID / 旧名称仍保留跳转页，避免历史链接 404
    redirects = {}
    for m in MODELS:
        target = slug_of(m["id"]) + ".html"
        for alias in (m.get("aliases") or []):
            aslug = base_slug(alias)
            if aslug and aslug + ".html" not in valid:
                redirects[aslug + ".html"] = target
    for fn in os.listdir(MODELS_DIR):
        if fn.endswith(".html") and fn not in valid and fn not in redirects:
            os.remove(os.path.join(MODELS_DIR, fn))
    for m in MODELS:
        out = os.path.join(MODELS_DIR, slug_of(m["id"]) + ".html")
        with open(out, "w", encoding="utf-8") as f:
            f.write(build_model_page(m))
    for fn, target in redirects.items():
        with open(os.path.join(MODELS_DIR, fn), "w", encoding="utf-8") as f:
            f.write(_redirect_page(target))
    print(f"[ok] models/*.html 生成 {len(MODELS)} 个静态模型详情页 + {len(redirects)} 个旧地址跳转页")


# ----------------------------------------------------------------------------
# P0-3：历史日更周报去重（每周只保留最新一篇可索引，其余 noindex,follow）
# ----------------------------------------------------------------------------

def iso_week_key(d):
    y, w, _ = date.fromisoformat(d).isocalendar()
    return f"{y}-W{w:02d}"


def cleanup_weekly_articles():
    if not ARTICLES:
        return
    groups = defaultdict(list)
    for a in ARTICLES:
        f = a.get("file", "")
        if f.startswith("weekly-") and not a.get("draft"):
            try:
                key = iso_week_key(a.get("date"))
            except Exception:
                continue
            groups[key].append(a)
    changed_files = 0
    flagged = 0
    for key, group in groups.items():
        group.sort(key=lambda a: a.get("date") or "", reverse=True)
        for i, a in enumerate(group):
            should_noindex = i > 0            # 同周仅保留最新一篇
            old = bool(a.get("noindex"))
            if should_noindex and not old:
                a["noindex"] = True
                flagged += 1
            elif not should_noindex and old:
                a.pop("noindex", None)
            # 同步修改已生成 HTML 的 robots meta
            p = os.path.join(ROOT, "articles", a.get("file", ""))
            if not os.path.exists(p):
                continue
            with open(p, encoding="utf-8") as f:
                doc = f.read()
            if should_noindex:
                new_doc = re.sub(r'<meta name="robots" content="[^"]*">',
                                 '<meta name="robots" content="noindex, follow">', doc)
            else:
                new_doc = re.sub(r'<meta name="robots" content="[^"]*">',
                                 '<meta name="robots" content="index, follow">', doc)
            if new_doc != doc:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(new_doc)
                changed_files += 1
    with open(os.path.join(ROOT, "data", "articles.json"), "w", encoding="utf-8") as f:
        json.dump(ARTICLES, f, ensure_ascii=False, indent=2)
        f.write("\n")
    kept = sum(1 for g in groups.values() for i, _ in enumerate(g) if i == 0)
    print(f"[ok] 周报去重：{len(groups)} 个自然周保留 {kept} 篇可索引，其余 {flagged} 篇标记 noindex（改动文件 {changed_files} 个）")


# ----------------------------------------------------------------------------
# 历史文章内链改写：model.html?id=xxx → 静态模型页 models/<slug>.html
# ----------------------------------------------------------------------------

def rewrite_article_model_links():
    import urllib.parse
    lookup = dict(BY_ID)
    for m in MODELS:
        for al in (m.get("aliases") or []):
            lookup.setdefault(al, m)

    def norm_key(s):
        # 模型 id 里常带空格（如 "gemini 4 carbon"），别名又可能是连字符写法，
        # 统一成小写+单空格再匹配，避免漏配。
        return re.sub(r"[\s_\-]+", " ", (s or "").strip().lower())

    lookup_norm = {}
    for k, m in lookup.items():
        lookup_norm.setdefault(norm_key(k), m)

    def find_model(raw):
        raw = urllib.parse.unquote(raw).strip()
        return lookup.get(raw) or lookup.get(raw.strip()) or lookup_norm.get(norm_key(raw))

    # 1) 旧格式 model.html?id=<模型名>（id 可能含空格，如 "gemini 4 carbon"）
    pat = re.compile(r'(\.\./)?model\.html\?id=([^"\'&#<>]+)')
    # 2) 早期正则按空格截断造成的残缺静态链接：../models/mistral.html small 3.2
    broken_pat = re.compile(r'(\.\./)?models/([a-z0-9.\-]+)\.html ([^"\'<>]+)')
    changed = 0
    total_links = 0
    art_dir = os.path.join(ROOT, "articles")
    if not os.path.isdir(art_dir):
        return
    for fn in sorted(os.listdir(art_dir)):
        if not fn.endswith(".html"):
            continue
        fp = os.path.join(art_dir, fn)
        with open(fp, encoding="utf-8") as f:
            doc = f.read()
        if "model.html?id=" not in doc and not broken_pat.search(doc):
            continue

        def repl(mt):
            nonlocal total_links
            m = find_model(mt.group(2))
            if not m:
                return mt.group(0)
            total_links += 1
            return f"../models/{slug_of(m['id'])}.html"

        def repl_broken(mt):
            nonlocal total_links
            # slug 被截断后的剩余部分拼回模型名，如 "mistral.html large 4" -> "mistral large 4"
            guess = (mt.group(2) + " " + mt.group(3)).strip()
            m = find_model(guess)
            if not m:
                return mt.group(0)
            total_links += 1
            return f"../models/{slug_of(m['id'])}.html"

        new_doc = pat.sub(repl, doc)
        new_doc = broken_pat.sub(repl_broken, new_doc)
        if new_doc != doc:
            with open(fp, "w", encoding="utf-8") as f:
                f.write(new_doc)
            changed += 1
    print(f"[ok] 文章内链改写：{total_links} 处模型链接指向静态页（改动 {changed} 个文件）")


def prerender_about():
    """about.html 里数据相关数字是 JS 动态填充的，静态 HTML 还留着旧值（444/23/2026年7月），
    爬虫和首屏会看到过时内容；这里按当前数据把静态文本一起刷新（JS 加载后仍会再覆盖一遍）。"""
    path = os.path.join(ROOT, "about.html")
    with open(path, encoding="utf-8") as f:
        doc = f.read()
    cov = price_coverage()
    updated = META.get("updated", "")
    price_date = ((META.get("fieldInfo") or {}).get("price") or {}).get("date") or price_date_text()
    n_official = sum(1 for m in priced_models() if m.get("priceSource") == "官网")
    n_legacy = cov["priced"] - n_official
    values = {
        "dataDate": updated,
        "modelCount": str(len(MODELS)),
        "priceCoverage": f"{cov['priced']} / {cov['total']} 款",
        "footDate": updated,
        "aboutTotal": str(cov["total"]),
        "aboutPriced": str(cov["priced"]),
        "aboutOfficial": str(n_official),
        "aboutLegacy": str(n_legacy),
        "aboutOfficial2": str(n_official),
        "aboutLegacy2": str(n_legacy),
        "aboutPriceDate": price_date,
    }
    for k, v in values.items():
        if f'id="{k}"' not in doc:
            raise RuntimeError(f"about.html 找不到 #{k}")
        doc = re.sub(rf'(<span id="{k}">).*?(</span>)',
                     lambda mt, _v=esc(v): mt.group(1) + _v + mt.group(2), doc, count=1, flags=re.S)
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"[ok] about.html 预渲染：{values['modelCount']} 模型 / 有价 {values['aboutPriced']} 款 / 价格日 {price_date}")


def prerender_report():
    """把周报首屏（区间/摘要/关键变化表）预渲染进静态 HTML，避免爬虫与首屏只看到“正在加载”。"""
    path = os.path.join(ROOT, "report.html")
    with open(path, encoding="utf-8") as f:
        doc = f.read()
    cur = MODELS
    updated = META.get("updated", "")
    prev = PREV or {}
    prev_models = prev.get("models") or []
    prev_date = prev.get("date") or ""
    if not prev_models or not prev_date:
        top = sorted(cur, key=lambda m: -(m.get("elo") or -1))[:5]
        rows = "".join(
            f'<tr><td>{i + 1}</td><td><a class="r-model" href="{model_href(m)}">{esc(m["name"])}</a>'
            f'<span class="r-vendor">{esc(m.get("provider", ""))}</span></td>'
            f'<td>{esc(fmt_num(m.get("elo")))}</td><td>{esc(fmt_num(m.get("superclue")))}</td>'
            f'<td>{esc(fmt_cny(m.get("priceIn")))}</td><td>{esc(fmt_cny(m.get("priceOut")))}</td></tr>'
            for i, m in enumerate(top))
        body = ('<section class="card r-section"><h2>当前榜单 Top 5</h2>'
                '<p class="sub">首个周报周期的基线数据，便于后续对比排名与价格变化</p>'
                '<div class="table-wrap"><table class="r-table"><thead><tr><th>排名</th><th>模型</th>'
                '<th>竞技场 Elo</th><th>SuperCLUE</th><th>输入价</th><th>输出价</th></tr></thead>'
                f'<tbody>{rows}</tbody></table></div></section>')
        doc = set_head(doc, title="榜单变化周报 · 每周模型排名与价格变化 | MaaS Rank",
                       desc="大模型榜单每周变化周报：竞技场 Elo 排名升降、SuperCLUE 中文能力变化、API 价格调整汇总。数据每周自动更新。")
        mapping = {
            "rDesc": "本期为首期基线快照，已完整记录当前榜单数据；下周起将在此展示与上一期的逐项变化。",
            "rRange": f"基线快照 <b>{esc(updated)}</b>",
            "rCount": f"收录模型 <b>{len(cur)}</b> 个",
            "rUpdated": "数据每周自动更新",
            "rBody": body,
        }
    else:
        prev_map = prev_index(prev_models)
        cur_map = {m["id"]: m for m in cur}
        elo_changes, cn_changes, price_changes, added, removed = [], [], [], [], []
        for m in cur:
            p = prev_map.get(m["id"])
            if not p:
                added.append(m)
                continue
            if m.get("elo") is not None and p.get("elo") is not None and m["elo"] != p["elo"]:
                elo_changes.append((m, p, m["elo"] - p["elo"]))
            if m.get("superclue") is not None and p.get("superclue") is not None and m["superclue"] != p["superclue"]:
                cn_changes.append((m, p, round(m["superclue"] - p["superclue"], 2)))
            if ((p.get("priceIn") is not None and m.get("priceIn") != p.get("priceIn")) or
                    (p.get("priceOut") is not None and m.get("priceOut") != p.get("priceOut"))):
                price_changes.append((m, p))
        for pid, p in prev_map.items():
            if pid not in cur_map:
                removed.append(p)
        elo_changes.sort(key=lambda x: -abs(x[2]))
        cn_changes.sort(key=lambda x: -abs(x[2]))
        n_up = sum(1 for x in elo_changes if x[2] > 0)
        n_down = len(elo_changes) - n_up
        summary = (f"本期 {updated} 快照与 {prev_date} 相比："
                   f"{len(elo_changes)} 个模型竞技场 Elo 变化（{n_up} 升 {n_down} 降），"
                   f"{len(cn_changes)} 个模型中文能力变化，{len(price_changes)} 个模型调整 API 价格"
                   + (f"，新增收录 {len(added)} 个模型" if added else "")
                   + (f"，移出 {len(removed)} 个模型" if removed else "") + "。")
        sections = []
        if elo_changes:
            rows = "".join(
                f'<tr><td><a class="r-model" href="{model_href(m)}">{esc(m["name"])}</a>'
                f'<span class="r-vendor">{esc(m.get("provider", ""))}</span></td>'
                f'<td>{esc(fmt_num(p.get("elo")))}</td><td>{esc(fmt_num(m.get("elo")))}</td>'
                f'<td><span class="{"diff-up" if dv > 0 else "diff-down"}">'
                f'{"▲ +" if dv > 0 else "▼ "}{dv}</span></td></tr>'
                for m, p, dv in elo_changes[:20])
            more = f"（仅展示变化幅度前 {min(20, len(elo_changes))} 项，完整列表见页面数据）" if len(elo_changes) > 20 else ""
            sections.append(
                '<section class="card r-section"><h2>竞技场 Elo 变化</h2>'
                '<p class="sub">LMArena 人类偏好盲测评分，按变化幅度排序' + more + '</p>'
                '<div class="table-wrap"><table class="r-table"><thead><tr><th>模型</th><th>上期</th>'
                f'<th>本期</th><th>变化</th></tr></thead><tbody>{rows}</tbody></table></div></section>')
        if price_changes:
            rows = "".join(
                f'<tr><td><a class="r-model" href="{model_href(m)}">{esc(m["name"])}</a>'
                f'<span class="r-vendor">{esc(m.get("provider", ""))}</span></td>'
                f'<td>{esc(fmt_cny(p.get("priceIn")))} → {esc(fmt_cny(m.get("priceIn")))}</td>'
                f'<td>{esc(fmt_cny(p.get("priceOut")))} → {esc(fmt_cny(m.get("priceOut")))}</td></tr>'
                for m, p in price_changes[:20])
            sections.append(
                '<section class="card r-section"><h2>API 价格调整</h2>'
                '<p class="sub">每百万 tokens 价格，按人民币折算</p>'
                '<div class="table-wrap"><table class="r-table"><thead><tr><th>模型</th>'
                f'<th>输入价格</th><th>输出价格</th></tr></thead><tbody>{rows}</tbody></table></div></section>')
        if added:
            rows = "".join(
                f'<tr><td><a class="r-model" href="{model_href(m)}">{esc(m["name"])}</a>'
                f'<span class="r-vendor">{esc(m.get("provider", ""))}</span></td>'
                f'<td>{esc(fmt_num(m.get("elo")))}</td>'
                f'<td>{esc(fmt_num(m.get("superclue")))}</td>'
                f'<td>{esc(fmt_cny(m.get("priceOut")))}</td></tr>'
                for m in added)
            sections.append(
                '<section class="card r-section"><h2>本期新增收录</h2><p class="sub">新进入榜单的模型</p>'
                '<div class="table-wrap"><table class="r-table"><thead><tr><th>模型</th><th>竞技场 Elo</th>'
                f'<th>SuperCLUE</th><th>输出价</th></tr></thead><tbody>{rows}</tbody></table></div></section>')
        if not sections:
            sections.append('<section class="card r-section">'
                            '<h2>本期榜单保持稳定</h2>'
                            f'<p class="sub">与 {esc(prev_date)} 快照相比，Elo、中文能力与 API 价格均无变化。</p></section>')
        body = "".join(sections)
        doc = set_head(
            doc,
            title=f"榜单变化周报 {prev_date} → {updated}：{len(elo_changes)} 个模型 Elo 变化 | MaaS Rank",
            desc=summary)
        mapping = {
            "rDesc": esc(summary),
            "rRange": f"对比区间 <b>{esc(prev_date)} → {esc(updated)}</b>",
            "rCount": f"收录模型 <b>{len(cur)}</b> 个",
            "rUpdated": f"数据快照 <b>{esc(updated)}</b>",
            "rBody": body,
        }
    # 首屏直接展示内容；加载态默认隐藏，JS 接管后行为不变
    doc = doc.replace('<section class="hero" id="viewLoading">',
                      '<section class="hero" id="viewLoading" hidden>')
    doc = doc.replace('<section class="hero" id="viewContent" hidden>',
                      '<section class="hero" id="viewContent">')
    doc = inject_ids(doc, mapping)
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"[ok] report.html 预渲染：{mapping.get('rDesc', '')[:40]}…")


def main():
    if not MODELS:
        print("[error] data/models.json 无数据", file=sys.stderr)
        return 1
    build_slug_map()
    prerender_index()
    prerender_rank()
    prerender_pricing()
    prerender_articles()
    prerender_about()
    prerender_report()
    gen_model_pages()
    cleanup_weekly_articles()
    rewrite_article_model_links()
    print("[done] 静态化完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
