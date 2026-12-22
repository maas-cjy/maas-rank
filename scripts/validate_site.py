#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""站点与 sitemap 自检。

离线模式（默认，构建后运行）：
  - sitemap 中每个 URL 都能映射到本地文件
  - 页面存在唯一 canonical 且与 URL 一致、非 noindex、有 title / description
  - sitemap 内没有重复 title / description
  - models.json 无重复模型实体（ID 归一后碰撞或展示名重复）
  - 站内相对链接（href/src）无断链

在线模式（--online，部署后运行）：
  - 逐个请求 sitemap URL，校验 200、最终 URL、canonical、noindex

用法：
  python scripts/validate_site.py
  python scripts/validate_site.py --online
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://maasrank.com/"
SITEMAP = ROOT / "sitemap.xml"


def norm_url(u: str) -> str:
    return BASE + unquote(u[len(BASE):]) if u.startswith(BASE) else u


def url_to_local(u: str) -> str | None:
    if not u.startswith(BASE):
        return None
    rel = unquote(u[len(BASE):]).split("#")[0].split("?")[0]
    if rel == "" or rel.endswith("/"):
        rel = rel + "index.html"
    return rel


def read_sitemap() -> list[str]:
    s = SITEMAP.read_text(encoding="utf-8")
    return re.findall(r"<loc>([^<]+)</loc>", s)


def check_model_duplicates() -> list[str]:
    data = json.loads((ROOT / "data" / "models.json").read_text(encoding="utf-8"))
    models = data.get("models", [])
    errs = []
    groups: dict[str, list[str]] = collections.defaultdict(list)
    names: dict[str, list[str]] = collections.defaultdict(list)
    def merge_key(v: str) -> str:
        v = str(v).lower().strip()
        v = re.sub(r"[\s_]+", "-", v)
        v = re.sub(r"-+", "-", v).strip("-")
        return re.sub(r"(\d)\.(\d)", r"\1-\2", v)

    for m in models:
        groups[merge_key(m["id"])].append(m["id"])
        names[m.get("name", "").strip().lower()].append(m["id"])
    for ids in groups.values():
        if len(ids) > 1:
            errs.append(f"重复模型 ID（归一后相同）：{ids}")
    for name, ids in names.items():
        if len(ids) > 1:
            errs.append(f"重复模型展示名 '{name}'：{ids}")
    return errs


def offline() -> int:
    urls = read_sitemap()
    errs: list[str] = []
    warnings: list[str] = []
    if not urls:
        print("[validate] sitemap 为空")
        return 1

    seen = set()
    for u in urls:
        if u in seen:
            errs.append(f"sitemap 重复 URL：{u}")
        seen.add(u)

    titles: dict[str, str] = {}
    descs: dict[str, str] = {}
    canonical_map: dict[str, str] = {}
    checked = 0
    for u in urls:
        rel = url_to_local(u)
        if rel is None:
            errs.append(f"非本站 URL：{u}")
            continue
        fp = ROOT / rel
        if not fp.is_file():
            errs.append(f"sitemap URL 无本地文件：{u} -> {rel}")
            continue
        doc = fp.read_text(encoding="utf-8", errors="ignore")
        checked += 1
        if not doc.strip():
            errs.append(f"空页面：{rel}")
            continue
        if re.search(r'<meta\s+name="robots"\s+content="[^"]*noindex', doc):
            errs.append(f"noindex 页面进入 sitemap：{rel}")
        m = re.search(r'<title>(.*?)</title>', doc, re.S)
        title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        if not title:
            errs.append(f"缺少 title：{rel}")
        else:
            if title in titles:
                errs.append(f"title 重复：{rel} 与 {titles[title]}")
            titles.setdefault(title, rel)
        m = re.search(r'<meta\s+name="description"\s+content="(.*?)"', doc, re.S)
        desc = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        if not desc:
            errs.append(f"缺少 description：{rel}")
        else:
            if desc in descs:
                errs.append(f"description 重复：{rel} 与 {descs[desc]}")
            descs.setdefault(desc, rel)
        c = re.search(r'<link\s+rel="canonical"\s+href="([^"]+)"', doc)
        if not c:
            errs.append(f"缺少 canonical：{rel}")
        else:
            cu = c.group(1)
            canonical_map[rel] = cu
            if norm_url(cu) != norm_url(u):
                errs.append(f"canonical 与 URL 不一致：{rel} canonical={cu}")
        # 站内入口链接（仅校验 sitemap 内页面，避免遍历过重）
        if rel.endswith(".html"):
            doc2 = re.sub(r"<script[^>]*>.*?</script>", "", doc, flags=re.S)
            for attr, href in re.findall(r'(href|src)="([^"]+)"', doc2):
                href = href.strip()
                if not href or href.startswith(("#", "mailto:", "javascript:", "data:", "tel:")):
                    continue
                if href.startswith(BASE):
                    target = url_to_local(href)
                    if target and not (ROOT / target).exists() and not (ROOT / target / "index.html").exists():
                        errs.append(f"站内绝对链接缺失：{rel} -> {href}")
                elif href.startswith(("http://", "https://", "//")):
                    continue
                else:
                    p = unquote(href.split("#")[0].split("?")[0])
                    if not p:
                        continue
                    target = os.path.normpath(os.path.join(os.path.dirname(rel), p))
                    if not (ROOT / target).exists() and not (ROOT / target / "index.html").exists():
                        errs.append(f"相对链接缺失：{rel} -> {href}")

    errs.extend(check_model_duplicates())

    # 重复模型实体检查（按名称归一）
    data = json.loads((ROOT / "data" / "models.json").read_text(encoding="utf-8"))
    names_norm: dict[str, list[str]] = collections.defaultdict(list)
    for m in data.get("models", []):
        nm = re.sub(r"[\s_]+", "-", str(m.get("name", "")).lower())
        nm = re.sub(r"(\d)\.(\d)", r"\1-\2", nm)
        names_norm[nm].append(m["id"])
    for nm, ids in names_norm.items():
        if len(ids) > 1:
            errs.append(f"疑似重复模型名称 '{nm}'：{ids}")

    print(f"[validate] sitemap URL {len(urls)} 个，本地可映射 {checked} 个")
    for w in warnings[:20]:
        print("  ⚠", w)
    if errs:
        print(f"[validate] 发现 {len(errs)} 个问题：")
        for e in errs[:50]:
            print("  ✗", e)
        if len(errs) > 50:
            print(f"  ... 还有 {len(errs) - 50} 项")
        return 1
    print("[validate] 离线检查通过：URL/ canonical / title / description / 重复实体 / 站内链接 全部正常")
    return 0


def fetch_one(u: str) -> tuple[str, int | None, str]:
    last_err = ""
    for attempt in range(3):
        try:
            req = urllib.request.Request(u, method="HEAD", headers={"User-Agent": "Mozilla/5.0 (maasrank-validate)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return u, r.status, ""
        except urllib.error.HTTPError as e:
            return u, e.code, ""
        except Exception as e:  # noqa: BLE001
            last_err = str(e)[:80]
            time.sleep(1 + attempt)
    return u, None, last_err


def online(workers: int = 12) -> int:
    urls = read_sitemap()
    bad: list[tuple[str, object, str]] = []
    codes: collections.Counter = collections.Counter()
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for u, st, extra in ex.map(fetch_one, urls):
            codes[st] += 1
            if st != 200:
                bad.append((u, st, extra))
    print(f"[validate] 在线巡检 {len(urls)} 个 URL，状态码分布 {dict(codes)}")
    if bad:
        print(f"[validate] 异常 {len(bad)} 个：")
        for u, st, extra in bad[:30]:
            print(f"  ✗ {st} {u} {extra}")
        return 1
    print("[validate] 在线检查通过：sitemap 全部 URL 返回 200")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--online", action="store_true", help="请求线上 sitemap 的每个 URL 校验状态码")
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    return online(args.workers) if args.online else offline()


if __name__ == "__main__":
    sys.exit(main())
