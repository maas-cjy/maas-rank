#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 sitemap.xml 与 robots.txt。

绑定自定义域名后，只需把下面 SITE_URL 改成你的域名（例如
'https://www.yourdomain.com'）重新运行本脚本即可：

    python scripts/gen_sitemap.py

文章 URL 自动从 data/articles.json 读取，无需手工维护。
"""
import json
import os
import sys
from datetime import date

# ============================================================
# 站点地址配置：绑定自定义域名后改这里（结尾不带斜杠）
# ============================================================
SITE_URL = "https://maasrank.com"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 主页面：(路径, 更新频率, 权重)
MAIN_PAGES = [
    ("",            "weekly",  "1.0"),
    ("rank.html",   "weekly",  "0.9"),
    ("pricing.html", "daily",  "0.8"),
    ("articles.html", "weekly", "0.8"),
    ("compare.html", "weekly", "0.8"),
    ("cost.html",    "monthly", "0.6"),
    ("report.html", "weekly",  "0.7"),
    ("about.html",  "monthly", "0.6"),
]


def today() -> str:
    return date.today().isoformat()


def main() -> int:
    updated = today()
    meta_path = os.path.join(ROOT, "data", "models.json")
    if os.path.exists(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as f:
                updated = json.load(f).get("meta", {}).get("updated") or updated
        except Exception:
            pass

    entries = []
    for path, freq, prio in MAIN_PAGES:
        entries.append((SITE_URL + "/" + path if path else SITE_URL + "/", updated, freq, prio))

    # 文章页
    arts_path = os.path.join(ROOT, "data", "articles.json")
    if os.path.exists(arts_path):
        try:
            with open(arts_path, encoding="utf-8") as f:
                arts = json.load(f)
            for a in arts:
                if a.get("draft") or a.get("noindex"):
                    continue  # 草稿与已去重的旧日更不进 sitemap
                entries.append((f"{SITE_URL}/articles/{a['file']}", a.get("date", updated), "monthly", "0.6"))
        except Exception as e:
            print(f"[warn] 读取 articles.json 失败: {e}", file=sys.stderr)

    # 模型静态详情页（models/<slug>.html，slug 规则与 gen_static.py / js/common.js 一致）
    import re
    from collections import defaultdict

    def base_slug(mid):
        s = str(mid).strip().lower().replace(" ", "-")
        s = re.sub(r"[^a-z0-9.\-]+", "-", s)
        s = re.sub(r"-+", "-", s).strip("-")
        return s or "model"

    try:
        with open(os.path.join(ROOT, "data", "models.json"), encoding="utf-8") as f:
            models = json.load(f).get("models", [])
        groups = defaultdict(list)
        for m in models:
            groups[base_slug(m["id"])].append(m["id"])
        for base, ids in groups.items():
            for i, mid in enumerate(sorted(ids)):
                slug = base if i == 0 else f"{base}-{i + 1}"
                entries.append((f"{SITE_URL}/models/{slug}.html", updated, "weekly", "0.7"))
    except Exception as e:
        print(f"[warn] 生成模型页 sitemap 失败: {e}", file=sys.stderr)

    # P1 页面矩阵：厂商专题页 / A vs B 对比页 / 场景榜单页（gen_matrix.py 生成）
    for sub in ("providers", "compare", "best"):
        d = os.path.join(ROOT, sub)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".html"):
                entries.append((f"{SITE_URL}/{sub}/{fn}", updated, "weekly", "0.7"))

    urls = "\n".join(
        f"  <url>\n    <loc>{loc}</loc>\n    <lastmod>{lm}</lastmod>\n"
        f"    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>"
        for loc, lm, freq, prio in entries
    )
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}\n</urlset>\n"
    )
    with open(os.path.join(ROOT, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write(sitemap)

    robots = (
        "User-agent: *\n"
        "Allow: /\n\n"
        f"Sitemap: {SITE_URL}/sitemap.xml\n"
    )
    with open(os.path.join(ROOT, "robots.txt"), "w", encoding="utf-8") as f:
        f.write(robots)

    print(f"[ok] sitemap.xml: {len(entries)} 个 URL | robots.txt 已生成 | SITE_URL={SITE_URL}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
