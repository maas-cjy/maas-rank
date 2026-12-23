#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""大模型 API 计费与成本指南生成器（按月更新）。

回答「大模型 API 怎么收费 / 输入输出价怎么算 / 缓存命中能省多少 / 一个月要花多少钱」
这类信息型搜索：用当期价格数据讲清三种计费项（输入、输出、缓存命中）、
人民币折算口径、可套用的成本公式与省钱顺序，并附动态测算示例。

产出 articles/price-YYYY-MM.html，并登记进 data/articles.json。

用法：
    python scripts/gen_price_article.py           # 生成并发布
    python scripts/gen_price_article.py --draft   # 生成草稿（不进 sitemap，列表页不显示）
"""
import argparse
import json
import os
import re
import sys
from collections import defaultdict

from seo_util import fit_title, fit_desc
from matrix_defs import canon_provider

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "https://maasrank.com/"


def esc(s):
    return (str(s) if s is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def load(path, default):
    p = os.path.join(ROOT, path)
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def price_cny(m, field):
    """统一折算为人民币：CNY 原样，其余（美元）按 $1≈¥7.2。"""
    v = (m or {}).get(field)
    if v is None:
        return None
    return v if (m or {}).get("priceCurrency") == "CNY" else v * 7.2


def fmt_num(x):
    if x is None:
        return "—"
    if abs(x) >= 100:
        return f"{x:,.0f}"
    if abs(x) >= 0.1:
        return f"{x:.2f}".rstrip("0").rstrip(".")
    if abs(x) >= 0.01:
        return f"{x:.3f}".rstrip("0").rstrip(".")
    return f"{x:.4f}".rstrip("0").rstrip(".")


def price_text(m, field, with_unit=True):
    v = (m or {}).get(field)
    unit = "/百万 tokens" if with_unit else ""
    if v is None:
        return "未收录"
    if v == 0:
        return "限时免费"
    if m.get("priceCurrency") == "CNY":
        return f"¥{fmt_num(float(v))}{unit}"
    return f"¥{fmt_num(float(v) * 7.2)}（${fmt_num(float(v))}）{unit}"


def build_slug_map(models):
    by_base = defaultdict(list)
    for m in models:
        s = str(m["id"]).strip().lower().replace(" ", "-")
        s = re.sub(r"[^a-z0-9.\-]+", "-", s)
        s = re.sub(r"-+", "-", s).strip("-") or "model"
        by_base[s].append(m["id"])
    out = {}
    for b, ids in by_base.items():
        for i, mid in enumerate(sorted(ids)):
            out[mid] = b if i == 0 else f"{b}-{i + 1}"
    return out


def build_body(models, meta):
    updated = meta.get("updated", "")
    priced = [m for m in models if m.get("priceIn") is not None and m.get("priceOut") is not None]
    cache_ms = [m for m in priced if m.get("priceCacheHit") is not None]
    slug = build_slug_map(models)

    def mlink(m):
        return f'<a href="../models/{slug[m["id"]]}.html">{esc(m["name"])}</a>'

    def ratio_out_in(m):
        cin, cout = price_cny(m, "priceIn"), price_cny(m, "priceOut")
        if not cin or cin <= 0 or cout is None:
            return None
        return cout / cin

    def cache_disc(m):
        cin, hit = price_cny(m, "priceIn"), price_cny(m, "priceCacheHit")
        if not cin or cin <= 0 or hit is None:
            return None
        return hit / cin

    def value_ratio(m):
        cout = price_cny(m, "priceOut")
        if not cout or cout <= 0 or not m.get("elo"):
            return None
        return m["elo"] / cout

    # 典型模型
    priced_elo = sorted(priced, key=lambda m: -(m.get("elo") or 0))
    flagship = priced_elo[0] if priced_elo else None
    paid = [m for m in priced if (price_cny(m, "priceOut") or 0) > 0]
    cheapest_paid = min(paid, key=lambda m: (price_cny(m, "priceOut"), m["id"])) if paid else None
    disc_ms = [m for m in cache_ms if (cache_disc(m) or 0) > 0]
    cache_best = min(disc_ms, key=lambda m: (cache_disc(m), m["id"])) if disc_ms else None
    valued = [m for m in paid if (m.get("elo") or 0) >= 1400 and value_ratio(m)]
    value_top = max(valued, key=lambda m: (value_ratio(m), m.get("elo") or 0)) if valued else None
    cn_priced = [m for m in priced if m.get("region") == "china"]
    cn_flagship = max(cn_priced, key=lambda m: (m.get("elo") or 0)) if cn_priced else None
    # 1M 上下文且可核验价格：取 Elo 最高的，作为「长上下文代表」
    ctx_priced = sorted([m for m in paid if (m.get("context") or 0) >= 1000000],
                        key=lambda m: (-(m.get("elo") or 0), price_cny(m, "priceOut"), m["id"]))
    ctx_model = ctx_priced[0] if ctx_priced else None

    # 输出/输入价差统计（只统计输入价 > 0 的付费模型）
    ratios = sorted([r for r in (ratio_out_in(m) for m in paid) if r is not None])
    med_ratio = ratios[len(ratios) // 2] if ratios else None
    p25 = ratios[len(ratios) // 4] if ratios else None
    p75 = ratios[(len(ratios) * 3) // 4] if ratios else None

    def pct(x):
        return "—" if x is None else f"{x * 100:.1f}%"

    # 月账单测算假设
    IN_M = 100.0     # 每月输入 1 亿 tokens
    OUT_M = 10.0     # 每月输出 1000 万 tokens
    HIT = 0.5        # 输入中 50% 命中缓存

    def monthly(m, hit=HIT):
        cin, cout = price_cny(m, "priceIn"), price_cny(m, "priceOut")
        ch = price_cny(m, "priceCacheHit")
        if cin is None or cout is None:
            return None
        if ch is None or hit == 0:
            in_cost = IN_M * cin
        else:
            in_cost = IN_M * (cin * (1 - hit) + ch * hit)
        out_cost = OUT_M * cout
        return in_cost, out_cost, in_cost + out_cost

    # 代表样本：按角色挑选并尽量分散厂商，避免整张表都是同一家
    sample, used_prov = [], set()

    def prov(m):
        return canon_provider(m.get("provider"))  # 数据里存在「深度求索 / DeepSeek」等别名写法

    def add(m):
        if not m or m["id"] in {x["id"] for x in sample} or monthly(m) is None:
            return
        sample.append(m)
        used_prov.add(prov(m))

    def add_first(cands):
        for m in cands:
            if prov(m) not in used_prov:
                add(m)
                return
        for m in cands:
            if m["id"] not in {x["id"] for x in sample}:
                add(m)
                return

    add(flagship)
    add_first([cn_flagship])
    add_first(sorted(disc_ms, key=lambda m: (cache_disc(m), -(m.get("elo") or 0), m["id"])))
    add_first(sorted(valued, key=lambda m: (-value_ratio(m), -(m.get("elo") or 0), m["id"])))
    add_first(ctx_priced)

    # ---- 表 1：三种计费项 ----
    t1_rows = ""
    for m in sample:
        cin, cout, ch = price_cny(m, "priceIn"), price_cny(m, "priceOut"), price_cny(m, "priceCacheHit")
        d = cache_disc(m)
        t1_rows += (
            f"<tr><td>{mlink(m)}</td><td>{price_text(m, 'priceIn')}</td>"
            f"<td>{price_text(m, 'priceOut') if cout is not None else '—'}</td>"
            f"<td>{price_text(m, 'priceCacheHit') if ch is not None else '未收录'}</td>"
            f"<td>{pct(d) if d is not None else '—'}</td></tr>"
        )

    # ---- 表 2：月账单测算 ----
    t2_rows = ""
    for m in sample:
        res = monthly(m)
        res_no = monthly(m, hit=0)
        if not res:
            continue
        in_cost, out_cost, total = res
        total_no = res_no[2] if res_no else total
        save = total_no - total
        t2_rows += (
            f"<tr><td>{mlink(m)}</td><td>¥{fmt_num(in_cost)}</td><td>¥{fmt_num(out_cost)}</td>"
            f"<td><b>¥{fmt_num(total)}</b></td><td>{('省 ¥' + fmt_num(save)) if save > 0.005 else '—'}</td></tr>"
        )

    rng = ""
    if med_ratio is not None:
        rng = (f"本期 {len(paid)} 款有公开定价的付费模型中，输出价 ÷ 输入价的中位数是 {med_ratio:.1f} 倍"
               f"（四分位区间 {p25:.1f}–{p75:.1f} 倍）")

    cheap_ratio = ""
    if flagship and cheapest_paid and price_cny(flagship, "priceOut") and price_cny(cheapest_paid, "priceOut"):
        cheap_ratio = (f"以输出价计，{esc(flagship['name'])}（{price_text(flagship, 'priceOut')}）是 "
                       f"{esc(cheapest_paid['name'])}（{price_text(cheapest_paid, 'priceOut')}）的 "
                       f"{price_cny(flagship, 'priceOut') / price_cny(cheapest_paid, 'priceOut'):.0f} 倍")

    sec1 = (
        "<h2>一、大模型 API 的三种计费项</h2>"
        "<p>主流大模型 API 都按 <b>token</b> 计费，报价单位统一是「每百万 tokens 多少钱」。一次请求通常会看到三个价格：</p>"
        "<ul>"
        "<li><b>输入价（Input / Prompt）</b>：你发给模型的全部内容——系统提示词、历史对话、检索到的文档、用户问题；</li>"
        "<li><b>输出价（Output / Completion）</b>：模型生成的回答，包括思维链（如果返回）和工具调用参数；</li>"
        "<li><b>缓存命中价（Cache Hit / Prompt Caching）</b>：重复前缀命中缓存后，这部分输入按折扣价计费，只影响输入侧。</li>"
        "</ul>"
        f"<p>下表用本期 {len(priced)} 款有公开定价的模型中的几个代表，直观看看三项价格的量级差异：</p>"
        "<table><thead><tr><th>模型</th><th>输入价</th><th>输出价</th><th>缓存命中价</th><th>缓存价/输入价</th></tr></thead>"
        f"<tbody>{t1_rows}</tbody></table>"
        "<p class=\"sub\">价格统一折算为人民币展示，括号内为官方原币种报价（$1≈¥7.2）；完整数据见"
        "<a href=\"../pricing.html\">API 价格表</a>。</p>"
    )

    sec2 = (
        "<h2>二、为什么输出价比输入价贵好几倍？</h2>"
        "<p>输入是并行处理的，一次前向计算就能读完所有 prompt token；输出是<b>逐 token 自回归生成</b>的——每多生成一个字，就要把前面的内容重算一遍，"
        "长输出还会拉长推理时间。因此输出单价普遍高于输入价。</p>"
        f"<p>{rng}。也就是说，同样一百万 tokens，问问题和让它写答案，账单可能差出数倍。</p>"
        "<p>这对成本估算有两个直接含义：① 只对比「输入价」选型容易误判，输出占比高的场景（写代码、长文生成、Agent 多步调用）必须把输出价算进去；"
        "② 控制输出长度（要求简洁、限制 max_tokens、用结构化输出）往往比省输入更有效。</p>"
    )

    formula_html = (
        "<p>把上面三项拼起来，一个月的账单可以写成：</p>"
        "<blockquote><b>月成本 =</b> 输入 tokens ÷ 1,000,000 × 输入价 × (1 − 缓存命中率)<br>"
        "　　　　<b>+</b> 输入 tokens ÷ 1,000,000 × 缓存命中率 × 缓存命中价<br>"
        "　　　　<b>+</b> 输出 tokens ÷ 1,000,000 × 输出价</blockquote>"
        "<p>按「每月输入 1 亿 tokens、缓存命中率 50%、输出 1000 万 tokens」测算（¥ 为折合人民币）：</p>"
        "<table><thead><tr><th>模型</th><th>输入月费</th><th>输出月费</th><th>月合计</th><th>缓存命中节省</th></tr></thead>"
        f"<tbody>{t2_rows}</tbody></table>"
        "<p class=\"sub\">测算仅为量级示意：实际账单还受阶梯定价、长上下文加价、批处理折扣、失败重试与工具调用次数影响。"
        "想按自己的用量算，可直接用<a href=\"../cost.html\">API 成本计算器</a>。</p>"
    )
    sec3 = "<h2>三、一个月到底要花多少钱？套用这个公式</h2>" + formula_html

    sec4 = (
        "<h2>四、美元报价怎么和人民币报价一起比？</h2>"
        "<p>海外厂商（OpenAI、Anthropic、Google、xAI 等）以及小米、MiniMax 等部分国内厂商官网以美元计价，国产厂商大多直接报人民币。"
        "直接比数字会失真，本站统一按 <b>$1≈¥7.2</b> 折算成人民币后再排序：例如 $2/百万 tokens 约合 ¥14.4。"
        "汇率会波动，跨境结算还可能有税费与汇兑成本，预算建议留出 5%–10% 余量。</p>"
        "<p>另外要留意「标价 ≠ 实付」的情况：部分模型对超过 128K / 200K 的长上下文输入加价，或对批处理、离线任务给折扣；"
        "价格表已尽量标注口径与核验日期，下单前仍以厂商官网为准。</p>"
    )

    sec5 = (
        "<h2>五、省钱的先后顺序</h2>"
        "<p>按投入产出比从高到低，可以这样优化：</p>"
        "<ul>"
        "<li><b>① 用缓存命中</b>：系统提示词、长文档、代码库、多轮历史等固定前缀，命中缓存后往往只剩原输入价的零头。"
        + (f"本期缓存折扣最低的 {esc(cache_best['name'])}，缓存命中价仅为输入价的 {pct(cache_disc(cache_best))}。" if cache_best else "")
        + "详见<a href=\"../best/cache-price.html\">缓存命中价格对比</a>。</li>"
        "<li><b>② 模型分层</b>：分类、抽取、改写等简单任务用便宜模型，复杂推理再路由到旗舰。"
        + (f"{cheap_ratio}。" if cheap_ratio else "")
        + "选型可参考<a href=\"../best/value.html\">性价比榜</a>与<a href=\"../best/cheapest.html\">最便宜 API 榜</a>。</li>"
        "<li><b>③ 压输出</b>：输出价通常是输入价的数倍，减少废话、限制长度、避免让模型复述原文，往往立竿见影。</li>"
        "<li><b>④ 裁上下文</b>：只放相关片段而不是整篇文档，减少每轮重复输入；长对话定期摘要压缩。</li>"
        "<li><b>⑤ 批处理与错峰</b>：非实时任务走批量接口/离线队列，部分厂商有折扣；同时关注限流与重试带来的隐性成本。</li>"
        "</ul>"
    )

    sec6 = (
        "<h2>六、常见计费误区</h2>"
        "<ul>"
        "<li><b>「未收录」不等于免费</b>：本站收录 " + str(len(models)) + " 款模型，其中 " + str(len(priced)) +
        " 款有可核验的公开定价，其余可能未公开报价或需按量询价。</li>"
        "<li><b>只看输入价选型</b>：输出占比高的业务（代码、写作、Agent）总成本可能被输出价主导。</li>"
        "<li><b>以为缓存自动生效</b>：只有前缀完全一致才可能命中，且有有效期（常见数分钟到数小时）；部分厂商写入缓存还要额外收费。</li>"
        "<li><b>忽略 tokenizer 差异</b>：同样一段中文，不同厂商切出的 token 数可能不同，标价低不一定总价低。</li>"
        "<li><b>把「限时免费」当长期价格</b>：免费额度与促销价随时可能恢复收费，上线前确认现价。</li>"
        "</ul>"
    )

    sec7 = (
        "<h2>七、用本站数据自己核对</h2>"
        "<ul>"
        "<li><a href=\"../pricing.html\">API 价格表</a>：142 款模型的输入/输出/缓存价格，统一折合人民币并保留原币种报价；</li>"
        "<li><a href=\"../cost.html\">API 成本计算器</a>：输入月用量、缓存命中率，自动对比多模型月账单；</li>"
        "<li><a href=\"../best/cache-price.html\">缓存命中价格对比</a>、<a href=\"../best/value.html\">性价比排行</a>、<a href=\"../best/cheapest.html\">最便宜 API 榜</a>：按计费方式找模型；</li>"
        "<li><a href=\"../rank.html\">完整排行榜</a>与<a href=\"../compare.html\">模型对比工具</a>：把价格放回 Elo、上下文与输出速度里综合判断。</li>"
        "</ul>"
    )

    sec_faq = (
        "<h2>八、常见问题</h2>"
        "<h3>大模型 API 是怎么收费的？</h3>"
        "<p>按 token 计费，分输入、输出两项基础单价，部分模型另有缓存命中价（输入折扣）。报价单位通常是「元（或美元）/百万 tokens」，"
        "月账单 = 各项 token 用量 × 对应单价之和。</p>"
        "<h3>输入价和输出价为什么不一样？</h3>"
        "<p>输入可以并行处理，输出只能逐个 token 生成，算力与时间成本更高，所以输出价通常是输入价的数倍"
        + (f"（本期中位数 {med_ratio:.1f} 倍）" if med_ratio else "") + "。</p>"
        "<h3>缓存命中能省多少？</h3>"
        + (f"<p>取决于缓存价折扣与命中率。本期折扣最低的 {esc(cache_best['name'])}，缓存价仅为输入价的 {pct(cache_disc(cache_best))}；"
           "按 50% 命中率估算，上表各模型的输入月费都能明显下降。命中率越高、重复前缀越长，省得越多。</p>" if cache_best else "")
        + "<h3>怎么估算自己的月成本？</h3>"
        "<p>先用公式或<a href=\"../cost.html\">成本计算器</a>按「月输入 tokens、输出 tokens、缓存命中率」三项估算，再预留 10%–20% 的重试与增长余量；"
        "上线后用厂商账单核对一次，校准估算参数。</p>"
    )

    asof = meta.get("updated", "")
    blockquote = (
        "<blockquote>数据口径：当前快照 " + esc(asof) + "；价格核验日期与来源见"
        " <a href=\"../pricing.html\">价格表</a> 各模型标注，美元报价按 $1≈¥7.2 折算为人民币；"
        "仅 " + str(len(priced)) + " / " + str(len(models)) + " 款模型有公开定价，未收录不代表免费。"
        "本文结论为通用方法说明，不构成采购承诺，正式预算请以厂商官网现价与账单为准。</blockquote>"
    )

    return "\n".join([sec1, sec2, sec3, sec4, sec5, sec6, sec7, sec_faq, blockquote])


NAV = """<header class="nav">
  <div class="nav-inner">
    <a class="brand" href="../"><svg class="brand-mark" viewBox="0 0 64 64" width="22" height="22" aria-hidden="true" focusable="false"><rect width="64" height="64" rx="16" fill="#1E1B4B"/><text x="19.5" y="44.5" font-size="34" fill="#FFFFFF" text-anchor="middle" font-family="-apple-system,BlinkMacSystemFont,'PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif">M</text><rect x="33" y="39" width="4.5" height="11.5" rx="2.2" fill="#8B5CF6"/><rect x="40" y="32" width="4.5" height="18.5" rx="2.2" fill="#8B5CF6"/><rect x="47" y="25" width="4.5" height="25.5" rx="2.2" fill="#8B5CF6"/></svg>MaaS Rank</a>
    <button class="nav-toggle" aria-label="打开导航" aria-expanded="false">☰</button>
    <nav>
      <a href="../">首页</a>
      <a href="../rank.html">排行榜</a>
      <a href="../compare.html">模型对比</a>
      <a href="../report.html">榜单周报</a>
      <a href="../articles.html" class="active">榜单解读</a>
      <a href="../about.html">数据说明</a>
    </nav>
    <div class="nav-extra">
      <a href="https://github.com/maas-cjy/maas-rank" target="_blank" rel="noopener">GitHub</a>
    </div>
  </div>
</header>"""

BAIDU_STAT = """<!-- 百度统计 -->
<script>
var _hmt = _hmt || [];
(function() {
  var hm = document.createElement("script");
  hm.src = "https://hm.baidu.com/hm.js?d3e2eb9c2ec97fd57da3493e0b6788f3";
  var s = document.getElementsByTagName("script")[0];
  s.parentNode.insertBefore(hm, s);
})();
</script>"""


def build_page(date, title, summary, tags, body_html, fname):
    tag_meta = "".join(f'<meta name="article:tag" content="{esc(t)}">' for t in tags)
    tag_html = "".join(f'<span class="art-tag">{esc(t)}</span>' for t in tags)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{esc(fit_desc(summary))}">
<meta name="keywords" content="大模型API怎么收费,大模型API价格,token计费,输入价格,输出价格,缓存命中价,大模型成本计算,{esc(','.join(tags))}">
<meta name="robots" content="index, follow">
<link rel="canonical" href="{BASE}articles/{fname}">
<meta name="theme-color" content="#1E1B4B">
<link rel="icon" type="image/svg+xml" href="../assets/logo.svg">
<title>{esc(fit_title(title + " | MaaS Rank"))}</title>
<meta property="og:type" content="article">
<meta property="og:site_name" content="MaaS Rank">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(fit_desc(summary))}">
<meta property="og:image" content="{BASE}assets/og-image.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:url" content="{BASE}articles/{fname}">
<meta property="og:locale" content="zh_CN">
<meta property="article:published_time" content="{date}">
{tag_meta}
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(fit_desc(summary))}">
<meta name="twitter:image" content="{BASE}assets/og-image.png">
<script type="application/ld+json">
{{"@context":"https://schema.org","@type":"Article","headline":{json.dumps(title, ensure_ascii=False)},"datePublished":"{date}","dateModified":"{date}","url":"{BASE}articles/{fname}","publisher":{{"@type":"Organization","name":"MaaS Rank"}},"inLanguage":"zh-CN"}}
</script>
<link rel="stylesheet" href="../css/style.css">
</head>
<body>

{NAV}

<main>
  <div class="article-wrap">
    <div class="article-head">
      <h1>{esc(title)}</h1>
      <div class="article-meta">
        <span>{date}</span><span>·</span><span>价格与计费</span><span>·</span>
        <span>MaaS Rank</span>
        <span class="art-tags">{tag_html}</span>
      </div>
      <div class="update-banner">每月随价格数据更新 · 数据截至 {date}</div>
    </div>
    <article class="article-body">
{body_html}
    </article>
    <div class="article-foot">
      <a class="act-btn" href="../pricing.html">API 价格表 →</a>
      <a class="act-btn" href="../cost.html">成本计算器 →</a>
      <a class="act-btn" href="../articles.html">更多解读 →</a>
    </div>
  </div>
</main>

<footer>
  <div>MaaS Rank · 大模型排行榜 · 本页更新于 {date} · 数据口径见<a href="../about.html">数据说明</a></div>
</footer>

<script src="../js/site.js"></script>
{BAIDU_STAT}
<script src="../js/analytics.js"></script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--draft", action="store_true", help="生成草稿（不进 sitemap 与列表）")
    args = ap.parse_args()

    data = load("data/models.json", {})
    models = data.get("models", [])
    if not models:
        print("[error] data/models.json 无数据，请先运行 fetch_data.py", file=sys.stderr)
        return 1

    meta = data.get("meta", {})
    date = meta.get("updated", "2026-12")
    month = date[:7]
    fname = f"price-{month}.html"
    title = f"{month} 大模型 API 怎么收费？输入/输出/缓存命中计费与成本测算"
    summary = (f"用 {sum(1 for m in models if m.get('priceIn') is not None and m.get('priceOut') is not None)} 款有公开定价的模型，"
               "讲清大模型 API 的输入价、输出价、缓存命中价三种计费项，给出可套用的月成本公式、美元折算口径与省钱顺序，并附动态月账单测算。")
    tags = ["API计费", "成本优化", "价格对比"]

    body_html = build_body(models, meta)

    articles = load("data/articles.json", [])
    os.makedirs(os.path.join(ROOT, "articles"), exist_ok=True)
    with open(os.path.join(ROOT, "articles", fname), "w", encoding="utf-8") as f:
        f.write(build_page(date, title, summary, tags, body_html, fname))

    entry = {
        "file": fname, "title": title, "date": date, "issue": None,
        "summary": summary, "tags": tags,
    }
    if args.draft:
        entry["draft"] = True
    articles = [a for a in articles if a.get("file") != fname]
    articles.insert(0, entry)
    with open(os.path.join(ROOT, "data", "articles.json"), "w", encoding="utf-8") as f:
        json.dump(articles, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"[ok] 已生成 articles/{fname}{'（草稿）' if args.draft else ''}")
    print(f"     标题：{title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
