#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MaaS Rank —— 榜单数据自动更新脚本
================================================
数据源（均为公开接口，无需密钥）：

  1. LMArena Elo（全球人类盲测 Elo）
     HuggingFace 数据集 lmarena-ai/leaderboard-dataset
     https://datasets-server.huggingface.co/rows?dataset=lmarena-ai/leaderboard-dataset&config=text&split=latest

  2. SuperCLUE 智能指数（中文能力）
     https://www.superclueai.com/data/generalboard/<月份>.xlsx   （例：2026年7月.xlsx）

  3. SuperCLUE 输入 / 输出价格（人民币 · 元/百万 tokens）
     https://www.superclueai.com/data/latency_and_price/<月份>_2.xlsx

用法：
  python scripts/fetch_data.py                 # 默认更新 data/models.json
  python scripts/fetch_data.py --dry-run       # 只打印变更，不写文件

行为设计：
  - 只更新「成功抓取且能匹配到模型」的字段；抓取失败 / 未匹配时保留旧值，
    因此任何数据源挂掉都不会破坏网站。
  - 字段被权威来源更新后，自动移除该字段的 est（估算）标记。
  - 无论抓取成功与否，退出码都为 0（文件读写失败除外），便于 CI 使用。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "models.json"
DIFF_FILE = ROOT / "data" / ".last_update.json"
HISTORY_FILE = ROOT / "data" / "history.json"
TIMEOUT = 25

# 历史快照仅归档以下字段（自动更新只涉及这几个指标）
HISTORY_FIELDS = ("id", "name", "elo", "superclue", "bench", "priceIn", "priceOut",
                  "priceCurrency", "priceSource", "priceCacheHit")

# 已确认采用的 SuperCLUE 口径切换（2026-11 新基准，经站点维护者确认）：
# 命中该期数时按新口径合并（维度整体替换、不再与旧口径混排），并在
# meta.basisChange / history.meta.breakpoints 留痕。切换当期未参加新基准
# 测评的模型会清除旧口径分数——旧分与新分不可比，保留会污染中文榜排序。
SC_BASIS_SWITCH_ACCEPT = "2026年11月"

# SuperCLUE 总排行榜中的六维子分列名（用于计算「综合能力分」= 可用子分均值）
# 每项可给多个候选表头：SuperCLUE 会改口径（2026-11 把「数学推理」改成「数理推理」、
# 去掉「科学推理/任务规划」、新增「超长上下文」），只认一个名字会导致维度缺失。
DIM_KEYS = [
    ("math", ("数学推理", "数理推理")),
    ("hallu", ("幻觉控制",)),
    ("science", ("科学推理",)),
    ("ifollow", ("精确指令遵循", "指令遵循")),
    ("coding", ("智能体编程", "编程")),
    ("plan", ("智能体任务规划", "任务规划")),
    ("longctx", ("超长上下文",)),  # 2026-11 新增维度，前端暂不展示，仅参与综合分
]

# ---------------------------------------------------------------------------
# 模型别名表：models.json 的 id -> 各数据源中的名称特征（子串匹配，忽略大小写）
# ---------------------------------------------------------------------------
MODEL_ALIASES = {
    "claude-opus-5":      ["claude opus 5", "claude-opus-5", "claude-opus-4-7"],
    "claude-opus-4.8":    ["claude opus 4.8", "claude-opus-4.8"],
    "claude-sonnet-4.6":  ["claude sonnet 4.6", "claude-sonnet-4.6"],
    "gpt-5.5":            ["gpt-5.5", "gpt 5.5"],
    "gpt-5.4":            ["gpt-5.4", "gpt 5.4"],
    "gemini-3.1-pro":     ["gemini-3.1-pro", "gemini 3.1 pro"],
    "gemini-3.5-flash":   ["gemini-3.5-flash", "gemini 3.5 flash"],
    "grok-4.5":           ["grok 4.5", "grok-4.5", "grok-4"],
    "llama-4-maverick":   ["llama 4 maverick", "llama-4-maverick"],
    "qwen3.8-max":        ["qwen3.8-max", "qwen3.8 max"],
    "qwen3.7-max":        ["qwen3.7-max", "qwen3.7 max"],
    "deepseek-v4-pro":    ["deepseek-v4-pro", "deepseek v4 pro"],
    "deepseek-v4-flash":  ["deepseek-v4-flash", "deepseek v4 flash"],
    "kimi-k3":            ["kimi-k3", "kimi k3", "kimi-k2.6"],
    "glm-5.2":            ["glm-5.2", "glm 5.2", "glm-5.1"],
    "doubao-seed-2.1-pro": ["doubao-seed-2.1-pro", "doubao seed 2.1", "doubao-seed-2.0-pro"],
    "ernie-5.1":          ["ernie 5.1", "ernie-5.1", "文心"],
    "mimo-v2.5-pro":      ["mimo-v2.5-pro", "mimo v2.5"],
    "minimax-m3":         ["minimax-m3", "minimax m3"],
    "hunyuan-hy3":        ["hy3", "混元"],
}

# SuperCLUE 已知的发布月份（前端写死的可选项），新月份上线后会更新 JS，因此脚本还会
# 动态往前推月份作为候选，取「最新可用」的一份。
SC_KNOWN_DATES = [
    "2026年7月", "2026年5月", "2026年3月", "2025年度测评", "2025年11月",
    "2025年9月", "2025年7月", "2025年5月", "2025年3月", "2024年12月",
    "2024年10月", "2024年8月", "2024年6月", "2024年4月", "2024年2月",
    "2023年12月", "2023年11月", "2023年10月", "2023年9月",
]

SC_BASE = "https://www.superclueai.com/data"
HF_DS = "https://datasets-server.huggingface.co/rows"


def hf_rows_url(dataset: str, config: str, split: str, offset: int, length: int) -> str:
    import urllib.parse as up

    return (
        f"{HF_DS}?dataset={up.quote(dataset)}&config={up.quote(config)}"
        f"&split={up.quote(split)}&offset={offset}&length={length}"
    )


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def http_get(url: str, retries: int = 2) -> bytes:
    """带重试的 GET，返回原始字节；彻底失败抛异常。

    强制不走系统代理：macOS 本机会把失效的系统代理注入 urllib
    （Connection refused），CI runner 本就无代理，禁用后行为不变。
    """
    last_err: Exception | None = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (MaaS-Rank updater)"})
            with opener.open(req, timeout=TIMEOUT) as resp:
                return resp.read()
        except Exception as e:  # noqa: BLE001
            last_err = e
            log(f"  ⚠ 第 {i + 1} 次请求失败: {e}")
    raise RuntimeError(f"GET {url} 失败: {last_err}")


def http_probe(url: str) -> str:
    """诊断用：请求一次并返回「HTTP 状态 + 响应体片段」，永不抛异常。

    http_get 的异常只带一句 "HTTP Error 503"，看不出到底是源站挂了、
    镜像限流、还是路径改了。把状态码和响应体前 160 字留下来，
    下次再停更时直接看 data/.last_update.json 就能定位。
    """
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (MaaS-Rank updater)"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            head = resp.read(64)
            return f"HTTP {resp.getcode()} | body前4字节={head[:4]!r}"
    except urllib.error.HTTPError as e:
        try:
            body = e.read(400).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        body = re.sub(r"\s+", " ", body).strip()[:160]
        return f"HTTP {e.code} | {body}"
    except Exception as e:  # noqa: BLE001
        return f"ERR {type(e).__name__} | {str(e)[:160]}"



def to_num(v) -> float | None:
    """把 Excel / JSON 里的值转成 float；'-'、None、空串返回 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("¥", "").replace("$", "")
    if s in ("", "-", "--", "None", "null"):
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


# ---------------------------------------------------------------------------
# 1. LMArena Elo —— HuggingFace datasets-server
# ---------------------------------------------------------------------------
def fetch_lmarena(as_of: str = "") -> tuple[dict[str, float], list[dict]]:
    """
    返回 (elo_map: {模型名小写: elo}, rows: 全量原始行)。失败返回 ({}, [])。

    数据获取策略（按顺序尝试）：
      1. Hub parquet 直载：huggingface.co → hf-mirror.com（国内镜像）
         /api/datasets/lmarena-ai/leaderboard-dataset/parquet/text/{latest|full}/0.parquet
         （datasets-server 的 /rows 接口对该数据集已不可用，2026-09 起持续失败，
          故改为直接下载官方 parquet 导出，pyarrow 解析，无 pandas 依赖）
      2. 兜底：datasets-server /rows 分页接口（历史行为，保留）
    """
    log("→ 抓取 LMArena Elo (HuggingFace lmarena-ai/leaderboard-dataset)")
    split = "full" if as_of else "latest"
    rows = fetch_lmarena_parquet(split, as_of)
    if not rows:
        log("  ⚠ parquet 下载失败，回退 datasets-server /rows 接口")
        elo_map, rows = fetch_lmarena_rows()
        return elo_map, rows
    elo_map = {r["name"]: r["rating"] for r in rows}
    log(f"  ✓ parquet 解析成功：{len(elo_map)} 个模型（overall 分类）")
    return elo_map, rows


LM_DS = "lmarena-ai/leaderboard-dataset"
LM_PARQUET_HOSTS = ["https://huggingface.co", "https://hf-mirror.com"]
LM_FULL_CACHE = "/tmp/lmarena_text_full.parquet"

# 本次运行中每条下载尝试的结果（成功/状态码/响应体片段）。
# 失败原因会写进 data/.last_update.json，CI 提交后可在仓库里直接追溯。
LM_DIAG: list[dict] = []


def probe_lm_repo_files() -> None:
    """全部下载路径失败时，列出 HF 仓库原始文件，供人工判断能否直读绕开转换任务。"""
    url = f"https://huggingface.co/api/datasets/{LM_DS}/tree/main?recursive=1"
    try:
        items = json.loads(http_get(url, retries=0))
        files = [f"{it.get('path')}({it.get('size')}B)"
                 for it in items if it.get("type") == "file"]
        LM_DIAG.append({"url": url, "result": f"{len(files)} 个文件: " + ", ".join(files[:12])})
    except Exception as e:  # noqa: BLE001
        LM_DIAG.append({"url": url, "result": f"ERR {type(e).__name__} | {str(e)[:120]}"})


def download_lm_repo_table(split: str):
    """直读 HF 仓库里的原始 parquet 文件（走 CDN，不依赖 datasets-server 转换任务）。

    仓库内实际存有 text/latest-00000-of-00001.parquet 等文件；而
    /api/datasets/.../parquet 是按需转换的产物。2026-11-13 该转换任务因
    「temporary spike in resource usage」被终止，接口直接返回 HTTP 400，
    但仓库原始文件依然可下载 —— 这条路径才是稳定的。
    """
    import io

    import pyarrow as pa
    import pyarrow.parquet as pq

    prefix = "latest-" if split == "latest" else "full-"
    list_url = f"https://huggingface.co/api/datasets/{LM_DS}/tree/main/text"
    try:
        items = json.loads(http_get(list_url, retries=0))
    except Exception as e:  # noqa: BLE001
        LM_DIAG.append({"url": list_url, "result": f"ERR {type(e).__name__} | {str(e)[:120]}"})
        return None

    files = sorted(
        it["path"] for it in items
        if it.get("type") == "file"
        and it["path"].rsplit("/", 1)[-1].startswith(prefix)
        and it["path"].endswith(".parquet")
    )
    if not files:
        LM_DIAG.append({"url": list_url,
                        "result": f"未找到 {prefix}*.parquet（目录内 {len(items)} 项）"})
        return None

    tables = []
    for p in files:
        for host in LM_PARQUET_HOSTS:
            url = f"{host}/datasets/{LM_DS}/resolve/main/{p}"
            try:
                b = http_get(url, retries=0)
                if b[:4] != b"PAR1":
                    LM_DIAG.append({"url": url, "result": f"非 parquet {b[:24]!r}"})
                    continue
                LM_DIAG.append({"url": url, "result": f"OK {len(b)}B"})
                tables.append(pq.read_table(io.BytesIO(b)))
                break
            except Exception as e:  # noqa: BLE001
                detail = http_probe(url)
                LM_DIAG.append({"url": url, "result": detail})
                log(f"  ⚠ {url} 下载失败：{e}｜探测：{detail}")
    if not tables:
        return None
    if len(tables) == 1:
        return tables[0]
    return pa.concat_tables(tables)


def fetch_lmarena_parquet(split: str, as_of: str = "") -> list[dict]:
    """下载 parquet 并解析为 [{name, org, license, rating}]；as_of 非空时取 ≤as_of 的最近一期。"""
    import io

    try:
        import pyarrow.parquet as pq
    except ImportError:
        log("  ✗ 缺少 pyarrow，无法解析 parquet（pip install pyarrow）")
        return []

    # 下载顺序（从最稳到最脆）：
    #   1. 仓库原始 parquet：text/<split>-*.parquet，走 CDN，不经过转换任务；
    #   2. datasets-server 的 /parquet 「按需转换」接口；
    #   3. 转换产物分支 refs/convert/parquet。
    paths = [
        f"/api/datasets/{LM_DS}/parquet/text/{split}/0.parquet",
        f"/datasets/{LM_DS}/resolve/refs%2Fconvert%2Fparquet/text/{split}/0000.parquet",
    ]
    table = None
    raw = None
    if as_of and os.path.exists(LM_FULL_CACHE):
        log(f"  使用缓存 full parquet：{LM_FULL_CACHE}")
        raw = open(LM_FULL_CACHE, "rb").read()
    if raw is None:
        table = download_lm_repo_table(split)
    if raw is None and table is None:
        for path in paths:
            for host in LM_PARQUET_HOSTS:
                url = host + path
                try:
                    raw = http_get(url, retries=0)
                    if raw[:4] != b"PAR1":
                        LM_DIAG.append({"url": url, "result": f"非 parquet 内容 {raw[:24]!r}"})
                        log(f"  ⚠ {url} 返回非 parquet 内容，跳过")
                        raw = None
                        continue
                    LM_DIAG.append({"url": url, "result": f"OK {len(raw)}B"})
                    if as_of:
                        try:
                            with open(LM_FULL_CACHE, "wb") as f:
                                f.write(raw)
                        except OSError:
                            pass  # 缓存写失败不影响主流程
                    break
                except Exception as e:  # noqa: BLE001
                    # 二次探测拿状态码与响应体，失败原因随 .last_update.json 落盘
                    detail = http_probe(url)
                    LM_DIAG.append({"url": url, "result": detail})
                    log(f"  ⚠ {url} 下载失败：{e}｜探测：{detail}")
                    raw = None
            if raw is not None:
                break

    if raw is None and table is None:
        probe_lm_repo_files()
        return []

    if table is None:
        try:
            table = pq.read_table(io.BytesIO(raw))
        except Exception as e:  # noqa: BLE001
            log(f"  ✗ parquet 解析失败：{e}")
            return []

    try:
        cols = {c: table.column(c).to_pylist()
                for c in ("model_name", "organization", "license", "rating",
                          "category", "leaderboard_publish_date")
                if c in table.column_names}
        if "leaderboard_publish_date" not in cols:
            cols["leaderboard_publish_date"] = [""] * table.num_rows
        names = cols["model_name"]
        out: list[dict] = []
        latest_seen = ""
        for i in range(table.num_rows):
            cat = str(cols["category"][i] or "").lower()
            if cat and cat != "overall":
                continue
            pub = str(cols["leaderboard_publish_date"][i] or "")[:10]
            if as_of:
                # full split 含历史多期：只保留 ≤as_of 的最近一期快照
                if pub > as_of:
                    continue
                if latest_seen and pub < latest_seen:
                    continue
                latest_seen = pub
            name = names[i]
            rating = to_num(cols["rating"][i])
            if name and rating is not None:
                out.append({
                    "name": str(name).lower().strip(),
                    "org": str(cols["organization"][i] or "").strip(),
                    "license": str(cols["license"][i] or "").strip(),
                    "rating": rating,
                    "pub": pub or latest_seen,
                })
        if as_of:
            log(f"  ✓ LMArena 历史快照选用：{latest_seen}（≤ {as_of} 的最近一期）")
        return out
    except Exception as e:  # noqa: BLE001
        log(f"  ✗ parquet 解析失败：{e}")
        return []


def fetch_lmarena_rows() -> tuple[dict[str, float], list[dict]]:
    """旧的 datasets-server /rows 分页抓取（兜底）。返回 (elo_map, rows)。"""
    out: dict[str, float] = {}
    rows: list[dict] = []
    try:
        offset, page_size = 0, 100
        while True:
            url = hf_rows_url(LM_DS, "text", "latest", offset, page_size)
            raw = http_get(url)
            data = json.loads(raw)
            page = data.get("rows", [])
            if not page:
                break
            for row in page:
                f = row.get("row", {})
                category = str(f.get("category", "")).lower()
                if category and category != "overall":
                    continue
                name = f.get("model_name") or f.get("model") or f.get("name")
                rating = to_num(f.get("rating") if f.get("rating") is not None else f.get("score"))
                if name and rating is not None:
                    key = str(name).lower().strip()
                    out[key] = rating
                    rows.append({
                        "name": key,
                        "org": str(f.get("organization") or "").strip(),
                        "license": str(f.get("license") or "").strip(),
                        "rating": rating,
                    })
            offset += len(page)
            if len(page) < page_size:
                break
    except Exception as e:  # noqa: BLE001
        log(f"  ✗ LMArena 抓取失败：{e}（保留旧 Elo）")
        return {}, []
    log(f"  ✓ 拿到 {len(out)} 个模型的 Elo（overall 分类）")
    return out, rows


# ---------------------------------------------------------------------------
# 2/3. SuperCLUE —— 总榜 xlsx + 价格 xlsx
# ---------------------------------------------------------------------------
def sc_candidate_dates(limit: int = 14) -> list[str]:
    """动态候选（从当前月往前推）+ 已知列表，去重保序。"""
    today = date.today()
    dyn = [f"{today.year}年{today.month}月"]
    y, m = today.year, today.month
    for _ in range(limit):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        dyn.append(f"{y}年{m}月")
    seen, out = set(), []
    for d in dyn + SC_KNOWN_DATES:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def sc_load_xlsx(url: str):
    """下载 xlsx 并用 openpyxl 解析；失败返回 None。"""
    import io

    import openpyxl

    try:
        raw = http_get(url)
        if raw[:2] != b"PK":
            log(f"  ⚠ {url} 不是有效 xlsx（可能是 404 页面），跳过")
            return None
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        return wb
    except Exception as e:  # noqa: BLE001
        log(f"  ⚠ 解析失败 {url}: {e}")
        return None


def sheet_to_rows(ws) -> list[list]:
    rows = []
    for row in ws.iter_rows(values_only=True):
        rows.append([cell for cell in row])
    return rows


def fetch_superclue() -> tuple[dict[str, dict], dict[str, dict], str]:
    """
    返回 (总榜: {模型名小写: {"total": 总分, "dims": {六维子分}}}, 价格, 数据月份)
    失败时返回空 dict。
    """
    scores: dict[str, dict] = {}
    prices: dict[str, dict] = {}
    used_date = ""
    for d in sc_candidate_dates():
        gb_url = f"{SC_BASE}/generalboard/{urllib.parse.quote(d)}.xlsx"
        wb = sc_load_xlsx(gb_url)
        if wb is None:
            continue
        # —— 总榜：取「总排行榜」sheet 的总分与六维子分（按表头定位，列序变化不破坏） ——
        try:
            sheet = wb["总排行榜"]
        except KeyError:
            wb.close()
            continue
        rows = sheet_to_rows(sheet)
        headers = [str(h).strip().lower() if h else "" for h in rows[0]]

        def col(keyword: str) -> int:
            for i, h in enumerate(headers):
                if keyword.lower() in h:
                    return i
            return -1

        i_name, i_total = col("模型名称"), col("总分")
        # 每个维度可能有多个候选表头（口径变更时兼容旧名）
        i_dims = {}
        for key, keywords in DIM_KEYS:
            for kw in keywords:
                idx = col(kw)
                if idx >= 0:
                    i_dims[key] = idx
                    break
        for r in rows[1:]:
            if i_name < 0 or len(r) <= i_name or not r[i_name]:
                continue
            key = str(r[i_name]).strip().lower()
            entry: dict = {"dims": {}}
            if i_total >= 0 and len(r) > i_total:
                t = to_num(r[i_total])
                if t is not None:
                    entry["total"] = t
            for k, i in i_dims.items():
                if i >= 0 and len(r) > i:
                    v = to_num(r[i])
                    if v is not None:
                        entry["dims"][k] = v
            if "total" in entry or entry["dims"]:
                scores[key] = entry
        wb.close()

        used_date = d
        break
    else:
        log("  ✗ SuperCLUE 智能指数所有候选月份均抓取失败（保留旧值）")

    # 价格表必须独立回溯：它并非按月稳定发布（2026-08 起 latency_and_price/ 下
    # 就没有新文件，最新可用仍是 2026年7月）。若跟着智能指数的月份走，
    # 会把 7 月的价格标成「2026年11月」—— 标注与实际来源不符。
    prices, price_date = fetch_sc_prices(sc_candidate_dates())
    log(f"  ✓ SuperCLUE 价格：{price_date or '无可用表'}（{len(prices)} 个模型）")
    return scores, prices, used_date, price_date


def fetch_sc_prices(candidates: list[str]) -> tuple[dict[str, dict], str]:
    """抓 SuperCLUE 价格表，返回 ({模型名: {priceIn, priceOut}}, 实际月份)。

    候选月份按「当月 → 往前」排列，返回第一个能打开的表的月份；
    一个都没有则返回 ({}, "")。
    """
    for d in candidates:
        for suffix in ("_2", "_1", ""):
            lp_url = f"{SC_BASE}/latency_and_price/{urllib.parse.quote(d + suffix)}.xlsx"
            wb2 = sc_load_xlsx(lp_url)
            if wb2 is None:
                continue
            prices: dict[str, dict] = {}
            try:
                sheet2 = wb2[wb2.sheetnames[0]]
                rows2 = sheet_to_rows(sheet2)
                if not rows2:
                    continue
                headers = [str(h).lower() if h else "" for h in rows2[0]]

                def col2(keyword: str) -> int:
                    for i, h in enumerate(headers):
                        if keyword in h:
                            return i
                    return -1

                i_in, i_out = col2("input"), col2("output")
                if i_in < 0 and i_out < 0:
                    continue
                for r in rows2[1:]:
                    name = r[0] if r else None
                    if not name:
                        continue
                    # 表头明确为「元/百万tokens」：SuperCLUE 价格一律是官方人民币报价
                    entry = prices.setdefault(str(name).strip().lower(),
                                              {"currency": "CNY"})
                    if i_in >= 0 and len(r) > i_in:
                        v = to_num(r[i_in])
                        if v is not None:
                            entry["priceIn"] = v
                    if i_out >= 0 and len(r) > i_out:
                        v = to_num(r[i_out])
                        if v is not None:
                            entry["priceOut"] = v
            finally:
                wb2.close()
            if prices:
                return prices, d
    return {}, ""


# ---------------------------------------------------------------------------
# 合并
# ---------------------------------------------------------------------------
# LMArena organization -> 厂商显示名；中国厂商集合（用于区域徽章）
ORG_NAMES = {
    "anthropic": "Anthropic", "openai": "OpenAI", "google": "Google",
    "alibaba": "阿里云", "meta": "Meta", "xai": "xAI", "deepseek": "DeepSeek",
    "zai": "智谱", "zhipu": "智谱", "baidu": "百度", "moonshot": "月之暗面",
    "xiaomi": "小米", "bytedance": "字节跳动", "minimax": "MiniMax",
    "mistral": "Mistral AI", "nvidia": "NVIDIA", "tencent": "腾讯",
    "meituan": "美团", "amazon": "Amazon", "thinky": "Thinky",
    "01-ai": "零一万物", "stepfun": "阶跃星辰",
}
CN_ORGS = {"alibaba", "deepseek", "zai", "zhipu", "baidu", "moonshot", "xiaomi",
           "bytedance", "minimax", "tencent", "meituan", "01-ai", "stepfun"}

# 专有名词段 -> 规范大小写（用于生成新模型展示名）
PROPER_NOUNS = {
    "claude": "Claude", "opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku",
    "gpt": "GPT", "chatgpt": "ChatGPT", "gemini": "Gemini", "gemma": "Gemma",
    "qwen": "Qwen", "deepseek": "DeepSeek", "kimi": "Kimi", "glm": "GLM",
    "grok": "Grok", "llama": "Llama", "mistral": "Mistral", "minimax": "MiniMax",
    "ernie": "ERNIE", "mimo": "MiMo", "doubao": "Doubao", "hunyuan": "混元",
    "hy": "混元", "nova": "Nova", "nemotron": "Nemotron", "muse": "Muse",
    "spark": "Spark", "longcat": "LongCat", "nvidia": "NVIDIA", "moonshot": "Moonshot",
    "xai": "xAI", "openai": "OpenAI", "amazon": "Amazon", "gemma": "Gemma",
}

# LMArena 模型名的「档位/状态/快照」剥离规则（用于家族归并：同一模型的
# -high/-max/-thinking/-preview/日期快照等变体合并为一个条目，取 Elo 最高者）
STRIP_RE = [
    re.compile(r"\s*\([^)]*\)"),        # gemini-3-flash (thinking-minimal)（连同前导空格）
    re.compile(r"-\d{8}"),              # 20251101 日期快照
    re.compile(r"-\d{2}-\d{2}-\d{2}"),  # 26-02-10 日期快照（三位，须先于 MM-DD 规则）
    re.compile(r"-\d{2}-\d{2}$"),       # 12-10 日期快照（两位 MM-DD，锚定结尾避免误伤版本号）
    re.compile(r"-\d{4}"),              # 0110 / 2507 月日快照
    re.compile(r"-\d{1,3}k"),           # -32k 上下文档位
    re.compile(r"-latest"),
    re.compile(r"-(?:high|xhigh|max|medium|lite|low|thinking|reasoning|preview|beta\d*|exp)(?=-|$)"),
]


def normalize_family(name: str) -> str:
    """把 LMArena 模型名归并到「家族主干」：循环剥离档位/状态/日期快照后缀。

    空白/下划线统一折叠为连字符——LMArena 会在 "Kimi K3" / "Kimi-K3" 两种
    写法之间切换，不归一的话同一次改名就会生成一条重复条目（2026-11 实测
    产生 173 个重复，需要 scripts/dedupe_models.py 一次性迁移清理）。
    """
    key = str(name).lower().strip()
    key = re.sub(r"[\s_]+", "-", key)
    for _ in range(6):
        new = key
        for rx in STRIP_RE:
            new = rx.sub("", new)
        new = re.sub(r"-+", "-", new).strip("- ").strip()
        if new == key:
            break
        key = new
    return key


def canon_id(s: str) -> str:
    """宽松规范化：忽略大小写与分隔符（含小数点），用于模型名匹配。

    注意必须同时去掉 "."：LMArena 会把 "claude-opus-4-6" 写成 "claude opus 4.6"，
    若保留点号则两者规范形不同，会被误判为两个模型并重复收录。
    """
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", str(s).lower())


def pretty_name(key: str) -> str:
    """家族主干 -> 展示名：claude-opus-5 -> Claude Opus 5；claude-opus-4-6 -> Claude Opus 4.6。"""
    # 把 "4-6" 这类版本号断句合并为 "4.6"，但避免误伤 "4-31b" 等参数量命名
    text = re.sub(r"(\d+)-(\d+)(?!\w)", r"\1.\2", key)
    parts = [p for p in text.split("-") if p]
    out = []
    for p in parts:
        if p in PROPER_NOUNS:
            out.append(PROPER_NOUNS[p])
        elif p[:1].isdigit():
            out.append(p)
        else:
            out.append(p[:1].upper() + p[1:])
    return " ".join(out)


def merge_families(rows: list[dict]) -> dict[str, dict]:
    """家族归并：同一家族保留 Elo 最高的条目（附带 org/license/展示名）。"""
    fam: dict[str, dict] = {}
    for r in rows:
        key = normalize_family(r["name"])
        cur = fam.get(key)
        if cur is None or r["rating"] > cur["rating"]:
            fam[key] = {
                "name": key,
                "display": pretty_name(key),
                "org": r["org"],
                "license": r["license"],
                "rating": r["rating"],
            }
    return fam


def match_model(src_name: str, mid: str) -> bool:
    """判断数据源模型名是否对应 models.json 中的 id。

    忽略分隔符差异（"Kimi K3" ≡ "Kimi-K3"），避免 LMArena 改名称风格时
    同一个模型匹配失败、被当作新模型重复收录。
    """
    n = canon_id(src_name)
    for alias in MODEL_ALIASES.get(mid, []):
        a = canon_id(alias)
        if not a:
            continue
        pos = n.find(a)
        while pos != -1:
            end = pos + len(a)
            nxt = n[end:end + 1]
            # 版本号边界：kimi-k3 不应匹配 Kimi-K3.1-Pro，minimax-m3 不应匹配 M3.1
            if not (a[-1:].isdigit() and (nxt == "." or nxt.isdigit())):
                return True
            pos = n.find(a, pos + 1)
    # 兜底：id 本身的规范形
    a = canon_id(mid)
    if a and a in n:
        end = n.find(a) + len(a)
        nxt = n[end:end + 1]
        if not (a[-1:].isdigit() and (nxt == "." or nxt.isdigit())):
            return True
    return False


def apply_updates(models, elo_map, families, scores, prices,
                  sc_date: str = "", price_date: str = "",
                  official: dict | None = None) -> tuple[list[str], set[str], bool, bool]:
    changed: list[str] = []
    covered: set[str] = set()  # 已被现有模型消费的家族键（避免重复新增）
    missing_dims: set[str] = set()  # 本月 SuperCLUE 未提供的维度（口径变更留痕）
    n_elo = n_sc = n_price = n_official = 0

    # —— SuperCLUE 口径突变检测 ——
    # SuperCLUE 换测评口径时会同时改维度列名和分数分布（2026-11：数学推理→数理推理、
    # 去掉科学推理/任务规划、同模型总分从 72 掉到 43）。新旧尺度混排会让「中文能力」
    # 榜失去可比性，所以差异过大时整期不合并，只保留 LMArena 更新。
    shifts = []
    for src_name, e in scores.items():
        total = e.get("total")
        if total is None:
            continue
        for m in models:
            if m.get("superclue") is not None and match_model(src_name, m["id"]):
                shifts.append(total - m["superclue"])
                break
    skip_sc = bool(shifts) and abs(statistics.median(shifts)) > 15
    basis_switched = False
    if skip_sc and sc_date == SC_BASIS_SWITCH_ACCEPT:
        # 维护者已确认采用新口径：切换当期正常合并，历史断点由 main() 记录。
        skip_sc = False
        basis_switched = True
        log(f"  ◆ 已确认采用 SuperCLUE {sc_date} 新评分口径"
            f"（同模型分差中位 {statistics.median(shifts):+.1f}），"
            f"本期起切换，维度整体替换，历史标注断点")
    elif skip_sc:
        log(f"  ⚠ SuperCLUE {sc_date or '本期'} 疑似更换评分口径"
            f"（同模型分差中位 {statistics.median(shifts):+.1f}），"
            f"本期中文能力与六维数据不合并，沿用上期值")
    sc_updated_ids: set[str] = set()
    for m in models:
        mid = m["id"]
        # Elo
        hit = False
        for src_name, v in elo_map.items():
            if match_model(src_name, mid):
                new_v = round(v)
                old = m.get("elo")
                if old != new_v:
                    m["elo"] = new_v
                    changed.append(f"{mid}.elo {old}→{new_v}")
                m.get("est", {}).pop("elo", None)
                hit = True
                covered.add(normalize_family(src_name))
                break
        if not hit:
            # 未走别名时，尝试家族键直接匹配（全量同步新增的条目 id 即家族主干）
            fam = families.get(mid)
            if fam:
                new_v = round(fam["rating"])
                old = m.get("elo")
                if old != new_v:
                    m["elo"] = new_v
                    changed.append(f"{mid}.elo {old}→{new_v}")
                m.get("est", {}).pop("elo", None)
                hit = True
                covered.add(mid)
        if hit:
            n_elo += 1

        # SuperCLUE 智能指数 + 六维子分 + 综合能力分
        hit_sc = False
        for src_name, e in ([] if skip_sc else scores.items()):
            if match_model(src_name, mid):
                total = e.get("total")
                if total is not None:
                    new_v = round(total, 2)
                    old = m.get("superclue")
                    if old != new_v:
                        m["superclue"] = new_v
                        changed.append(f"{mid}.superclue {old}→{new_v}")
                    m.get("est", {}).pop("superclue", None)
                dims = e.get("dims") or {}
                if dims:
                    # 口径切换当期：新基准维度整体替换（旧口径子分与新口径不可比，
                    # 与旧值混排会让雷达图同时出现两套标准）；平时仍合并不覆盖，
                    # 避免 SuperCLUE 某月只给部分维度时已有维度凭空丢失。
                    if basis_switched:
                        merged = {k: round(v, 2) for k, v in dims.items()}
                    else:
                        merged = dict(m.get("dims") or {})
                        merged.update({k: round(v, 2) for k, v in dims.items()})
                    if merged != m.get("dims"):
                        m["dims"] = merged
                    missing_dims.update(k for k, _ in DIM_KEYS if k not in dims)
                    m.get("est", {}).pop("dims", None)
                    vals = [v for v in merged.values() if v is not None]
                    if vals:
                        b = round(sum(vals) / len(vals), 2)
                        old = m.get("bench")
                        if old != b:
                            m["bench"] = b
                            changed.append(f"{mid}.bench {old}→{b}")
                        m.get("est", {}).pop("bench", None)
                hit_sc = True
                sc_updated_ids.add(mid)
                break
        if hit_sc:
            n_sc += 1

        # SuperCLUE 价格（表头为「元/百万tokens」，官方人民币报价，带 CNY 标记；
        # 海外模型价格不来自该表，保留美元口径）
        hit_pr = False
        for src_name, e in prices.items():
            if match_model(src_name, mid):
                for field in ("priceIn", "priceOut"):
                    if field in e:
                        new_v = round(e[field], 2)
                        old = m.get(field)
                        if old != new_v:
                            m[field] = new_v
                            changed.append(f"{mid}.{field} {old}→{new_v}")
                        m.get("est", {}).pop(field, None)
                if m.get("priceCurrency") != "CNY":
                    m["priceCurrency"] = "CNY"
                # 每个模型单独记价格核验月份：将来逐模型核价时，
                # 表格里的「xx月」角标才能各自准确，而不是全站一个日期。
                if price_date:
                    m["priceDate"] = price_date
                hit_pr = True
                break
        if hit_pr:
            n_price += 1

        # 官网直采价：优先级最高，覆盖 SuperCLUE 表（官网价以当天页面为准，
        # 且带真实缓存命中价；未映射的官网新模型不在此处，仍走 SuperCLUE 兜底）
        e_off = (official or {}).get(mid)
        if e_off:
            for field in ("priceIn", "priceOut", "priceCacheHit"):
                v = e_off.get(field)
                if v is not None and m.get(field) != v:
                    changed.append(f"{mid}.{field} {m.get(field)}→{v}")
                    m[field] = v
                    m.get("est", {}).pop(field, None)
            m["priceCurrency"] = e_off.get("priceCurrency", "CNY")
            m["priceSource"] = e_off.get("priceSource", "官网")
            m["priceDate"] = e_off.get("priceDate") or m.get("priceDate")
            m["priceNote"] = e_off.get("priceNote")
            n_official += 1

        # 清理空 est
        if m.get("est") == {}:
            m.pop("est", None)

    log(f"  ✓ 匹配更新：Elo {n_elo} 个模型，中文能力 {n_sc} 个模型，价格 {n_price} 个模型，官网直采 {n_official} 个")
    if basis_switched:
        # 切换当期未参加新基准测评的模型：旧口径分数不可比，清除而非保留，
        # 避免中文榜出现「旧口径高分」压过「新口径低分」的假排序。
        cleared = 0
        for m in models:
            if m["id"] not in sc_updated_ids and m.get("superclue") is not None:
                changed.append(f"{m['id']}.superclue 清除旧口径值 {m['superclue']}")
                for k in ("superclue", "dims", "bench"):
                    m.pop(k, None)
                    m.get("est", {}).pop(k, None)
                if m.get("est") == {}:
                    m.pop("est", None)
                cleared += 1
        if cleared:
            log(f"  ◆ 口径切换：清除 {cleared} 个未参加新基准测评模型的旧口径分数")
    if missing_dims:
        labels = {k: (ks[-1] if isinstance(ks, tuple) else ks) for k, ks in DIM_KEYS}
        names = "、".join(labels.get(k, k) for k in sorted(missing_dims))
        log(f"  ⚠ SuperCLUE 本月未提供维度：{names}（沿用上期值，综合分按现有维度计算）")
    if changed:
        log("  变更明细：")
        for c in changed:
            log(f"    - {c}")
    else:
        log("  数据无变化")
    return changed, covered, skip_sc, basis_switched


def sync_new_models(models: list[dict], families: dict[str, dict], covered: set[str]) -> int:
    """把 LMArena 上有、但 models.json 未收录的模型家族追加为条目。返回新增数。"""
    existing = {canon_id(m["id"]) for m in models}
    added = 0
    for key, fam in families.items():
        if key in covered or canon_id(key) in existing:
            continue
        org = fam["org"]
        provider = ORG_NAMES.get(org) or (org.title() if org else "其他")
        elo = round(fam["rating"])
        models.append({
            "id": key,
            "name": fam["display"],
            "provider": provider,
            "region": "china" if org in CN_ORGS else "overseas",
            "open": bool(fam["license"] and fam["license"].lower() != "proprietary"),
            "elo": elo,
            "desc": f"来自 {provider} 的模型，竞技场 Elo {elo} 分。数据每周自动更新。",
        })
        added += 1
    return added


def main() -> int:
    ap = argparse.ArgumentParser(description="MaaS Rank 数据自动更新")
    ap.add_argument("--data", default=str(DATA_FILE), help="models.json 路径")
    ap.add_argument("--dry-run", action="store_true", help="只打印变更不写文件")
    ap.add_argument("--as-of", dest="as_of", default="",
                    help="补历史用：只用 LMArena 该日期（含）之前的最近一期快照，如 2026-10-05")
    ap.add_argument("--date", dest="run_date", default="",
                    help="补历史用：覆盖快照日期（写入 meta.updated / .last_update.json），如 2026-10-05")
    args = ap.parse_args()

    data_path = Path(args.data)
    if not data_path.exists():
        log(f"✗ 找不到数据文件：{data_path}")
        return 1
    with open(data_path, encoding="utf-8") as f:
        data = json.load(f)
    meta = data["meta"]

    today = args.run_date or date.today().isoformat()
    diff = {"updated": today, "sources": {}, "changes": []}

    # 1) LMArena
    elo_map, lm_rows = fetch_lmarena(as_of=args.as_of)
    diff["sources"]["lmarena"] = {"ok": bool(elo_map), "count": len(elo_map)}
    if not elo_map and LM_DIAG:
        # 只在失败时留痕：正常更新不必让摘要文件变吵
        diff["sources"]["lmarena"]["diag"] = LM_DIAG[-6:]
    families = merge_families(lm_rows)

    # 2/3) SuperCLUE
    sc_scores, sc_prices, used_date, price_date = fetch_superclue()
    diff["sources"]["superclue"] = {
        "ok": bool(sc_scores),
        "count": len(sc_scores),
        "date": used_date,
        "price_count": len(sc_prices),
        "price_date": price_date,
    }

    # 4) 官网直采价（可选增强：单个厂商失败不影响其他厂商，也不阻塞本次更新）
    official, official_date, official_reports = {}, "", []
    try:
        import official_prices
        official, official_reports = official_prices.fetch_all()
        if official:
            official_date = next(iter(official.values()))["priceDate"]
        for r in official_reports:
            if r["ok"]:
                log(f"  ✓ 官网直采[{r['source']}]：{r['count']} 个条目")
            else:
                log(f"  ⚠ 官网直采[{r['source']}]失败（该厂商价格回退 SuperCLUE 表）：{r['error']}")
        log(f"  ✓ 官网直采合计：{len(official)} 个模型条目（{official_date or '无'}）")
    except Exception as e:  # noqa: BLE001
        log(f"  ⚠ 官网直采失败，价格回退 SuperCLUE 表：{e}")
    diff["sources"]["official"] = {"ok": bool(official), "count": len(official),
                                   "date": official_date, "reports": official_reports}

    # 合并（注意：apply_updates 会原地修改 models，因此先保留更新前快照用于历史归档）
    prev_snapshot = {
        "date": meta.get("updated", ""),
        "models": [
            {k: m.get(k) for k in HISTORY_FIELDS}
            for m in data["models"]
        ],
    }
    changes, covered, sc_skipped, sc_basis_switched = apply_updates(
        data["models"], elo_map, families, sc_scores, sc_prices,
        sc_date=used_date, price_date=price_date, official=official)
    if sc_skipped:
        # 抓到了新一期但口径不可比，明确标记「未采用」，避免元数据误报成已更新
        diff["sources"]["superclue"]["applied"] = False
        diff["sources"]["superclue"]["note"] = "评分口径变更，本期未合并（沿用上期值）"
    elif sc_basis_switched:
        diff["sources"]["superclue"]["applied"] = True
        diff["sources"]["superclue"]["basis_switch"] = {
            "to": used_date, "note": "已确认采用新评分口径"}
    else:
        diff["sources"]["superclue"]["applied"] = bool(sc_scores)
    n_added = sync_new_models(data["models"], families, covered)
    if n_added:
        changes.append(f"+新增 {n_added} 个模型（家族归并后 LMArena 全量同步）")
        log(f"  ✓ 新增 {n_added} 个模型，当前共 {len(data['models'])} 个")
    # 去重兜底：若数据源仍以不同命名风格（空格/点号/连字符）带来同一实体，直接合并
    try:
        import dedupe_models as _dedupe
        merged_models, merged_pairs = _dedupe.dedupe_model_list(data["models"])
        if merged_pairs:
            data["models"] = merged_models
            for mk, mids in merged_pairs:
                changes.append(f"合并重复模型：{mk}（{' + '.join(mids)}）")
            log(f"  ✓ 去重合并 {len(merged_pairs)} 组重复模型，当前共 {len(data['models'])} 个")
    except Exception as e:  # noqa: BLE001
        log(f"  ⚠ 去重步骤失败（不影响本次更新）：{e}")
    # 自动生成的简介里可能还留着上一期的 Elo 数字，随本次数据一起刷新
    for m in data["models"]:
        d = m.get("desc") or ""
        if re.match(r"^来自.+的模型，竞技场 Elo", d) and m.get("elo") is not None and "竞技场 Elo" in d:
            elo_txt = str(int(m["elo"])) if float(m["elo"]).is_integer() else str(m["elo"])
            m["desc"] = re.sub(r"竞技场 Elo [0-9.]+ 分", f"竞技场 Elo {elo_txt} 分", d, count=1)
    # 按 Elo 降序重排（前端自行排序不受影响，仅便于人工审阅与快照对比）
    data["models"].sort(
        key=lambda m: m.get("elo") if m.get("elo") is not None else -1, reverse=True)
    diff["changes"] = changes

    # Elo 的实际数据期（parquet 行内 leaderboard_publish_date，不是抓取日期）
    lm_pub = max((str(r.get("pub") or "") for r in lm_rows), default="")

    # meta 更新（仅当确有数据变化时，避免空跑产生无意义提交）
    if changes:
        meta["updated"] = today
        meta["lastAutoUpdate"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 摘要文案必须逐项写实际数据期：快照日 ≠ 各指标的数据日，
        # 混为一谈会让人误以为「2026-11 快照」就等于「11 月的数据」。
        sources_note = []
        if elo_map:
            sources_note.append(f"Elo 来自 LMArena（数据期 {lm_pub or today}）")
        if sc_scores and not sc_skipped:
            if sc_basis_switched:
                sources_note.append(
                    f"中文能力已切换为 SuperCLUE {used_date} 新评分口径（与此前数值不可直接对比）")
            else:
                sources_note.append(f"中文能力来自 SuperCLUE（{used_date}）")
        elif sc_scores:
            sources_note.append(f"中文能力沿用上期（SuperCLUE {used_date} 换口径未合并）")
        if sc_prices and price_date:
            priced_n = sum(1 for m in data["models"]
                           if m.get("priceIn") is not None or m.get("priceOut") is not None)
            n_off = sum(1 for m in data["models"] if m.get("priceSource") == "官网")
            n_legacy = max(priced_n - n_off, 0)
            if n_off and official_date:
                sources_note.append(
                    f"API 价格 {priced_n} 款有公开定价（其中 {n_off} 款官网直采/核录，核验于 {official_date}；"
                    f"{n_legacy} 款沿用 SuperCLUE {price_date} 价格表）")
            else:
                sources_note.append(f"价格核验于 {price_date}")
        if sources_note:
            meta["note"] = "榜单数据自动更新：" + "；".join(sources_note) + "；未抓取到的字段保留上次快照。"

    # 字段级数据日期与来源标注（前端「数据说明」逐字段展示，读者可知每个
    # 指标用的是哪一期数据、是实测还是官方口径）
    prev_fi = meta.get("fieldInfo") or {}
    fi = {
        "elo": {"label": "竞技场 Elo", "source": "LMArena 全球盲测投票",
                "date": lm_pub or (prev_fi.get("elo", {}).get("date") or today),
                "kind": "实测"},
        "context": {"label": "上下文窗口", "source": "厂商公开资料（人工整理）",
                    "date": prev_fi.get("context", {}).get("date") or "随官方发布更新",
                    "kind": "官方"},
        "speed": {"label": "输出速度", "source": "公开评测汇总（部分估算）",
                  "date": prev_fi.get("speed", {}).get("date") or today,
                  "kind": "估算"},
    }
    if not sc_skipped and sc_scores:
        fi["superclue"] = {"label": "中文能力（SuperCLUE 智能指数）",
                           "source": "SuperCLUE 公开测评",
                           "date": used_date, "kind": "实测"}
        fi["dims"] = {"label": "六维子分 / 综合能力分", "source": "SuperCLUE 分项测评",
                      "date": used_date, "kind": "实测"}
        if sc_basis_switched:
            fi["superclue"]["note"] = (
                f"{used_date} 起采用新评分口径，与此前各期数值不可直接对比")
            fi["dims"]["note"] = (
                "新基准维度已整体替换（2026-11 起「数理推理」替代「数学推理」，"
                "部分维度停更），综合分按新基准可用子分计算")
    else:
        # 口径变更未合并：沿用上次标注并注明
        for k in ("superclue", "dims"):
            old = prev_fi.get(k)
            if old:
                fi[k] = dict(old)
                fi[k]["note"] = "本期未合并，沿用上次数据"
    # 价格标注与智能指数解耦：只按「实际抓到的是哪个月的表」标注。
    # 价格表 2026-08 起停更，若跟着智能指数标成当期，属于错误标注。
    # 官网直采的模型以当天页面为准，其余仍按 SuperCLUE 表月份标注。
    n_official = sum(1 for m in data["models"] if m.get("priceSource") == "官网")
    n_priced = sum(1 for m in data["models"]
                   if m.get("priceIn") is not None or m.get("priceOut") is not None)
    n_legacy = max(n_priced - n_official, 0)
    if sc_prices and price_date:
        fi["price"] = {"label": "API 价格",
                       "source": "国产模型：SuperCLUE 价格库（元/百万tokens，官方人民币报价）；"
                                 "海外模型：厂商官方美元定价，按 $1≈¥7.2 折算展示",
                       "date": price_date, "kind": "官方"}
        if n_official and official_date:
            fi["price"]["date"] = official_date
            fi["price"]["source"] = (
                f"{n_priced} 款有公开定价：{n_official} 款官网直采（当日核验，取官方刊例价，口径见各模型价格说明）；"
                f"{n_legacy} 款沿用 SuperCLUE 价格库（元/百万tokens，官方人民币报价）；"
                "海外模型及部分国内厂商（小米、MiniMax、阶跃星辰等）官网以美元计价，折合人民币统一按 $1≈¥7.2 折算展示")
            fi["price"]["note"] = (
                f"{n_priced} 款有公开定价：{n_official} 款官网直采（当日核验）+ "
                f"{n_legacy} 款沿用 SuperCLUE {price_date} 价格表")
            fi["price"]["stale"] = False
        elif used_date and price_date != used_date:
            fi["price"]["note"] = f"价格表自 {price_date} 后未再发布，沿用该月数据"
            fi["price"]["stale"] = True
        fi["price"]["coverage"] = {
            "priced": n_priced,
            "total": len(data["models"]),
        }
    else:
        old = prev_fi.get("price")
        if old:
            fi["price"] = dict(old)
            fi["price"]["note"] = "本期未抓取，沿用上次数据"
    meta["fieldInfo"] = fi

    # 口径切换断点：前端（模型页/数据说明）据此提示「自该期起数值不可比」；
    # history.meta.breakpoints 供后续趋势图画断点线使用。
    if sc_basis_switched:
        meta["basisChange"] = {
            "field": "superclue",
            "date": today,
            "period": used_date,
            "fromPeriod": (prev_fi.get("superclue") or {}).get("date", ""),
            "note": f"SuperCLUE 自 {used_date} 起采用新评分口径（维度与分数分布均有变化），"
                    "新旧数值不可直接对比。",
        }
        if changes:
            log(f"  ◆ 已记录口径切换断点：{prev_fi.get('superclue', {}).get('date', '?')} → {used_date}")

    if args.dry_run:
        log(f"（dry-run）共 {len(changes)} 处变更，未写文件。")
        return 0

    tmp = data_path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(data_path)
    with open(DIFF_FILE, "w", encoding="utf-8") as f:
        json.dump(diff, f, ensure_ascii=False, indent=2)
    log(f"✓ 已写入 {data_path}")
    log(f"✓ 已写入变更摘要 {DIFF_FILE}")

    # 上期快照（用于首页「最新榜单变化」摘要卡片做对比）
    # 仅在数据确有变化、且「更新前的那一期不是今天」时写入。
    # 同一天可能更新多次（例如上午修数据源、下午修价格）：第二次更新前的状态
    # 本身就是今天的结果，若照常写入 prev，首页会变成「2026-11-13 → 2026-11-13」，
    # 真正的周变化（相对 11-10）就丢了。
    same_day_rerun = prev_snapshot["date"] == today
    if changes and not same_day_rerun:
        prev_path = ROOT / "data" / "prev.json"
        prev_tmp = prev_path.with_suffix(".json.tmp")
        with open(prev_tmp, "w", encoding="utf-8") as f:
            json.dump({"date": prev_snapshot["date"], "models": prev_snapshot["models"]},
                      f, ensure_ascii=False, indent=2)
        prev_tmp.replace(prev_path)
        log(f"✓ 已保存上周快照 {prev_path}（{len(prev_snapshot['models'])} 个模型）")
    elif changes:
        log("  同日重复更新，保留上期快照（不覆盖 prev.json）")
    else:
        log("  数据无变化，保留上期快照（不覆盖 prev.json）")

    # 历史快照归档：把「更新前」的榜单写入 history.json，供周报页对比展示。
    # 同日重复更新时跳过（那一期就是今天的中间状态，归档会多出一条同日期快照）。
    if changes and not same_day_rerun:
        history: dict = {"meta": {"count": 0, "generated": ""}, "snapshots": []}
        if HISTORY_FILE.exists():
            try:
                with open(HISTORY_FILE, encoding="utf-8") as f:
                    history = json.load(f)
            except Exception:  # noqa: BLE001
                log("  ⚠ history.json 读取失败，按空历史重建")
        snaps = history.setdefault("snapshots", [])
        if snaps and snaps[-1].get("date") == prev_snapshot.get("date"):
            snaps[-1] = prev_snapshot
        else:
            snaps.append(prev_snapshot)
        history["meta"] = {"count": len(snaps), "generated": today}
        # 口径切换断点写入历史元数据：下一期快照（新口径首期）之前的分界点。
        # 趋势图据此在曲线上标注「该点之后数值不可比」。
        if sc_basis_switched:
            bps = history["meta"].setdefault("breakpoints", [])
            bp = {"date": today, "field": "superclue",
                  "note": f"SuperCLUE {used_date} 新口径启用，此后数值与此前不可比"}
            if not bps or bps[-1] != bp:
                bps.append(bp)
        htmp = HISTORY_FILE.with_suffix(".json.tmp")
        with open(htmp, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
        htmp.replace(HISTORY_FILE)
        log(f"✓ 已归档历史快照 {len(snaps)} 期 → {HISTORY_FILE}")
    elif changes:
        log("  同日重复更新，不重复归档历史快照")
    return 0


if __name__ == "__main__":
    sys.exit(main())
