#!/usr/bin/env python3
"""把站点更新过的页面推送到百度搜索资源平台（普通收录 API）。

用法：
    BAIDU_PUSH_TOKEN=xxx python3 scripts/baidu_push.py
    BAIDU_PUSH_TOKEN=xxx python3 scripts/baidu_push.py --urls https://maasrank.com/ ...

说明：
- token 从环境变量 BAIDU_PUSH_TOKEN 读取（GitHub Actions 里放在仓库 Secret，禁止写进代码）。
- 默认取最近一次提交中变更的 HTML 页面（排除 noindex / 验证文件），按页面价值排序，
  每次最多推 10 条（未备案站点每日额度通常只有 10 条）。
- 推送失败只打印警告，不阻断数据更新与部署流程。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

SITE = "https://maasrank.com"
API = "http://data.zz.baidu.com/urls"
MAX_PER_RUN = 10

# 越靠前越优先占用每日额度
PRIORITY = [
    (r"^index\.html$", 0),
    (r"^pricing\.html$", 1),
    (r"^rank\.html$", 2),
    (r"^best/", 3),
    (r"^compare\.html$", 4),
    (r"^cost\.html$", 5),
    (r"^compare/", 6),
    (r"^providers/", 7),
    (r"^models/", 8),
    (r"^articles\.html$", 9),
    (r"^articles/", 10),
    (r"^report\.html$", 11),
    (r"^about\.html$", 12),
]


def git_changed_html() -> list[str]:
    """最近一次提交变更的 HTML 文件（相对仓库根目录）。"""
    for args in (["git", "diff", "--name-only", "HEAD~1", "HEAD"],
                 ["git", "show", "--name-only", "--pretty=format:", "HEAD"]):
        try:
            out = subprocess.run(args, capture_output=True, text=True, check=True).stdout
        except Exception:
            continue
        files = [f.strip() for f in out.splitlines() if f.strip().endswith(".html")]
        files = [f for f in files if os.path.exists(f)]
        if files:
            return files
    return []


def to_url(path: str) -> str | None:
    """仓库内 HTML 路径 → 线上 URL；跳过验证文件、404 与 noindex 页面。"""
    path = path.lstrip("./")
    base = os.path.basename(path)
    if base.startswith(("baidu_verify_", "google")) or base in ("404.html", "model.html"):
        return None
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return None
    if 'content="noindex' in text:
        return None
    if path == "index.html":
        return SITE + "/"
    return f"{SITE}/{path}"


def rank(url: str) -> int:
    path = url[len(SITE) + 1:]
    for pat, n in PRIORITY:
        if re.search(pat, path):
            return n
    return 99


def push(urls: list[str], token: str) -> dict:
    body = "\n".join(urls).encode("utf-8")
    req = urllib.request.Request(
        f"{API}?site={urllib.parse.quote(SITE, safe='')}&token={urllib.parse.quote(token)}",
        data=body,
        headers={"Content-Type": "text/plain"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    token = os.environ.get("BAIDU_PUSH_TOKEN", "").strip()
    if not token:
        print("BAIDU_PUSH_TOKEN 未配置，跳过百度推送")
        return 0

    args = sys.argv[1:]
    if args and args[0] == "--urls":
        urls = [u.strip() for u in args[1:] if u.strip()]
    else:
        urls = []
        for f in git_changed_html():
            u = to_url(f)
            if u:
                urls.append(u)

    urls = sorted(dict.fromkeys(urls), key=lambda u: (rank(u), u))[:MAX_PER_RUN]
    if not urls:
        print("本次没有需要推送的页面")
        return 0

    print(f"推送 {len(urls)} 条到百度：")
    for u in urls:
        print("  ", u)
    try:
        res = push(urls, token)
        print("百度返回：", json.dumps(res, ensure_ascii=False))
    except Exception as e:  # 推送失败不影响站点更新
        print(f"::warning::百度推送失败（已忽略，不阻断部署）：{e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
