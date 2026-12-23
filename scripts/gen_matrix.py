#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1 页面矩阵生成器。

在 gen_static.py（核心页预渲染 + 模型详情页）之后运行，产出三类可收录的静态页面：

1. providers/<slug>.html  厂商专题页：某厂商全部模型、价格、旗舰与选型建议
2. compare/<a>-vs-<b>.html  A vs B 两两对比页：参数并排表、成本测算、结论与 FAQ
3. best/<scene>.html      场景榜单页：最便宜 / 中文最强 / 编程最强 / 长上下文 / 开源 / 国产

同时：
- 在首页注入「热门专题」导航区块（index.html 中 MATRIX:START/END 之间）
- 给历史文章补 BreadcrumbList 结构化数据（幂等）
- 模型页里的厂商 / 对比 / 场景内链由 gen_static.py 负责，两边共用 matrix_defs.py

幂等：重复执行输出一致；不再存在的厂商页 / 对比页会被清掉。
"""
import json
import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_static as G          # noqa: E402
import matrix_defs as MX        # noqa: E402
from seo_util import fit_title, fit_desc  # noqa: E402

ROOT = G.ROOT
SITE = G.SITE
PROVIDERS_DIR = os.path.join(ROOT, "providers")
COMPARE_DIR = os.path.join(ROOT, "compare")
BEST_DIR = os.path.join(ROOT, "best")

esc = G.esc
fmt_num = G.fmt_num
fmt_ctx = G.fmt_ctx
fmt_speed = G.fmt_speed
fmt_bench = G.fmt_bench

BAIDU_STAT = """<script>
var _hmt = _hmt || [];
(function() {
  var hm = document.createElement("script");
  hm.src = "https://hm.baidu.com/hm.js?d3e2eb9c2ec97fd57da3493e0b6788f3";
  var s = document.getElementsByTagName("script")[0];
  s.parentNode.insertBefore(hm, s);
})();
</script>"""


# ----------------------------------------------------------------------------
# 通用片段
# ----------------------------------------------------------------------------

def p_disp(m, field):
    """表格价格：统一折合人民币展示，海外报价在括号内保留美元原价；免费/未收录原样标注。"""
    v = m.get(field)
    if v is None:
        return '<span class="price-missing" title="未收录官方定价：可能未公开报价或需按量询价，不代表免费">未收录</span>'
    if v == 0:
        return '<span class="price-free">限时免费</span>'
    if m.get("priceCurrency") == "CNY":
        return f"¥{float(v):.2f}"
    cny = float(v) * G.USD_CNY
    return f'¥{cny:.2f}<span class="price-orig"> (${float(v):.2f})</span>'


def price_text(m, field, with_unit=True):
    """自然语言价格：用于 FAQ / 结论段。统一人民币折合价为默认展示，美元原价放括号内。"""
    v = m.get(field)
    unit = "/百万 tokens" if with_unit else ""
    if v is None:
        return "未收录"
    if v == 0:
        return "限时免费"
    if m.get("priceCurrency") == "CNY":
        return f"¥{float(v):.2f}{unit}"
    cny = float(v) * G.USD_CNY
    return f"¥{cny:.2f}（${float(v):.2f}）{unit}"


def model_cell(m, prefix="../"):
    return (f'<td><a href="{prefix}models/{G.slug_of(m["id"])}.html">{esc(m["name"])}</a>'
            f'<div class="mprov">{esc(MX.canon_provider(m.get("provider")))} · {G.region_name(m.get("region"))}</div></td>')


def elo_cell(m):
    return f'<td class="num">{fmt_num(m.get("elo"))}{G.est_mark(m, "elo")}</td>'


def crumbs_html(items):
    """items: [(name, href|None)]，最后一项为当前页。"""
    parts = []
    for i, (name, href) in enumerate(items):
        if href and i < len(items) - 1:
            parts.append(f'<a href="{href}">{esc(name)}</a>')
        else:
            parts.append(f'<span class="crumb-current">{esc(name)}</span>')
        if i < len(items) - 1:
            parts.append("<span>›</span>")
    return f'<nav class="crumbs" aria-label="面包屑">{"".join(parts)}</nav>'


def crumbs_ld(items):
    out = []
    for i, (name, href) in enumerate(items):
        url = href if href and href.startswith("http") else f"{SITE}/{href.lstrip('/')}"
        out.append({"@type": "ListItem", "position": i + 1, "name": name, "item": url})
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": out}


def faq_ld(faq):
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q,
             "acceptedAnswer": {"@type": "Answer", "text": re.sub(r"<[^>]+>", "", a)}}
            for q, a in faq
        ],
    }


def faq_html(faq, open_first=True):
    return "".join(
        f'<details class="faq-item"' + (" open" if (i == 0 and open_first) else "")
        + f'><summary>{esc(q)}</summary><p>{a}</p></details>'
        for i, (q, a) in enumerate(faq))


def page_shell(*, title, desc, url, body, ld_all, keywords="", og_alt=None, og_type="article"):
    title = fit_title(title)
    desc = fit_desc(desc)
    ld_html = "".join(
        '<script type="application/ld+json">' + json.dumps(ld, ensure_ascii=False) + "</script>"
        for ld in ld_all if ld)
    alt = esc(og_alt or title)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{esc(desc)}">
<meta name="keywords" content="{esc(keywords)}">
<meta name="robots" content="index, follow">
<link rel="canonical" href="{url}">
<meta name="theme-color" content="#1E1B4B">
<link rel="icon" type="image/svg+xml" href="../assets/logo.svg">
<title>{esc(title)}</title>
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="MaaS Rank">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{SITE}/assets/og-image.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="MaaS Rank · {alt}">
<meta property="og:url" content="{url}">
<meta property="og:locale" content="zh_CN">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(desc)}">
<meta name="twitter:image" content="{SITE}/assets/og-image.png">
{ld_html}
<link rel="stylesheet" href="../css/style.css">
</head>
<body>

{G.NAV_TEMPLATE}

<main id="main">
{body}
</main>

<footer>
  <div>MaaS Rank · 大模型排行榜 · 数据快照 {esc(G.META.get("updated", ""))} · <a href="../about.html">数据说明</a> · 开源数据，标注来源引用</div>
</footer>

<script src="../js/site.js"></script>
<script src="../js/common.js"></script>
{BAIDU_STAT}
<script src="../js/analytics.js"></script>
</body>
</html>
"""


def topic_groups(groups):
    """groups: [(标题, [(文字, href)])] -> 每行一组（左侧标题 + 右侧胶囊链接，自动换行）。"""
    rows = []
    for title, links in groups:
        if not links:
            continue
        items = "".join(f'<a href="{href}">{esc(text)}</a>' for text, href in links)
        rows.append(
            f'<div class="topic-group"><h3>{esc(title)}</h3>'
            f'<div class="topic-links">{items}</div></div>')
    return f'<div class="topic-groups">{"".join(rows)}</div>'


def table_html(columns, rows):
    """columns: [(标题, 是否数值列)]；rows: 每行 td 的 HTML 列表（不含 tr）。"""
    head = "".join(
        f'<th scope="col"{"" if not num else ""}>{esc(c)}</th>' for c, num in columns)
    body = "".join("<tr>" + "".join(r) + "</tr>" for r in rows)
    return (f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


def price_note_short():
    cov = G.price_coverage()
    return (f"价格核验于 {G.price_date_text()}，统一折算为人民币展示（¥/百万 tokens），括号内为官方原币种报价（海外及部分国内厂商官网以美元计价，按 $1≈¥{G.USD_CNY:g} 折算）；"
            f"当前仅 {cov['priced']} / {cov['total']} 款模型有公开定价，未收录不代表免费。")


# ----------------------------------------------------------------------------
# 1) 厂商专题页
# ----------------------------------------------------------------------------

def build_provider_page(prov, all_providers, all_pairs):
    pname = prov["name"]
    ms = prov["models"]
    slug = prov["slug"]
    url = f"{SITE}/providers/{slug}.html"
    n = len(ms)
    opened = [m for m in ms if m.get("open")]
    closed_n = n - len(opened)
    top = ms[0]
    top2 = ms[1] if n > 1 else None
    ym = G.ym_text()
    priced_out = [m for m in ms if m.get("priceOut") is not None]
    priced_in = [m for m in ms if m.get("priceIn") is not None]
    cheapest = None
    if priced_in:
        free = [m for m in priced_in if m.get("priceIn") == 0]
        cheapest = free[0] if free else min(priced_in, key=lambda m: (G.price_to_cny(m, "priceIn"), m["id"]))
    sc_models = sorted([m for m in ms if m.get("superclue") is not None],
                       key=lambda m: (-m["superclue"], m["id"]))
    ctx_models = sorted([m for m in ms if m.get("context") is not None],
                        key=lambda m: (-m["context"], -MX.elo_of(m)))

    # ---- 标题 / 描述 ----
    elo_rank = G.ELO_RANK.get(top["id"])
    title = f"{pname} 大模型有哪些？全部 {n} 款模型价格、Elo 与上下文（{ym}） | MaaS Rank"
    desc = (f"{pname} 旗下共收录 {n} 款大模型，旗舰 {top['name']} 竞技场 Elo {fmt_num(top.get('elo'))}"
            f"（全榜第 {elo_rank}）。查看 {pname} 全部模型的 API 价格、上下文窗口与开源情况对比。")

    # ---- 概览段 ----
    intro_bits = [
        f"{pname} 是 MaaS Rank 收录的 {n} 款大模型所属厂商" if False else
        f"MaaS Rank 目前收录 {pname} 旗下 {n} 款大模型（开源 {len(opened)} 款、闭源 {closed_n} 款）。",
        f"竞技场 Elo 最高的是 <a href=\"../models/{G.slug_of(top['id'])}.html\">{esc(top['name'])}</a>，"
        f"{fmt_num(top.get('elo'))} 分，全榜第 {elo_rank} 名" + (f"；第二位是 {esc(top2['name'])}（{fmt_num(top2.get('elo'))} 分）" if top2 else "") + "。",
    ]
    if sc_models:
        intro_bits.append(f"中文能力（SuperCLUE）最强的是 {esc(sc_models[0]['name'])}（{fmt_num(sc_models[0]['superclue'])} 分）。")
    if cheapest:
        intro_bits.append(f"已收录公开定价的模型里，输入价最低的是 {esc(cheapest['name'])}（输入 {price_text(cheapest, 'priceIn')}）。")
    else:
        intro_bits.append(f"目前 {pname} 旗下模型均未收录官方公开定价，需以官网询价为准。")
    intro = "".join(intro_bits)
    if any(re.search(r"(?i)\b(nvfp4|bf16|fp8|fp4|int4|int8|awq|gptq)\b", m.get("name", "")) for m in ms):
        intro += ("<br><br><strong>关于量化版本</strong>：名称带 Nvfp4、Bf16、Fp8 等后缀的条目是同一模型的"
                  "不同量化/精度部署版本；评测与计费一致的已合并到基础型号展示（原地址自动跳转），评测分数不同的版本单独列出。")

    # ---- 全部模型表 ----
    rows = []
    for i, m in enumerate(ms):
        rows.append([
            f'<td class="num">{i + 1}</td>',
            model_cell(m),
            f'<td class="num">{fmt_num(m.get("elo"))}{G.est_mark(m, "elo")}</td>',
            f'<td class="num">{fmt_num(m.get("superclue")) if m.get("superclue") is not None else "—"}</td>',
            f'<td class="num">{p_disp(m, "priceIn")}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
            f'<td class="num">{fmt_ctx(m.get("context"))}</td>',
            f'<td>{G.badge_open(m)}</td>',
        ])
    cols = [("#", True), ("模型", False), ("竞技场 Elo", True), ("SuperCLUE", True),
            ("输入价/M（折合¥）", True), ("输出价/M（折合¥）", True), ("上下文", True), ("开源", False)]
    table = table_html(cols, rows)

    # ---- FAQ ----
    faq = []
    q1 = f"{pname} 哪个模型最强？"
    a1 = (f"按 LMArena 竞技场 Elo，{pname} 当前最强的是 {top['name']}（{fmt_num(top.get('elo'))} 分，全榜第 {elo_rank} 名）")
    if top2:
        a1 += f"，其后是 {top2['name']}（{fmt_num(top2.get('elo'))} 分）"
    a1 += "。Elo 来自真实用户盲测投票，分差 25 分以内通常属于噪声区间。"
    if sc_models:
        a1 += f"中文测评方面，{sc_models[0]['name']} 以 SuperCLUE {fmt_num(sc_models[0]['superclue'])} 分领跑该厂商。"
    faq.append((q1, a1))

    q2 = f"{pname} 有开源模型吗？"
    if opened:
        rest_names = [x["name"] for x in opened[1:6]]
        rest_txt = (f"，其他还包括 {'、'.join(rest_names)} 等" if rest_names else "")
        a2 = (f"有。{pname} 在本站收录的 {n} 款模型中，开源模型 {len(opened)} 款，Elo 最高的是 {opened[0]['name']}"
              f"（{fmt_num(opened[0].get('elo'))} 分）{rest_txt}。"
              f"完整开源模型见 <a href=\"../best/open-source.html\">开源大模型排行榜</a>。")
    else:
        a2 = (f"没有。本站收录的 {pname} 旗下 {n} 款模型目前均为闭源模型，"
              f"如需可私有化部署的开源模型，可查看 <a href=\"../best/open-source.html\">开源大模型排行榜</a>。")
    faq.append((q2, a2))

    q3 = f"{pname} 的 API 价格是多少？"
    if priced_out or priced_in:
        ps = "；".join(
            f"{m['name']} 输入 {price_text(m, 'priceIn')}、输出 {price_text(m, 'priceOut')}"
            for m in (priced_out or priced_in)[:4])
        a3 = (f"截至 {G.price_date_text()}，{pname} 旗下有公开定价的模型 {len(set(m['id'] for m in priced_out + priced_in))} 款，例如：{ps}。"
              f"其余模型本站未收录官方定价，不代表免费。详见 <a href=\"../pricing.html\">API 价格表</a>。")
    else:
        a3 = (f"截至 {G.price_date_text()}，本站未收录 {pname} 旗下模型的官方 API 定价，不代表免费——"
              f"可能是未公开报价或需按量询价，请以官网为准。已收录定价的模型见 <a href=\"../pricing.html\">API 价格表</a>。")
    faq.append((q3, a3))

    if ctx_models:
        longest = ctx_models[0]
        q4 = f"{pname} 哪些模型支持长上下文？"
        max_ctx = longest.get("context")
        same = [m for m in ctx_models if m.get("context") == max_ctx]
        rest_ctx = [m for m in ctx_models if m.get("context") != max_ctx][:4]
        if len(same) > 1:
            tie_names = "、".join(m["name"] for m in same[:5])
            a4 = (f"本站收录了 {len(ctx_models)} 款 {pname} 模型的上下文窗口数据，其中 {tie_names} 共 {len(same)} 款均为 "
                  f"{fmt_ctx(max_ctx)} tokens 的最大窗口"
                  + (f"；其余 {len(rest_ctx)} 款为 " + "、".join(f"{m['name']}（{fmt_ctx(m.get('context'))}）" for m in rest_ctx) + "。"
                     if rest_ctx else "。"))
        else:
            lst = "、".join(f"{m['name']}（{fmt_ctx(m.get('context'))}）" for m in rest_ctx)
            a4 = (f"本站收录了 {len(ctx_models)} 款 {pname} 模型的上下文窗口数据，其中最大的是 {longest['name']}，"
                  f"支持 {fmt_ctx(max_ctx)} tokens"
                  + (f"；其余 1 款为 {lst}。" if len(rest_ctx) == 1 else (f"；其余 {len(rest_ctx)} 款包括 {lst}。" if lst else "。")))
        a4 += '更多长上下文模型见 <a href="../best/long-context.html">长上下文大模型排行</a>。'
        faq.append((q4, a4))

    # ---- 相关厂商 / 相关对比 ----
    rel_prov = [x for x in all_providers if x["name"] != pname][:6]
    prov_links = [(f"{x['name']}（{len(x['models'])} 款）", f"{x['slug']}.html") for x in rel_prov]
    rel_pairs = [p for p in all_pairs if p["prov_a"] == pname or p["prov_b"] == pname][:6]
    pair_links = [(p["label"], f"../compare/{p['slug']}.html") for p in rel_pairs]
    scene_links = [(s["short"], f"../best/{s['slug']}.html") for s in MX.SCENES]

    # ---- 结构化数据 ----
    crumbs_items = [("首页", "../"), ("大模型排行榜", "../rank.html"), (pname, None)]
    ld_org = {"@context": "https://schema.org", "@type": "Organization", "name": pname,
              "description": f"{pname} 旗下共收录 {n} 款大模型"}
    ld_list = {
        "@context": "https://schema.org", "@type": "ItemList",
        "name": f"{pname} 大模型列表", "numberOfItems": n,
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": m["name"],
             "url": f"{SITE}/models/{G.slug_of(m['id'])}.html"}
            for i, m in enumerate(ms[:30])
        ],
    }
    ld_all = [
        crumbs_ld([("首页", ""), ("大模型排行榜", "rank.html"), (pname, f"providers/{slug}.html")]),
        ld_org, ld_list, faq_ld(faq),
    ]

    chips = [f'<span class="chip">收录模型 <b>{n} 款</b></span>',
             f'<span class="chip">开源 <b>{len(opened)} 款</b></span>',
             f'<span class="chip">最高 Elo <b>{fmt_num(top.get("elo"))}</b></span>',
             f'<span class="chip">公开定价 <b>{len(priced_out)} 款</b></span>']

    body = f"""{crumbs_html(crumbs_items)}

  <section class="hero">
    <h1>{esc(pname)} 大模型排行榜与 API 价格</h1>
    <div class="hero-meta">{''.join(chips)}</div>
    <p class="m-desc">{intro}</p>
    <div class="hero-actions">
      <a class="act-btn act-btn-lg" href="../rank.html">查看完整榜单</a>
      <a class="act-btn act-btn-lg" href="../pricing.html">API 价格表</a>
      <a class="act-btn act-btn-lg" href="../compare.html">模型对比工具</a>
    </div>
  </section>

  <section class="card">
    <h2>{esc(pname)} 全部模型（{n} 款，按竞技场 Elo 排序）</h2>
    <p class="sub">数据快照 {esc(G.META.get("updated", ""))} · {price_note_short()}</p>
    {table}
  </section>

  <section class="card">
    <h2>常见问题：{esc(pname)} 模型选型</h2>
    <div class="faq-list">{faq_html(faq)}</div>
  </section>

  <section class="card">
    <h2>按场景找模型</h2>
    {topic_groups([("场景榜单", scene_links), ("热门对比", pair_links), ("其他厂商", prov_links)])}
  </section>

  <section class="card">
    <h2>数据说明</h2>
    <ul class="text-block note-list">
      <li><b>竞技场 Elo</b>：来自 LMArena 人类盲测投票公开快照，分数越高代表真实用户偏好越强；分差 25 分以内通常属噪声区间。</li>
      <li><b>API 价格</b>：{esc(G.price_note())}</li>
      <li><b>上下文与速度</b>：上下文取自厂商公开资料，部分模型本期尚未收录，显示为「—」不代表不支持长上下文。</li>
    </ul>
    <p class="disclaimer"><b>免责声明：</b>本页面为第三方聚合展示，非官方发布，与 {esc(pname)}、LMArena、SuperCLUE 无隶属关系。所有数据仅供选型参考，正式决策请以官方发布为准。完整口径见<a href="../about.html">数据说明</a>。</p>
  </section>"""

    return page_shell(title=title, desc=desc, url=url, body=body, ld_all=ld_all,
                      keywords=f"{pname},大模型,API价格,大模型排行榜,Elo,上下文,开源模型",
                      og_alt=f"{pname} 大模型列表")


# ----------------------------------------------------------------------------
# 2) A vs B 对比页
# ----------------------------------------------------------------------------

def _cmp_text(a, b, field):
    """比较两个模型某数值字段，返回 (胜出者, 说明)。缺数据时返回 (None, 说明)。"""
    va, vb = a.get(field), b.get(field)
    if va is None and vb is None:
        return None, "两款模型均未收录该数据"
    if va is None:
        return b, f"{a['name']} 未收录，{b['name']} 为 {fmt_num(vb)}"
    if vb is None:
        return a, f"{b['name']} 未收录，{a['name']} 为 {fmt_num(va)}"
    if va == vb:
        return None, f"两者相同（{fmt_num(va)}）"
    return (a if va > vb else b), f"{a['name']} {fmt_num(va)} vs {b['name']} {fmt_num(vb)}"


def build_compare_page(pair, all_pairs, prov_map):
    a, b = pair["a"], pair["b"]
    pa, pb = MX.canon_provider(a.get("provider")), MX.canon_provider(b.get("provider"))
    slug = pair["slug"]
    url = pair["url"]
    an, bn = a["name"], b["name"]
    ym = G.ym_text()
    rank_a, rank_b = G.ELO_RANK.get(a["id"]), G.ELO_RANK.get(b["id"])

    # ---- 基础对比结论 ----
    elo_a, elo_b = a.get("elo"), b.get("elo")
    elo_diff = abs((elo_a or 0) - (elo_b or 0))
    elo_win = a if (elo_a or 0) >= (elo_b or 0) else b

    outa, outb = G.price_to_cny(a, "priceOut"), G.price_to_cny(b, "priceOut")
    ina, inb = G.price_to_cny(a, "priceIn"), G.price_to_cny(b, "priceIn")
    price_win = None
    if outa is not None and outb is not None and outa != outb:
        price_win = a if outa < outb else b

    # ---- 标题 / 描述（只承诺双方都确有数据的指标）----
    both_elo = elo_a is not None and elo_b is not None
    both_sc = a.get("superclue") is not None and b.get("superclue") is not None
    both_bench = a.get("bench") is not None and b.get("bench") is not None
    both_ctx = a.get("context") is not None and b.get("context") is not None
    has_price = any(x is not None for x in (outa, outb, ina, inb))
    title_parts = []
    if ina is not None or outa is not None or inb is not None or outb is not None:
        title_parts.append("价格")
    if both_elo:
        title_parts.append("Elo 排名")
    if both_ctx:
        title_parts.append("上下文")
    if both_sc:
        title_parts.append("中文能力")
    if not title_parts:
        title_parts.append("参数")
    if len(title_parts) == 1:
        title_tail = title_parts[0] + "对比"
    else:
        sp = " " if title_parts[-1][:1].isascii() else ""
        title_tail = "、".join(title_parts[:-1]) + "与" + sp + title_parts[-1] + "对比"
    title = f"{an} vs {bn}：{title_tail}（{ym}） | MaaS Rank"
    desc_bits = []
    if both_elo:
        desc_bits.append(f"竞技场 Elo {fmt_num(elo_a)} vs {fmt_num(elo_b)}")
    if has_price:
        desc_bits.append(f"输出价 {price_text(a, 'priceOut')} vs {price_text(b, 'priceOut')}")
    if both_sc:
        desc_bits.append(f"SuperCLUE {fmt_num(a.get('superclue'))} vs {fmt_num(b.get('superclue'))}")
    if both_ctx:
        desc_bits.append(f"上下文 {fmt_ctx(a.get('context'))} vs {fmt_ctx(b.get('context'))}")
    desc = (f"{an} 与 {bn} 横向对比：" + "，".join(desc_bits) + "，"
            + ("附参数对照表、成本测算与选型建议。" if has_price else "附参数对照表与选型建议。"))

    # ---- 结论速览 ----
    verdict = []
    if elo_a is not None and elo_b is not None:
        tail = "，差距在 25 分噪声区间内，实际体验接近" if elo_diff <= 25 else "，差距超过 25 分，有一定区分度"
        verdict.append(f"<li><b>能力（Elo）</b>：{esc(elo_win['name'])} 更高，{fmt_num(elo_a)} vs {fmt_num(elo_b)}（高 {fmt_num(elo_diff)} 分）{tail}。"
                       f"{esc(an)} 全榜第 {rank_a or '—'}，{esc(bn)} 全榜第 {rank_b or '—'}。</li>")
    if a.get("bench") is not None and b.get("bench") is not None:
        winner = an if a["bench"] >= b["bench"] else bn
        verdict.append(f"<li><b>综合能力分</b>：{esc(an)} {fmt_bench(a.get('bench'))} vs {esc(bn)} {fmt_bench(b.get('bench'))}，{esc(winner)} 略高。</li>")
    if a.get("superclue") is not None and b.get("superclue") is not None:
        winner = an if a["superclue"] >= b["superclue"] else bn
        verdict.append(f"<li><b>中文能力（SuperCLUE）</b>：{esc(winner)} 更强（{fmt_num(a.get('superclue'))} vs {fmt_num(b.get('superclue'))}）。</li>")
    if outa is not None or outb is not None or ina is not None or inb is not None:
        if price_win:
            cheap, dear = (a, b) if price_win is a else (b, a)
            cheap_out, dear_out = (outa, outb) if price_win is a else (outb, outa)
            ratio = ""
            if cheap_out and dear_out:
                ratio = f"，输出价约为对方的 1/{dear_out / cheap_out:.1f}"
            verdict.append(f"<li><b>价格</b>：{esc(cheap['name'])} 更便宜（输出 {price_text(cheap, 'priceOut')} vs {price_text(dear, 'priceOut')}{ratio}）。</li>")
        else:
            verdict.append(f"<li><b>价格</b>：两者输出价相同或数据不完整；{esc(an)} 输出 {price_text(a, 'priceOut')}，{esc(bn)} 输出 {price_text(b, 'priceOut')}。</li>")
    if a.get("context") is not None and b.get("context") is not None:
        ctx_win = an if a["context"] >= b["context"] else bn
        verdict.append(f"<li><b>上下文</b>：{esc(an)} {fmt_ctx(a.get('context'))} vs {esc(bn)} {fmt_ctx(b.get('context'))}，{esc(ctx_win)} 更大。</li>")
    elif a.get("context") is not None or b.get("context") is not None:
        one = a if a.get("context") is not None else b
        verdict.append(f"<li><b>上下文</b>：仅 {esc(one['name'])} 收录了窗口数据（{fmt_ctx(one.get('context'))} tokens），另一款本期未收录。</li>")
    verdict.append(f"<li><b>定位</b>：{esc(an)} 为 {esc(pa)} 的{'开源' if a.get('open') else '闭源'}模型（{G.region_name(a.get('region'))}）；"
                   f"{esc(bn)} 为 {esc(pb)} 的{'开源' if b.get('open') else '闭源'}模型（{G.region_name(b.get('region'))}）。</li>")

    # 选型建议
    advice = []
    if elo_win is a:
        strong, weak = an, bn
    else:
        strong, weak = bn, an
    if price_win is not None and price_win is not elo_win:
        advice.append(f"追求效果优先选 <b>{esc(strong)}</b>（Elo 更高）；成本敏感、调用量大选 <b>{esc(price_win['name'])}</b>（更便宜）。")
    elif elo_win is not None and price_win is elo_win:
        advice.append(f"<b>{esc(elo_win['name'])}</b> 在能力与价格上都占优，是更省心的选择。")
    else:
        advice.append(f"价格数据不足，建议先按能力选 <b>{esc(strong)}</b>，再结合官网实价评估。")
    if a.get("open") != b.get("open"):
        op = a if a.get("open") else b
        advice.append(f"如需私有化部署或二次微调，看向开源侧 <b>{esc(op['name'])}</b>。")

    # ---- 参数并排表 ----
    def row(label, va, vb):
        return [f"<td>{label}</td>", f"<td>{va}</td>", f"<td>{vb}</td>"]

    def link_cell(m):
        return f'<a href="../models/{G.slug_of(m["id"])}.html">{esc(m["name"])}</a>'

    comp_rows = [
        row("厂商", esc(pa), esc(pb)),
        row("开源 / 闭源", G.badge_open(a), G.badge_open(b)),
        row("属地", f"{G.region_name(a.get('region'))}", f"{G.region_name(b.get('region'))}"),
        row("竞技场 Elo（全榜排名）",
            f"{fmt_num(elo_a)}{G.est_mark(a, 'elo')}（第 {rank_a or '—'} 名）",
            f"{fmt_num(elo_b)}{G.est_mark(b, 'elo')}（第 {rank_b or '—'} 名）"),
    ]
    missing_cell = "未收录，不参与比较"
    comp_rows.append(row("SuperCLUE 中文能力",
                         fmt_num(a.get("superclue")) if a.get("superclue") is not None else missing_cell,
                         fmt_num(b.get("superclue")) if b.get("superclue") is not None else missing_cell))
    comp_rows.append(row("综合能力分",
                         fmt_bench(a.get("bench")) if a.get("bench") is not None else missing_cell,
                         fmt_bench(b.get("bench")) if b.get("bench") is not None else missing_cell))
    comp_rows.append(row("输入价 / 百万 tokens", price_text(a, "priceIn"), price_text(b, "priceIn")))
    comp_rows.append(row("输出价 / 百万 tokens", price_text(a, "priceOut"), price_text(b, "priceOut")))
    if a.get("priceCacheHit") is not None or b.get("priceCacheHit") is not None:
        comp_rows.append(row("缓存命中价 / 百万 tokens", price_text(a, "priceCacheHit"), price_text(b, "priceCacheHit")))
    comp_rows.append(row("上下文窗口",
                         fmt_ctx(a.get("context")) if a.get("context") is not None else missing_cell,
                         fmt_ctx(b.get("context")) if b.get("context") is not None else missing_cell))
    if a.get("speed") is not None or b.get("speed") is not None:
        comp_rows.append(row("输出速度",
                             fmt_speed(a.get("speed")) if a.get("speed") is not None else "未收录",
                             fmt_speed(b.get("speed")) if b.get("speed") is not None else "未收录"))
    if a.get("release") or b.get("release"):
        comp_rows.append(row("发布时间", esc(a.get("release") or "未收录"), esc(b.get("release") or "未收录")))
    comp_rows.append(row("查看详情", link_cell(a), link_cell(b)))
    comp_table = table_html([("对比项", False), (an, False), (bn, False)], comp_rows)

    # ---- 成本测算 ----
    cost_html = ""
    if ina is not None and inb is not None and outa is not None and outb is not None:
        month_a = ina * 10 + outa * 2   # 每月 1000 万输入 + 200 万输出
        month_b = inb * 10 + outb * 2
        diff_pct = abs(month_a - month_b) / max(month_a, month_b) * 100 if max(month_a, month_b) else 0
        cheap_name = an if month_a <= month_b else bn
        rows = [
            [f"<td>每 100 万输入 tokens</td>", f'<td class="num">¥{ina:.2f}</td>', f'<td class="num">¥{inb:.2f}</td>'],
            [f"<td>每 100 万输出 tokens</td>", f'<td class="num">¥{outa:.2f}</td>', f'<td class="num">¥{outb:.2f}</td>'],
            [f"<td>月成本示例：1000 万输入 + 200 万输出</td>", f'<td class="num">¥{month_a:,.2f}</td>', f'<td class="num">¥{month_b:,.2f}</td>'],
        ]
        cost_html = f"""  <section class="card">
    <h2>成本测算（按 {esc(an)} vs {esc(bn)}）</h2>
    <p class="sub">海外模型按 $1≈¥{G.USD_CNY:g} 折算为人民币参考；实际费用以官方现价与缓存命中情况为准。</p>
    {table_html([("用量口径", False), (an, True), (bn, True)], rows)}
    <p class="dim-note">按该示例用量，<b>{esc(cheap_name)}</b> 月成本更低，两者相差约 {diff_pct:.0f}%。</p>
  </section>
"""

    # ---- FAQ ----
    faq = []
    q1 = f"{an} 和 {bn} 哪个更强？"
    a1 = (f"按 LMArena 竞技场 Elo，{elo_win['name']} 更高（{fmt_num(elo_a)} vs {fmt_num(elo_b)}，相差 {fmt_num(elo_diff)} 分）。"
          + ("分差在 25 分以内，属于噪声区间，实际体验接近。" if elo_diff <= 25 else "分差超过 25 分，有一定区分度。"))
    if a.get("superclue") is not None and b.get("superclue") is not None:
        a1 += f"中文测评（SuperCLUE）方面，{an} {fmt_num(a['superclue'])} 分，{bn} {fmt_num(b['superclue'])} 分。"
    faq.append((q1, a1))

    q2 = f"{an} 和 {bn} 的 API 价格差多少？"
    if ina is not None or outa is not None or inb is not None or outb is not None:
        a2 = (f"截至 {G.price_date_text()}，{an} 输入 {price_text(a, 'priceIn')}、输出 {price_text(a, 'priceOut')}；"
              f"{bn} 输入 {price_text(b, 'priceIn')}、输出 {price_text(b, 'priceOut')}。")
        if price_win:
            a2 += f"输出价口径下，{price_win['name']} 更便宜。"
        a2 += "两款价格均以厂商官网现价为准，未收录的字段不代表免费。"
    else:
        a2 = (f"本站目前均未收录 {an} 与 {bn} 的官方 API 定价，不代表免费——可能是未公开报价或需按量询价，"
              f"请前往官网确认；已收录定价的模型见 API 价格表。")
    faq.append((q2, a2))

    q3 = f"{an} 和 {bn} 的上下文窗口分别是多少？"
    if a.get("context") is not None or b.get("context") is not None:
        a3 = (f"{an} 最大上下文为 " + (f"{fmt_ctx(a['context'])} tokens" if a.get("context") is not None else "未收录") +
              f"；{bn} 为 " + (f"{fmt_ctx(b['context'])} tokens" if b.get("context") is not None else "未收录") +
              "。上下文越长，一次能处理的文档越多，但输入成本会随 token 数线性上升。")
    else:
        a3 = f"本站本期均未收录 {an} 与 {bn} 的上下文窗口数据，建议以两家官方文档为准。"
    faq.append((q3, a3))

    faq.append((f"{an} 与 {bn} 分别是什么模型，开源吗？",
                f"{an} 由 {pa} 提供，属于{'开源' if a.get('open') else '闭源'}模型；{bn} 由 {pb} 提供，"
                f"属于{'开源' if b.get('open') else '闭源'}模型。两款模型的分项参数与同厂商模型见各自详情页："
                f"<a href=\"../models/{G.slug_of(a['id'])}.html\">{esc(an)}</a>、<a href=\"../models/{G.slug_of(b['id'])}.html\">{esc(bn)}</a>。"))

    faq.append((f"{an} 和 {bn} 怎么选？", esc("".join(x.replace("<b>", "").replace("</b>", "") for x in advice))))

    # ---- 相关对比 / 专题 ----
    rel_pairs = [p for p in all_pairs if p["slug"] != slug and (p["a"]["id"] in (a["id"], b["id"]) or p["b"]["id"] in (a["id"], b["id"]))][:6]
    pair_links = [(p["label"], f"{p['slug']}.html") for p in rel_pairs]
    prov_links = []
    for pn in (pa, pb):
        pr = prov_map.get(pn)
        if pr:
            prov_links.append((f"{pn} 全部模型（{len(pr['models'])} 款）", f"../providers/{pr['slug']}.html"))
    scene_links = [(s["short"], f"../best/{s['slug']}.html") for s in MX.SCENES][:8]

    ld_web = {
        "@context": "https://schema.org", "@type": "WebPage",
        "name": f"{an} vs {bn}", "url": url, "description": desc,
        "about": [
            {"@type": "SoftwareApplication", "name": an, "url": f"{SITE}/models/{G.slug_of(a['id'])}.html"},
            {"@type": "SoftwareApplication", "name": bn, "url": f"{SITE}/models/{G.slug_of(b['id'])}.html"},
        ],
    }
    ld_all = [
        crumbs_ld([("首页", ""), ("模型对比", "compare.html"), (f"{an} vs {bn}", f"compare/{slug}.html")]),
        ld_web, faq_ld(faq),
    ]

    chips = []
    if both_elo:
        chips.append(f'<span class="chip">Elo <b>{fmt_num(elo_a)} vs {fmt_num(elo_b)}</b></span>')
    if has_price and (outa is not None or outb is not None):
        chips.append(f'<span class="chip">输出价 <b>{price_text(a, "priceOut", False)} vs {price_text(b, "priceOut", False)}</b></span>')
    if both_ctx:
        chips.append(f'<span class="chip">上下文 <b>{fmt_ctx(a.get("context"))} vs {fmt_ctx(b.get("context"))}</b></span>')
    chips.append(f'<span class="chip">数据快照 <b>{esc(G.META.get("updated", ""))}</b></span>')

    basis_bits = []
    if both_elo:
        basis_bits.append("LMArena Elo")
    if both_sc:
        basis_bits.append("SuperCLUE 中文测评")
    if has_price:
        basis_bits.append("官方定价")
    hero_basis = "、".join(basis_bits) if basis_bits else "公开参数"
    hero_offer = "参数对照、成本测算与选型建议" if has_price else "参数对照与选型建议"

    crumbs_items = [("首页", "../"), ("模型对比", "../compare.html"), (f"{an} vs {bn}", None)]

    body = f"""{crumbs_html(crumbs_items)}

  <section class="hero">
    <h1>{esc(an)} vs {esc(bn)}：{esc(title_tail)}</h1>
    <div class="hero-meta">{''.join(chips)}</div>
    <p class="m-desc">{esc(an)} 与 {esc(bn)} 的横向对比：基于 {esc(hero_basis)}，给出{esc(hero_offer)}。</p>
    <div class="hero-actions">
      <a class="act-btn act-btn-lg" href="../models/{G.slug_of(a['id'])}.html">{esc(an)} 详情</a>
      <a class="act-btn act-btn-lg" href="../models/{G.slug_of(b['id'])}.html">{esc(bn)} 详情</a>
      <a class="act-btn act-btn-lg" href="../compare.html?m={esc(a['id'])}">加入对比工具</a>
    </div>
  </section>

  <section class="card">
    <h2>结论速览</h2>
    <ul class="text-block note-list">{''.join(verdict)}</ul>
    <p class="dim-note"><b>选型建议：</b>{''.join(advice)}</p>
  </section>

  <section class="card">
    <h2>参数并排对比</h2>
    <p class="sub">数据快照 {esc(G.META.get("updated", ""))} · {price_note_short()} 标注 <span class="est-mark">*</span> 为估算值 · 标注「{missing_cell}」的字段表示本期未收录，不参与该指标的比较</p>
    {comp_table}
  </section>

{cost_html}
  <section class="card">
    <h2>常见问题：{esc(an)} vs {esc(bn)}</h2>
    <div class="faq-list">{faq_html(faq)}</div>
  </section>

  <section class="card">
    <h2>相关对比与专题</h2>
    {topic_groups([("相关对比", pair_links), ("厂商专题", prov_links), ("场景榜单", scene_links)])}
  </section>

  <section class="card">
    <h2>数据说明</h2>
    <ul class="text-block note-list">
      <li><b>竞技场 Elo</b>：来自 LMArena 人类盲测投票公开快照，分数越高代表真实用户偏好越强；分差 25 分以内通常属噪声区间。</li>
      <li><b>API 价格</b>：{esc(G.price_note())}</li>
      <li><b>成本测算</b>：仅作量级参考，实际账单受缓存命中、批处理折扣、阶梯定价影响。</li>
    </ul>
    <p class="disclaimer"><b>免责声明：</b>本页面为第三方聚合展示，非官方发布，与 {esc(pa)}、{esc(pb)}、LMArena、SuperCLUE 无隶属关系。所有数据仅供选型参考，正式决策请以官方发布为准。完整口径见<a href="../about.html">数据说明</a>。</p>
  </section>"""

    return page_shell(title=title, desc=desc, url=url, body=body, ld_all=ld_all,
                      keywords=f"{an}, {bn},模型对比" + (",API价格" if has_price else "") + (",Elo" if both_elo else "") + (",上下文" if both_ctx else "") + f",{pa},{pb}",
                      og_alt=f"{an} vs {bn}")


# ----------------------------------------------------------------------------
# 3) 场景榜单页
# ----------------------------------------------------------------------------

def _scene_cheapest():
    ms = [m for m in G.MODELS if m.get("priceOut") is not None or m.get("priceIn") is not None]
    ms.sort(key=lambda m: (
        G.price_to_cny(m, "priceOut") if m.get("priceOut") is not None else 1e18,
        G.price_to_cny(m, "priceIn") if m.get("priceIn") is not None else 1e18,
        -MX.elo_of(m), m["id"]))
    rows = []
    for i, m in enumerate(ms):
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{p_disp(m, "priceIn")}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{fmt_num(m.get("superclue")) if m.get("superclue") is not None else "—"}</td>',
            f'<td>{G.badge_open(m)}</td>',
        ])
    cols = [("#", True), ("模型", False), ("输入价/M（折合¥）", True), ("输出价/M（折合¥）", True),
            ("Elo", True), ("SuperCLUE", True), ("开源", False)]
    free = [m for m in ms if m.get("priceIn") == 0 or m.get("priceOut") == 0]
    cheapest_paid = next((m for m in ms if (G.price_to_cny(m, "priceOut") or 0) > 0), None)
    faq = []
    top = ms[0]
    faq.append((f"目前最便宜的大模型 API 是哪个？",
                f"榜单按统一折算为人民币后的输出价从低到高排序（美元按 $1≈¥{G.USD_CNY:g} 折算），"
                f"第一是 {top['name']}（{price_text(top, 'priceOut')}"
                + (f"，官方标注{price_text(top, 'priceIn')}" if top.get("priceIn") == 0 else "") + "）。"
                + (f"其余有公开定价的模型中，折算输出价最低的付费模型是 {cheapest_paid['name']}（{price_text(cheapest_paid, 'priceOut')}）。" if cheapest_paid else "")
                + f"价格核验于 {G.price_date_text()}，恢复收费请以官网现价为准。"))
    faq.append((f"为什么榜上只有 {len(ms)} 款模型？",
                f"本站共收录 {len(G.MODELS)} 个大模型，其中只有 {len(ms)} 款有可核验的官方公开定价；其余未公开报价或需按量询价，"
                f"未收录不代表免费。"))
    hi = max(ms, key=lambda m: MX.elo_of(m))
    faq.append(("便宜的模型能力会不会很差？",
                f"不一定。这份榜单按价格排序，同时给出 Elo 供参考：其中 Elo 最高的是 {hi['name']}（{fmt_num(hi.get('elo'))} 分，"
                f"输出 {price_text(hi, 'priceOut')}）。低价模型里也有能力不错的选项，建议结合 <a href=\"../rank.html\">完整排行榜</a> 判断。"))
    return {
        "slug": "cheapest",
        "title": f"最便宜的大模型 API 排行榜（{G.ym_text()}）：{len(ms)} 款低价模型输入输出价格对比 | MaaS Rank",
        "desc": f"按统一折算人民币后的输出价（$1≈¥{G.USD_CNY:g}）从低到高盘点 {len(ms)} 款有公开定价的大模型 API：折合人民币价格、括号内官方原币种报价、Elo 与中文能力一表对比，附最低价与性价比解读。",
        "h1": "最便宜的大模型 API 排行",
        "chips": [f'<span class="chip">有公开定价 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">最低输出价 <b>{price_text(top, "priceOut", False)}</b></span>',
                  f'<span class="chip">排序口径 <b>折合¥（$1≈¥{G.USD_CNY:g}）</b></span>',
                  f'<span class="chip">价格核验 <b>{esc(G.price_date_text())}</b></span>'],
        "intro": f"按每百万输出 tokens 的「折合人民币价格」从低到高排序（美元报价按 $1≈¥{G.USD_CNY:g} 折算），汇总 {len(ms)} 款有官方公开定价的大模型 API；"
                 f"表中价格统一以折合人民币（¥/百万 tokens）展示，括号内为官方原币种报价（海外及小米、MiniMax、阶跃星辰等部分国内厂商官网以美元计价），避免不同币种直接比较造成误读。价格为 {G.price_date_text()} 核验口径。"
                 f"同一模型的量化/精度部署版本（如 Nvfp4、Bf16）若评测与计费一致，已合并到基础型号避免重复计数，原地址自动跳转；评测分数不同的精度版本仍单独列出。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"最低价：{top['name']}（{price_text(top, 'priceOut')}）",
                  f"Elo 最高的低价选项：{hi['name']}（Elo {fmt_num(hi.get('elo'))}，输出 {price_text(hi, 'priceOut')}）"],
    }


def _scene_chinese():
    ms = sorted([m for m in G.MODELS if m.get("superclue") is not None],
                key=lambda m: (-m["superclue"], -MX.elo_of(m), m["id"]))
    rows = []
    for i, m in enumerate(ms):
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{fmt_num(m.get("superclue"))}</td>',
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{p_disp(m, "priceIn")}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
            f'<td>{G.badge_open(m)}</td>',
        ])
    cols = [("#", True), ("模型", False), ("SuperCLUE", True), ("Elo", True),
            ("输入价/M（折合¥）", True), ("输出价/M（折合¥）", True), ("开源", False)]
    top = ms[0]
    faq = [
        (f"中文能力最强的大模型是哪个？",
         f"按 SuperCLUE 智能指数（{G.ym_text()} 口径），本期第一是 {top['name']}（{fmt_num(top['superclue'])} 分，{MX.canon_provider(top.get('provider'))}），"
         f"竞技场 Elo {fmt_num(top.get('elo'))}。榜单仅包含本期参加 SuperCLUE 测评的 {len(ms)} 款模型，海外模型多为参考值。"),
        ("为什么榜上只有这么少模型？",
         f"SuperCLUE 本期公布智能指数的模型共 {len(ms)} 款，本站收录 {len(G.MODELS)} 款模型中其余模型本期未参加该测评，"
         f"因此不参与该列排序；未收录不等于中文能力为零。"),
        ("SuperCLUE 分数怎么理解？",
         "SuperCLUE 是中文通用大模型综合测评（数理推理、科学推理、智能体编程、指令遵循、幻觉控制、任务规划等维度），满分 100，分数越高越好；"
         f"{(G.META.get('basisChange') or {}).get('note') or '口径以官方发布为准'}。"),
    ]
    return {
        "slug": "chinese",
        "title": f"中文能力最强的大模型排行（{G.ym_text()}）：SuperCLUE 智能指数 Top {len(ms)} | MaaS Rank",
        "desc": f"按 SuperCLUE 智能指数排序的中文能力大模型排行榜，收录 {len(ms)} 款测评模型，附 Elo、API 价格与开源情况对比，适合中文场景选型与国产模型评估。",
        "h1": "中文能力最强的大模型排行",
        "chips": [f'<span class="chip">测评模型 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">第一名 <b>{esc(top["name"])}</b></span>',
                  f'<span class="chip">数据期 <b>{esc(G.ym_text())}</b></span>'],
        "intro": f"按 SuperCLUE 智能指数从高到低排序，仅统计本期参加测评的 {len(ms)} 款模型；SuperCLUE 侧重中文场景，可作为中文业务选型参考。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"第一：{top['name']}（{fmt_num(top['superclue'])} 分）",
                  f"头部综合：{ms[1]['name']}（{fmt_num(ms[1]['superclue'])} 分）" if len(ms) > 1 else ""],
    }


def _scene_coding():
    ms = sorted([m for m in G.MODELS if (m.get("dims") or {}).get("coding") is not None],
                key=lambda m: (-m["dims"]["coding"], -MX.elo_of(m), m["id"]))
    rows = []
    for i, m in enumerate(ms):
        d = m.get("dims") or {}
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{float(d.get("coding")):.2f}</td>',
            f'<td class="num">{fmt_num(m.get("superclue")) if m.get("superclue") is not None else "—"}</td>',
            f'<td class="num">{fmt_num(d.get("ifollow")) if d.get("ifollow") is not None else "—"}</td>',
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
        ])
    cols = [("#", True), ("模型", False), ("智能体编程", True), ("SuperCLUE 总分", True),
            ("指令遵循", True), ("Elo", True), ("输出价/M（折合¥）", True)]
    top = ms[0]
    faq = [
        ("编程能力最强的大模型是哪个？",
         f"按 SuperCLUE 智能体编程子项得分，本期第一是 {top['name']}（{float(top['dims']['coding']):.2f} 分）；"
         f"该榜共 {len(ms)} 款模型有编程子项评分，评测侧重代码生成与智能体任务规划。"),
        ("为什么只有十几款模型有编程评分？",
         f"SuperCLUE 六维子项只公布了 {len(ms)} 款模型的细分评分，其余模型没有该数据，因此不参与本榜排序。"),
        ("编程场景还需要看什么指标？",
         "除了编程子项分，还要看上下文窗口（仓库级代码补全）、指令遵循、输出价格；长上下文模型可参考 <a href=\"long-context.html\">长上下文大模型排行</a>。"),
    ]
    return {
        "slug": "coding",
        "title": f"编程能力最强的大模型排行（{G.ym_text()}）：SuperCLUE 智能体编程 Top {len(ms)} | MaaS Rank",
        "desc": f"按 SuperCLUE 智能体编程子项排序的编程大模型排行榜，{len(ms)} 款模型附指令遵循、Elo、输出价对比，适合代码补全与 Agent 开发选型。",
        "h1": "编程能力最强的大模型排行",
        "chips": [f'<span class="chip">有编程评分 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">第一名 <b>{esc(top["name"])}</b></span>',
                  f'<span class="chip">口径 <b>SuperCLUE 子项</b></span>'],
        "intro": f"按 SuperCLUE「智能体编程」子项得分从高到低排序，共 {len(ms)} 款模型有细分评分；同时给出指令遵循、Elo 与输出价，方便代码助手 / Agent 场景选型。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"编程第一：{top['name']}（{float(top['dims']['coding']):.2f} 分）",
                  f"第二名：{ms[1]['name']}（{float(ms[1]['dims']['coding']):.2f} 分）" if len(ms) > 1 else ""],
    }


def _scene_long_context():
    ms = sorted([m for m in G.MODELS if (m.get("context") or 0) >= 200000],
                key=lambda m: (-(m.get("context") or 0), -MX.elo_of(m), m["id"]))
    rows = []
    for i, m in enumerate(ms):
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{fmt_ctx(m.get("context"))}</td>',
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{p_disp(m, "priceIn")}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
            f'<td>{G.badge_open(m)}</td>',
        ])
    cols = [("#", True), ("模型", False), ("上下文窗口", True), ("Elo", True),
            ("输入价/M（折合¥）", True), ("输出价/M（折合¥）", True), ("开源", False)]
    top = ms[0]
    million = [m for m in ms if (m.get("context") or 0) >= 1000000]
    faq = [
        ("哪些大模型支持超长上下文？",
         f"本站收录的模型里，上下文窗口 ≥ 200K tokens 的有 {len(ms)} 款，其中 ≥ 1M tokens 的有 {len(million)} 款；"
         f"窗口最大的是 {top['name']}（{fmt_ctx(top.get('context'))} tokens，Elo {fmt_num(top.get('elo'))}）。"),
        ("长上下文模型一定好吗？",
         "不一定。长上下文意味着单次能塞进更多文档与对话历史，但输入 token 数上升会直接推高成本，且部分模型在超长上下文下的有效利用率低于标称值，"
         "建议结合实际文档长度与价格选择。"),
        ("上下文数据为什么只收录了一部分模型？",
         f"上下文窗口取自厂商公开资料，本期完成核验的模型只有 {sum(1 for m in G.MODELS if m.get('context') is not None)} 款，"
         f"其余显示为「—」不代表不支持长上下文。"),
    ]
    return {
        "slug": "long-context",
        "title": f"长上下文大模型排行榜（{G.ym_text()}）：{len(ms)} 款 ≥200K tokens 模型对比 | MaaS Rank",
        "desc": f"盘点上下文窗口 ≥ 200K tokens 的大模型，共 {len(ms)} 款（含 {len(million)} 款 1M 上下文），附 Elo、API 价格与开源情况，适合长文档、代码库与多轮对话场景选型。",
        "h1": "长上下文大模型排行（≥200K tokens）",
        "chips": [f'<span class="chip">≥200K 模型 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">≥1M 模型 <b>{len(million)} 款</b></span>',
                  f'<span class="chip">最大窗口 <b>{fmt_ctx(top.get("context"))}</b></span>'],
        "intro": f"按上下文窗口从大到小排列，收录窗口 ≥ 200K tokens 的 {len(ms)} 款大模型，适合长文档分析、代码仓库级理解与多轮长对话场景。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"窗口最大：{top['name']}（{fmt_ctx(top.get('context'))} tokens）"] +
                 ([f"≥1M 窗口还有 {len(million) - 1} 款：如 {million[1]['name']}" if len(million) > 1 else ""]),
    }


VALUE_MIN_ELO = 1400  # 性价比榜的能力门槛：低于此分数的模型价格再低也不进入榜单，避免「极低价低能」霸榜


def _scene_value():
    """性价比榜：每 1 元输出价对应的 Elo（Elo ÷ 折合输出价，单位：分/元）。"""
    def out_cny(m):
        return G.price_to_cny(m, "priceOut")

    def ratio(m):
        c = out_cny(m)
        if not c or c <= 0 or not m.get("elo"):
            return None
        return m["elo"] / c

    ms = [m for m in G.MODELS
          if m.get("priceOut") is not None and (m.get("elo") or 0) >= VALUE_MIN_ELO and ratio(m) is not None]
    ms.sort(key=lambda m: (-ratio(m), -MX.elo_of(m), m["id"]))
    rows = []
    for i, m in enumerate(ms):
        r = ratio(m)
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
            f'<td class="num">{r:.0f}</td>',
            f'<td class="num">{fmt_num(m.get("superclue")) if m.get("superclue") is not None else "—"}</td>',
            f'<td>{G.badge_open(m)}</td>',
        ])
    cols = [("#", True), ("模型", False), ("Elo", True), ("输出价/M（折合¥）", True),
            ("每元 Elo（分/元）", True), ("SuperCLUE", True), ("开源", False)]
    top = ms[0]
    # 高能力段（Elo ≥ 1470）里的性价比第一
    hi_val = next((m for m in ms if (m.get("elo") or 0) >= 1470), None)
    faq = [
        ("性价比最高的大模型是哪个？",
         f"按「Elo ÷ 折合输出价」计算，每花 1 元（每百万输出 tokens）能换到的能力分最高的是 {top['name']}"
         f"（Elo {fmt_num(top.get('elo'))}，输出价 {price_text(top, 'priceOut')}，约 {ratio(top):.0f} 分/元）。"
         + (f"如果把门槛提到 Elo ≥ 1470，性价比最高的是 {hi_val['name']}（约 {ratio(hi_val):.0f} 分/元）。" if hi_val else "")),
        ("这个性价比是怎么算的？",
         f"口径为 Elo ÷ 输出价（输出价按 $1≈¥{G.USD_CNY:g} 折算为每百万 tokens 的人民币价格）。"
         "选输出价而不是输入价，是因为输出 token 单价通常是输入价的 3–5 倍，对账单影响更大；"
         "同时只统计 Elo ≥ 1400 的模型，避免极低价但能力不足的模型靠分母小而霸榜。"),
        ("性价比高就一定划算吗？",
         "不一定。Elo 只反映对话偏好的综合分，不区分具体场景（编程、数学、长文本），也不计入上下文长度、输出速度、限流与稳定性。"
         "建议先用本榜筛出候选，再对照 <a href=\"../rank.html\">完整排行榜</a> 与 <a href=\"../pricing.html\">价格表</a>，并用真实业务数据做小规模实测。"),
    ]
    return {
        "slug": "value",
        "keywords": "大模型性价比,大模型性价比排行,最划算的大模型API,大模型API价格,Elo",
        "title": f"大模型性价比排行榜（{G.ym_text()}）：{len(ms)} 款模型每元能力对比 | MaaS Rank",
        "desc": f"按「Elo ÷ 折合输出价」衡量每花 1 元能买到的模型能力，筛选 Elo ≥ {VALUE_MIN_ELO} 的 {len(ms)} 款有公开定价的模型，"
                f"附输出价、SuperCLUE 与开源情况，帮助成本敏感场景做初筛。",
        "h1": "大模型性价比排行榜（每元能力）",
        "chips": [f'<span class="chip">上榜模型 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">能力门槛 <b>Elo ≥ {VALUE_MIN_ELO}</b></span>',
                  f'<span class="chip">性价比第一 <b>{esc(top["name"])}</b></span>'],
        "intro": f"用「Elo ÷ 输出价（折合人民币）」衡量每 1 元能买到的能力：数值越高，同样的钱买到的综合能力越强。"
                 f"榜单只纳入 Elo ≥ {VALUE_MIN_ELO} 且有公开输出价（> 0）的 {len(ms)} 款模型；输出价统一按每百万 tokens 折算为人民币，括号内保留官方原币种报价。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"性价比第一：{top['name']}（Elo {fmt_num(top.get('elo'))}，输出 {price_text(top, 'priceOut')}，约 {ratio(top):.0f} 分/元）",
                  (f"高能力段（Elo ≥ 1470）性价比第一：{hi_val['name']}（约 {ratio(hi_val):.0f} 分/元）" if hi_val else "")],
    }


def _precise_num(x):
    """自适应小数位：缓存价常见 $0.0028 级别，固定两位会变成 $0.00。"""
    if x < 0.01:
        t = f"{x:.4f}"
    elif x < 0.1:
        t = f"{x:.3f}"
    else:
        t = f"{x:.2f}"
    return t.rstrip("0").rstrip(".") if "." in t else t


def _cache_p_disp(m, field):
    """缓存价列专用价格展示（口径与 p_disp 一致，仅提高小数精度）。"""
    v = m.get(field)
    if v is None:
        return '<span class="price-missing" title="未收录官方定价：可能未公开报价或需按量询价，不代表免费">未收录</span>'
    if v == 0:
        return '<span class="price-free">限时免费</span>'
    if m.get("priceCurrency") == "CNY":
        return f"¥{_precise_num(float(v))}"
    cny = float(v) * G.USD_CNY
    return f'¥{_precise_num(cny)}<span class="price-orig"> (${_precise_num(float(v))})</span>'


def _cache_price_text(m, field, with_unit=True):
    """缓存价自然语言（用于 picks / FAQ）。"""
    v = m.get(field)
    unit = "/百万 tokens" if with_unit else ""
    if v is None:
        return "未收录"
    if v == 0:
        return "限时免费"
    if m.get("priceCurrency") == "CNY":
        return f"¥{_precise_num(float(v))}{unit}"
    return f"¥{_precise_num(float(v) * G.USD_CNY)}（${_precise_num(float(v))}）{unit}"


def _scene_cache_price():
    """缓存命中价格榜：Prompt Caching 命中时的输入单价与折扣。"""
    def hit_cny(m):
        return G.price_to_cny(m, "priceCacheHit")

    def disc(m):
        cin, hit = G.price_to_cny(m, "priceIn"), hit_cny(m)
        if not cin or cin <= 0 or hit is None:
            return None
        return hit / cin

    ms = [m for m in G.MODELS if m.get("priceCacheHit") is not None and m.get("priceIn") is not None]
    ms.sort(key=lambda m: (hit_cny(m) if hit_cny(m) is not None else 1e18, -MX.elo_of(m), m["id"]))
    rows = []
    for i, m in enumerate(ms):
        d = disc(m)
        if d is None:
            d_txt = "—"
        elif d == 0:
            d_txt = "免费"
        else:
            d_txt = f"{d * 100:.1f}%"
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{_cache_p_disp(m, "priceIn")}</td>',
            f'<td class="num">{_cache_p_disp(m, "priceCacheHit")}</td>',
            f'<td class="num">{d_txt}</td>',
            f'<td class="num">{_cache_p_disp(m, "priceOut")}</td>',
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
        ])
    cols = [("#", True), ("模型", False), ("输入价/M（折合¥）", True), ("缓存命中价/M（折合¥）", True),
            ("缓存价/输入价", True), ("输出价/M（折合¥）", True), ("Elo", True)]
    top = ms[0]
    paid = [m for m in ms if disc(m) and disc(m) > 0]
    best_disc = min(paid, key=lambda m: (disc(m), m["id"])) if paid else None
    faq = [
        ("什么是缓存命中价（Prompt Caching）？",
         "把重复的上下文（系统提示词、长文档、代码库、多轮对话历史）缓存起来，后续请求命中缓存时，这部分输入按「缓存命中价」计费，"
         "通常远低于正常输入价。不同厂商叫法不同：OpenAI 叫 Prompt Caching，Anthropic 叫 Prompt Cache，Gemini 叫 Context Caching，"
         "DeepSeek 用自动硬盘缓存；具体规则（是否自动、有效期、是否收写入费）以各厂商官方文档为准。"),
        ("哪些大模型支持缓存计费？",
         f"本站收录的 {len(G.MODELS)} 款模型中，有 {len(ms)} 款可核验到公开的缓存命中价，本页按折合人民币的缓存命中价从低到高排列；"
         "其余模型未公开缓存价或未收录，不代表不支持，请以官网为准。"),
        ("缓存命中能省多少钱？",
         (f"按本站收录的数据，缓存折扣最低的是 {best_disc['name']}：缓存命中价 {_cache_price_text(best_disc, 'priceCacheHit')}，"
          f"仅为正常输入价 {_cache_price_text(best_disc, 'priceIn')} 的 {disc(best_disc) * 100:.1f}%，相当于这部分输入省下 {(1 - disc(best_disc)) * 100:.0f}%。"
          if best_disc else "")
         + " 上下文越长、重复前缀越多，节省越明显；可以用 <a href=\"../cost.html\">成本计算器</a> 按自己的缓存命中率估算月账单。"),
        ("用缓存要注意什么？",
         "① 只有前缀完全一致的内容才可能命中，请求头、系统提示词的细微改动都会导致失效；② 缓存有有效期（常见数分钟到数小时），过期需重新写入；"
         "③ 部分厂商对写入缓存额外收费，需要结合命中率与写入频率综合计算；④ 缓存命中价通常只作用于输入侧，输出价不变。"),
    ]
    return {
        "slug": "cache-price",
        "keywords": "大模型缓存命中价格,Prompt Caching,上下文缓存价格,缓存命中折扣,大模型API价格",
        "title": f"大模型缓存命中价格对比（{G.ym_text()}）：{len(ms)} 款 Prompt Caching 价格 | MaaS Rank",
        "desc": f"对比 {len(ms)} 款大模型 API 的缓存命中价（Prompt Caching）：按折合人民币缓存价从低到高排列，附输入价、缓存折扣、"
                f"输出价与 Elo，适合长上下文、固定系统提示词与多轮对话等可复用前缀场景降本。",
        "h1": "大模型缓存命中价格对比（Prompt Caching）",
        "chips": [f'<span class="chip">有缓存价 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">最低缓存价 <b>{_cache_price_text(top, "priceCacheHit", False)}</b></span>',
                  (f'<span class="chip">最低折扣 <b>{disc(best_disc) * 100:.1f}%</b></span>' if best_disc else "")],
        "intro": f"按每百万 tokens 的缓存命中价（折合人民币，$1≈¥{G.USD_CNY:g}）从低到高排序，收录 {len(ms)} 款可核验到公开缓存价的模型；"
                 f"表格同时给出正常输入价、缓存价/输入价的折扣比例、输出价与 Elo，方便评估长上下文、RAG 与 Agent 多轮调用场景的降本空间。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"缓存价最低：{top['name']}（缓存 {_cache_price_text(top, 'priceCacheHit')}，输入 {_cache_price_text(top, 'priceIn')}）",
                  (f"折扣最低：{best_disc['name']}（缓存价仅为输入价的 {disc(best_disc) * 100:.1f}%）" if best_disc else "")],
    }


# SuperCLUE 细分维度：key -> (显示名, 说明, 榜单标题)
DIM_DEFS = [
    ("math", "数学推理", "解题、证明与逻辑推导能力"),
    ("hallu", "幻觉控制", "减少事实性错误与胡编的能力"),
    ("ifollow", "精确指令遵循", "按格式与约束稳定执行的能力"),
    ("longctx", "长文本理解", "长上下文下的信息抽取与归纳"),
    ("coding", "智能体编程", "代码生成与 Agent 编程（完整榜见编程能力榜）"),
]


def _scene_dimensions():
    """细分能力榜：SuperCLUE 五个子维度分别取 Top 10。"""
    ms = [m for m in G.MODELS if m.get("dims")]
    sections, picks = [], []
    for key, label, note in DIM_DEFS:
        ranked = sorted([m for m in ms if (m.get("dims") or {}).get(key) is not None],
                        key=lambda m: (-m["dims"][key], -MX.elo_of(m), m["id"]))
        top10 = ranked[:10]
        rows = []
        for i, m in enumerate(top10):
            d = m.get("dims") or {}
            rows.append([
                f'<td class="num">{i + 1}</td>', model_cell(m),
                f'<td class="num">{float(d[key]):.2f}</td>',
                f'<td class="num">{fmt_num(m.get("superclue")) if m.get("superclue") is not None else "—"}</td>',
                f'<td class="num">{fmt_num(m.get("elo"))}</td>',
                f'<td class="num">{p_disp(m, "priceOut")}</td>',
            ])
        cols = [("#", True), ("模型", False), (label, True), ("SuperCLUE 总分", True),
                ("Elo", True), ("输出价/M（折合¥）", True)]
        hint = (f"<p class=\"sub\">按 SuperCLUE「{label}」子项得分从高到低排列，取前 {len(top10)} 款（共 {len(ranked)} 款有该维度评分）；"
                f"{note}。</p>")
        if key == "coding":
            hint += "<p class=\"sub\">编程子项完整榜单（含指令遵循与输出价）见 <a href=\"coding.html\">编程能力最强的大模型排行</a>。</p>"
        sections.append({"h2": f"{label} Top {len(top10)}", "columns": cols, "rows": rows, "hint": hint})
        if top10:
            picks.append(f"{label}第一：{top10[0]['name']}（{float(top10[0]['dims'][key]):.2f} 分）")
    first_top = max(ms, key=lambda m: m.get("superclue") or 0) if ms else None
    faq = [
        ("这些细分能力分数来自哪里？",
         f"来自 SuperCLUE 中文大模型综合测评的子维度评分（满分 100），本期公布子项评分的模型共 {len(ms)} 款；"
         "每个维度只在该维度有评分的模型内排名，未收录不等于能力为零。"),
        ("数学推理最强的大模型是哪个？",
         next((p.replace("第一：", "是 ") + "（SuperCLUE 数学推理子项）。" for p in picks if p.startswith("数学推理第一")), "本期暂无数学推理评分。")),
        ("为什么只有十几款模型有细分评分？",
         f"SuperCLUE 每期只公布部分模型的六维子项得分，本期覆盖 {len(ms)} 款；其中文综合分（SuperCLUE 智能指数）可参考"
         " <a href=\"chinese.html\">中文能力榜</a>，海外模型多为参考值。"),
        ("细分能力分和 Elo 冲突时信哪个？",
         "两者口径不同：Elo 来自 LMArena 全球用户盲测偏好，偏综合对话体验；SuperCLUE 子维度是标准化中文测评，偏特定任务能力。"
         "选型时建议「先按场景维度筛候选，再用 Elo 与 <a href=\"../rank.html\">完整排行榜</a> 确认整体体验」。"),
    ]
    return {
        "slug": "dimensions",
        "keywords": "大模型细分能力榜,数学推理排行,幻觉控制排行,指令遵循排行,长文本能力,SuperCLUE",
        "title": f"大模型细分能力榜（{G.ym_text()}）：数学/幻觉/指令遵循 Top {len(ms)} | MaaS Rank",
        "desc": f"按 SuperCLUE 五个子维度分别排名：数学推理、幻觉控制、精确指令遵循、长文本理解、智能体编程，汇总 {len(ms)} 款有细分评分的模型，"
                f"附 Elo、输出价与中文综合分，覆盖各能力维度的选型需求。",
        "h1": "大模型细分能力排行榜（数学 / 幻觉控制 / 指令遵循 / 长文本 / 编程）",
        "chips": [f'<span class="chip">有细分评分 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">维度 <b>{len(DIM_DEFS)} 个</b></span>',
                  f'<span class="chip">中文综合第一 <b>{esc(first_top["name"]) if first_top else "—"}</b></span>'],
        "intro": f"按 SuperCLUE 的五个子维度分别排名：数学推理、幻觉控制、精确指令遵循、长文本理解、智能体编程。"
                 f"本期有细分评分的模型共 {len(ms)} 款，每个维度各自取 Top 10，并附 SuperCLUE 总分、Elo 与输出价，方便按具体能力需求定位模型。",
        "sections": sections, "faq": faq, "rows_count": len(ms),
        "picks": picks,
    }


def _scene_fastest():
    """输出速度榜：按公开标注的输出速度（tokens/s）排序。"""
    ms = sorted([m for m in G.MODELS if m.get("speed")],
                key=lambda m: (-m["speed"], -MX.elo_of(m), m["id"]))
    rows = []
    for i, m in enumerate(ms):
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{fmt_num(m.get("speed"))}</td>',
            f'<td class="num">{fmt_ctx(m.get("context"))}</td>',
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
            f'<td>{esc(m.get("release") or "—")}</td>',
        ])
    cols = [("#", True), ("模型", False), ("输出速度（tokens/s）", True), ("上下文", True),
            ("Elo", True), ("输出价/M（折合¥）", True), ("发布", False)]
    top = ms[0]
    fast_hi = next((m for m in ms if (m.get("elo") or 0) >= 1470), None)
    faq = [
        ("输出速度最快的大模型是哪个？",
         f"按厂商公开标注的输出速度，本期最快的是 {top['name']}（{fmt_num(top.get('speed'))} tokens/s，"
         f"Elo {fmt_num(top.get('elo'))}，输出价 {price_text(top, 'priceOut')}）。"
         + (f"在 Elo ≥ 1470 的模型里，速度最快的是 {fast_hi['name']}（{fmt_num(fast_hi.get('speed'))} tokens/s）。" if fast_hi else "")),
        ("tokens/s 是什么意思？",
         "tokens/s 指流式输出时每秒生成的 token 数，决定用户体感上的「打字速度」。中文场景下 1 个汉字约 1–2 个 token，"
         "不同厂商的 tokenizer 不同，数值仅供横向参考。"),
        ("为什么榜上只有几十款模型？",
         f"输出速度来自厂商公开资料或实测标注，本站共收录 {len(G.MODELS)} 款模型，其中完成速度核验的为 {len(ms)} 款；"
         "其余模型未收录速度数据，不代表速度慢。"),
        ("速度越快越好吗？",
         "不一定。实际生成速度受输入长度、输出长度、并发负载、量化方式与推理集群影响，厂商标注值通常是理想条件。"
         "实时客服、流式生成类场景对速度敏感，可结合 <a href=\"value.html\">性价比榜</a> 与 <a href=\"../rank.html\">完整排行榜</a> 综合判断。"),
    ]
    return {
        "slug": "fastest",
        "keywords": "大模型输出速度,生成速度排行,tokens/s,大模型速度对比,大模型API价格",
        "title": f"大模型输出速度排行（{G.ym_text()}）：{len(ms)} 款模型 tokens/s 对比 | MaaS Rank",
        "desc": f"按公开标注的输出速度（tokens/s）从高到低排列，收录 {len(ms)} 款已核验速度的模型，附上下文窗口、Elo 与输出价，"
                f"适合实时对话、流式生成与高并发场景选型。",
        "h1": "大模型输出速度排行（tokens/s）",
        "chips": [f'<span class="chip">有速度数据 <b>{len(ms)} 款</b></span>',
                  f'<span class="chip">最快 <b>{esc(top["name"])} · {fmt_num(top.get("speed"))} tokens/s</b></span>',
                  f'<span class="chip">数据快照 <b>{esc(G.META.get("updated", ""))}</b></span>'],
        "intro": f"按公开标注的输出速度（tokens/s）从高到低排序，收录 {len(ms)} 款已核验速度的模型，同时给出上下文窗口、Elo 与输出价，"
                 f"便于实时对话、流式输出与高并发推理场景选型。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"速度第一：{top['name']}（{fmt_num(top.get('speed'))} tokens/s，Elo {fmt_num(top.get('elo'))}）",
                  (f"高能力段（Elo ≥ 1470）最快：{fast_hi['name']}（{fmt_num(fast_hi.get('speed'))} tokens/s）" if fast_hi else "")],
    }


def _scene_open_source():
    all_open = sorted([m for m in G.MODELS if m.get("open")], key=lambda m: (-MX.elo_of(m), m["id"]))
    ms = all_open[:40]
    rows = []
    for i, m in enumerate(ms):
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{fmt_ctx(m.get("context"))}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
        ])
    cols = [("#", True), ("模型", False), ("Elo", True), ("上下文", True), ("输出价/M（折合¥）", True)]
    top = ms[0]
    faq = [
        ("最强的开源大模型是哪个？",
         f"按 LMArena 竞技场 Elo，本站收录的 {len(all_open)} 款开源模型中排名第一的是 {top['name']}"
         f"（{fmt_num(top.get('elo'))} 分，全榜第 {G.ELO_RANK.get(top['id'], '—')} 名，{MX.canon_provider(top.get('provider'))}）。"),
        ("开源模型和闭源模型怎么选？",
         "开源模型可私有化部署、可微调、数据不出域，适合合规敏感或需要深度定制的团队；闭源旗舰通常在 Elo 与多模态能力上领先，"
         "按 token 付费、免运维。可按 <a href=\"../rank.html\">完整排行榜</a> 对比两者分数与价格。"),
        ("开源模型能商用吗？",
         "要看具体许可证（Apache 2.0、MIT 通常可商用，部分模型的社区许可有用户数或营收门槛），使用前请以模型官方发布的 License 为准。"),
    ]
    return {
        "slug": "open-source",
        "title": f"开源大模型排行榜（{G.ym_text()}）：Elo 最高的 {len(ms)} 款开源模型（共 {len(all_open)} 款） | MaaS Rank",
        "desc": f"按 LMArena Elo 排序的开源大模型排行榜，展示前 {len(ms)} 款（共收录 {len(all_open)} 款开源模型），附上下文、API 价格与厂商，适合私有化部署与二次微调选型。",
        "h1": "开源大模型排行榜",
        "chips": [f'<span class="chip">开源模型 <b>{len(all_open)} 款</b></span>',
                  f'<span class="chip">第一名 <b>{esc(top["name"])}</b></span>',
                  f'<span class="chip">最高 Elo <b>{fmt_num(top.get("elo"))}</b></span>'],
        "intro": f"按竞技场 Elo 从高到低，展示 Elo 最高的 {len(ms)} 款开源大模型（本站共收录 {len(all_open)} 款开源模型），适合私有化部署与二次微调选型。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"开源第一：{top['name']}（Elo {fmt_num(top.get('elo'))}，{MX.canon_provider(top.get('provider'))}）"],
    }


def _scene_domestic():
    all_cn = sorted([m for m in G.MODELS if m.get("region") == "china"], key=lambda m: (-MX.elo_of(m), m["id"]))
    ms = all_cn[:40]
    rows = []
    for i, m in enumerate(ms):
        rows.append([
            f'<td class="num">{i + 1}</td>', model_cell(m),
            f'<td class="num">{fmt_num(m.get("elo"))}</td>',
            f'<td class="num">{fmt_num(m.get("superclue")) if m.get("superclue") is not None else "—"}</td>',
            f'<td class="num">{p_disp(m, "priceIn")}</td>',
            f'<td class="num">{p_disp(m, "priceOut")}</td>',
            f'<td>{G.badge_open(m)}</td>',
        ])
    cols = [("#", True), ("模型", False), ("Elo", True), ("SuperCLUE", True),
            ("输入价/M（折合¥）", True), ("输出价/M（折合¥）", True), ("开源", False)]
    top = ms[0]
    faq = [
        ("最强的国产大模型是哪个？",
         f"按 LMArena 竞技场 Elo，本站收录的 {len(all_cn)} 款国产模型中排名第一的是 {top['name']}"
         f"（{fmt_num(top.get('elo'))} 分，全榜第 {G.ELO_RANK.get(top['id'], '—')} 名，{MX.canon_provider(top.get('provider'))}）。"),
        ("国产模型和海外模型差距多大？",
         f"可以看 <a href=\"../rank.html\">完整排行榜</a> 的 Elo 排名；本页只统计属地为中国大陆厂商的模型 {len(all_cn)} 款，"
         f"国产模型通常在中文场景、价格与响应速度上有优势。"),
        ("国产大模型怎么选？",
         "先按场景（中文、编程、长上下文）筛能力，再按价格与合规部署要求筛厂商；可参考 <a href=\"chinese.html\">中文能力榜</a>、"
         "<a href=\"cheapest.html\">最便宜 API 榜</a> 与 <a href=\"../best/coding.html\">编程能力榜</a>。"),
    ]
    return {
        "slug": "domestic",
        "title": f"国产大模型排行榜（{G.ym_text()}）：Elo 最高的 {len(ms)} 款国产模型（共 {len(all_cn)} 款） | MaaS Rank",
        "desc": f"按 LMArena Elo 排序的国产大模型排行榜，展示前 {len(ms)} 款（共收录 {len(all_cn)} 款），附 SuperCLUE 中文能力、API 价格与开源情况，数据每周自动更新。",
        "h1": "国产大模型排行榜",
        "chips": [f'<span class="chip">国产模型 <b>{len(all_cn)} 款</b></span>',
                  f'<span class="chip">第一名 <b>{esc(top["name"])}</b></span>',
                  f'<span class="chip">最高 Elo <b>{fmt_num(top.get("elo"))}</b></span>'],
        "intro": f"按竞技场 Elo 从高到低，展示 Elo 最高的 {len(ms)} 款国产大模型（本站共收录 {len(all_cn)} 款属地为中国厂商的模型），便于中文业务选型。",
        "columns": cols, "rows": rows, "faq": faq,
        "picks": [f"国产第一：{top['name']}（Elo {fmt_num(top.get('elo'))}，{MX.canon_provider(top.get('provider'))}）"],
    }


SCENE_FUNCS = {
    "cheapest": _scene_cheapest,
    "chinese": _scene_chinese,
    "coding": _scene_coding,
    "long-context": _scene_long_context,
    "open-source": _scene_open_source,
    "domestic": _scene_domestic,
    "value": _scene_value,
    "cache-price": _scene_cache_price,
    "dimensions": _scene_dimensions,
    "fastest": _scene_fastest,
}


def build_scene_page(scene, all_providers, all_pairs):
    slug = scene["slug"]
    url = f"{SITE}/best/{slug}.html"
    meta = next(s for s in MX.SCENES if s["slug"] == slug)
    rows = scene.get("rows") or []
    if scene.get("sections"):
        # 多表版式（如细分能力榜：每个维度一张 Top 表）
        table = "".join(
            f'<h3 class="scene-subhead">{esc(sec["h2"])}</h3>'
            + (sec.get("hint") or "")
            + table_html(sec["columns"], sec["rows"])
            for sec in scene["sections"])
        n = scene.get("rows_count") or len(rows)
        table_caption = f'{esc(scene["h1"])}（共 {n} 款，{len(scene["sections"])} 个维度）' if n else f'{esc(scene["h1"])}'
    else:
        table = table_html(scene["columns"], rows)
        table_caption = f'{esc(scene["h1"])}（共 {len(rows)} 款）'
    faq = scene["faq"]

    other_scenes = [(s["short"], f"{s['slug']}.html") for s in MX.SCENES if s["slug"] != slug]
    prov_links = [(f"{x['name']}（{len(x['models'])} 款）", f"../providers/{x['slug']}.html") for x in all_providers[:9]]
    pair_links = [(p["label"], f"../compare/{p['slug']}.html") for p in all_pairs[:6]]

    picks_html = "".join(f"<li>{p}</li>" for p in scene.get("picks") or [] if p)
    ld_collection = {
        "@context": "https://schema.org", "@type": "CollectionPage",
        "name": scene["h1"], "url": url, "description": scene["desc"],
        "isPartOf": {"@type": "WebSite", "name": "MaaS Rank", "url": f"{SITE}/"},
    }
    ld_all = [
        crumbs_ld([("首页", ""), (meta["name"], f"best/{slug}.html")]),
        ld_collection, faq_ld(faq),
    ]

    body = f"""{crumbs_html([("首页", "../"), (meta["name"], None)])}

  <section class="hero">
    <h1>{esc(scene["h1"])}</h1>
    <div class="hero-meta">{''.join(scene["chips"])}</div>
    <p class="m-desc">{esc(scene["intro"])}</p>
    <div class="hero-actions">
      <a class="act-btn act-btn-lg" href="../rank.html">查看完整榜单</a>
      <a class="act-btn act-btn-lg" href="../pricing.html">API 价格表</a>
    </div>
  </section>

  <section class="card">
    <h2>{table_caption}</h2>
    <p class="sub">数据快照 {esc(G.META.get("updated", ""))} · {price_note_short()}</p>
    {table}
    {('<ul class="text-block note-list">' + picks_html + '</ul>') if picks_html else ''}
  </section>

  <section class="card">
    <h2>常见问题</h2>
    <div class="faq-list">{faq_html(faq)}</div>
  </section>

  <section class="card">
    <h2>更多榜单与专题</h2>
    {topic_groups([("其他场景榜", other_scenes), ("厂商专题", prov_links), ("热门对比", pair_links)])}
  </section>

  <section class="card">
    <h2>数据说明</h2>
    <ul class="text-block note-list">
      <li><b>排序依据</b>：本页排名仅在本页指标可用的模型范围内比较，未收录该指标的模型不参与排序，也不代表其能力为零。</li>
      <li><b>API 价格</b>：{esc(G.price_note())}</li>
      <li><b>竞技场 Elo</b>：来自 LMArena 人类盲测投票公开快照；SuperCLUE 为中文综合测评，海外模型多为参考值。</li>
    </ul>
    <p class="disclaimer"><b>免责声明：</b>本页面为第三方聚合展示，非官方发布，与 LMArena、SuperCLUE 及各模型厂商无隶属关系。所有数据仅供选型参考，正式决策请以官方发布为准。完整口径见<a href="../about.html">数据说明</a>。</p>
  </section>"""

    return page_shell(title=scene["title"], desc=scene["desc"], url=url, body=body, ld_all=ld_all,
                      keywords=scene.get("keywords") or f"{meta['short']},大模型排行榜,大模型API价格,Elo,SuperCLUE,模型选型",
                      og_alt=scene["h1"])


# ----------------------------------------------------------------------------
# 首页「热门专题」区块 + 文章面包屑
# ----------------------------------------------------------------------------

def inject_index_topics(all_providers, all_pairs):
    path = os.path.join(ROOT, "index.html")
    with open(path, encoding="utf-8") as f:
        doc = f.read()
    if "<!-- MATRIX:START -->" not in doc or "<!-- MATRIX:END -->" not in doc:
        print("[warn] index.html 缺少 MATRIX 标记，跳过热门专题注入")
        return 0
    scene_links = [(s["short"], f"best/{s['slug']}.html") for s in MX.SCENES]
    prov_links = [(f"{x['name']}（{len(x['models'])}）", f"providers/{x['slug']}.html") for x in all_providers]
    # 热门对比：优先保证 Kimi、豆包（中文搜索热度高）各有 1 个入口，其余按原顺序补足 12 个
    hot_pairs, hot_slugs = [], set()
    for key in ("kimi-k3", "doubao-seed-2.1-pro"):
        for p in all_pairs:
            if key in p["slug"] and p["slug"] not in hot_slugs:
                hot_pairs.append(p)
                hot_slugs.add(p["slug"])
                break
    for p in all_pairs:
        if len(hot_pairs) >= 12:
            break
        if p["slug"] not in hot_slugs:
            hot_pairs.append(p)
            hot_slugs.add(p["slug"])
    pair_links = [(p["label"], f"compare/{p['slug']}.html") for p in hot_pairs]
    section = f"""  <!-- MATRIX:START -->
  <section class="card" id="topics">
    <h2>热门专题</h2>
    <p class="sub">按场景找模型 · 按厂商查全部型号 · 热门模型两两对比</p>
    {topic_groups([("场景榜单", scene_links), ("厂商专题", prov_links), ("热门对比", pair_links)])}
  </section>
  <!-- MATRIX:END -->"""
    new_doc = re.sub(r"  <!-- MATRIX:START -->.*?  <!-- MATRIX:END -->", lambda _: section, doc, count=1, flags=re.S)
    if new_doc != doc:
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_doc)
    return 1


def inject_article_breadcrumbs():
    changed = 0
    for a in G.ARTICLES:
        if a.get("draft") or a.get("noindex"):
            continue
        fn = a.get("file", "")
        fp = os.path.join(ROOT, "articles", fn)
        if not os.path.exists(fp):
            continue
        with open(fp, encoding="utf-8") as f:
            doc = f.read()
        if "BreadcrumbList" in doc:
            continue
        title = (a.get("title") or "").strip()
        url = f"{SITE}/articles/{fn}"
        ld = {
            "@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "首页", "item": f"{SITE}/"},
                {"@type": "ListItem", "position": 2, "name": "榜单解读", "item": f"{SITE}/articles.html"},
                {"@type": "ListItem", "position": 3, "name": title or "榜单解读", "item": url},
            ],
        }
        snippet = ('<script type="application/ld+json">' + json.dumps(ld, ensure_ascii=False) + "</script>\n")
        if "</head>" in doc:
            doc = doc.replace("</head>", snippet + "</head>", 1)
            with open(fp, "w", encoding="utf-8") as f:
                f.write(doc)
            changed += 1
    print(f"[ok] 文章 BreadcrumbList 注入：新增 {changed} 篇")
    return changed


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------

def clean_dir(d, valid):
    if not os.path.isdir(d):
        return
    for fn in os.listdir(d):
        if fn.endswith(".html") and fn not in valid:
            os.remove(os.path.join(d, fn))


def bust_css_cache():
    """给全站 HTML 中的 css/style.css 链接追加 ?v=<样式内容哈希前 8 位>，避免浏览器/CDN 用旧样式。"""
    import hashlib
    css_path = os.path.join(ROOT, "css", "style.css")
    with open(css_path, "rb") as f:
        ver = hashlib.md5(f.read()).hexdigest()[:8]
    changed = 0
    pat = re.compile(r'href="((?:\.\./)*css/style\.css)(?:\?v=[0-9a-f]+)?"')
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", ".github", "node_modules")]
        for fn in files:
            if not fn.endswith(".html"):
                continue
            fp = os.path.join(base, fn)
            with open(fp, encoding="utf-8") as f:
                doc = f.read()
            if "css/style.css" not in doc:
                continue
            new_doc = pat.sub(lambda m: f'href="{m.group(1)}?v={ver}"', doc)
            if new_doc != doc:
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(new_doc)
                changed += 1
    print(f"[ok] 样式缓存版本 v={ver}，已更新 {changed} 个页面引用")
    return changed

def main():
    if not G.MODELS:
        print("[error] data/models.json 无数据", file=sys.stderr)
        return 1
    G.build_slug_map()
    providers = MX.provider_pages(G.MODELS)
    prov_map = {p["name"]: p for p in providers}
    pairs = MX.flagship_pairs(G.MODELS)

    os.makedirs(PROVIDERS_DIR, exist_ok=True)
    os.makedirs(COMPARE_DIR, exist_ok=True)
    os.makedirs(BEST_DIR, exist_ok=True)

    # 厂商页
    clean_dir(PROVIDERS_DIR, {p["slug"] + ".html" for p in providers})
    for p in providers:
        with open(os.path.join(PROVIDERS_DIR, p["slug"] + ".html"), "w", encoding="utf-8") as f:
            f.write(build_provider_page(p, providers, pairs))

    # 对比页
    clean_dir(COMPARE_DIR, {p["slug"] + ".html" for p in pairs})
    for p in pairs:
        with open(os.path.join(COMPARE_DIR, p["slug"] + ".html"), "w", encoding="utf-8") as f:
            f.write(build_compare_page(p, pairs, prov_map))

    # 场景榜
    scenes = [SCENE_FUNCS[s["slug"]]() for s in MX.SCENES]
    clean_dir(BEST_DIR, {s["slug"] + ".html" for s in scenes})
    for s in scenes:
        with open(os.path.join(BEST_DIR, s["slug"] + ".html"), "w", encoding="utf-8") as f:
            f.write(build_scene_page(s, providers, pairs))

    inject_index_topics(providers, pairs)
    bust_css_cache()
    inject_article_breadcrumbs()

    print(f"[ok] providers/*.html 生成 {len(providers)} 个厂商专题页")
    print(f"[ok] compare/*.html 生成 {len(pairs)} 个 A vs B 对比页")
    print(f"[ok] best/*.html 生成 {len(scenes)} 个场景榜单页")
    print("[done] 页面矩阵生成完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
