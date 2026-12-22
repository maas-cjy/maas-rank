#!/usr/bin/env python3
"""一次性迁移：合并 models.json 中因 LMArena 名称风格变更（空格↔连字符）产生的重复条目。

合并规则：
- 规范键 = 小写、空白/下划线折叠为连字符、压缩重复连字符
- 同规范键的多条合并为一条：优先保留 id 已是规范形（连字符形）的条目；
  字段取并集（缺失字段从重复条目补齐），Elo 取最新（数值较大者）
- 被合并条目的 id 与展示名写入 aliases，前端 model.html 旧链接自动跳转
- 同步处理 history.json / prev.json 快照中的重复模型行

用法：python3 scripts/dedupe_models.py [--dry-run]
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FIELDS = ("elo", "superclue", "priceIn", "priceOut", "context", "speed",
          "bench", "dims", "release", "desc", "provider", "region", "open")


# 同一实体、不同命名的显式合并（别名 id -> 规范 id）
MERGE_ALIASES = {
    "hy3": "hunyuan-hy3",
    # LMArena 名称风格遗留：空格/词序/前缀不同但同厂商同模型
    "llama 3.3 nemotron super 49b v1.5": "nvidia-llama-3.3-nemotron-super-49b-v1.5",
    "llama 3.3 nemotron super 49b v1": "llama-3.3-nemotron-49b-super-v1",
    # 稳定版与 preview 版同分同价，归并到正式版本
    "gemini 3.1 pro preview": "gemini-3.1-pro",
    # 无版本号的旧条目归并到 1.3
    "muse-spark": "muse-spark-1.3",
    # 同模型的量化/精度部署版本（同分同价）归并到基础模型，避免榜单中重复占位
    "nvidia-nemotron-3-ultra-550b-a55b-nvfp4": "nvidia-nemotron-3-ultra-550b-a55b",
    "nvidia-nemotron-3.5-super-vl-120b-a12b-nvfp4": "nvidia-nemotron-3.5-super-vl-120b-a12b",
    "nvidia-nemotron-3-nano-30b-a3b-bf16": "nvidia-nemotron-3-nano-30b-a3b",
    "nvidia-nemotron-3.5-lightning-30b-a3b-nvfp4": "nvidia-nemotron-3.5-lightning-30b-a3b",
    "llama-3.1-405b-instruct-bf16": "llama-3.1-405b-instruct",
    # 上游重新抓回的裸名条目（无比价）与已收录版本同分同名
    "command-a": "command-a-03",
}


def canon(s: str) -> str:
    """归一键：空白/下划线→连字符，数字间的点号也折叠为连字符。

    这样 "claude opus 4.6" / "claude-opus-4.6" / "claude-opus-4-6"
    都会归到 "claude-opus-4-6"；同时保留 "+" 等符号，避免把
    "command-r+" 与 "command-r" 这类真正不同的型号误合并。
    """
    s = str(s).lower().strip()
    s = re.sub(r"[\s_]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    s = re.sub(r"(\d)\.(\d)", r"\1-\2", s)
    return s


def api_style(mid: str) -> int:
    """规范 API 形态（纯小写字母数字与连字符）优先于带空格/下划线/点号的写法。"""
    return 1 if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", mid) else 0


def completeness(m: dict) -> int:
    n = 0
    for f in FIELDS:
        v = m.get(f)
        if v is not None and v != {} and v != "":
            n += 1
    return n


def pick_canonical(group: list[dict]) -> dict:
    preferred = set(MERGE_ALIASES.values())

    def sort_key(m):
        return (m["id"] in preferred, api_style(m["id"]), completeness(m), m.get("elo") or 0)
    return sorted(group, key=sort_key, reverse=True)[0]


def merge_group(group: list[dict], base: dict | None = None) -> dict:
    base = base or pick_canonical(group)
    aliases: list[str] = []
    names: list[str] = []
    for m in group:
        if m is base:
            continue
        for a in [m["id"], m.get("name", "")]:
            if a and a not in aliases and a != base["id"] and a != base.get("name"):
                aliases.append(a)
        for f in FIELDS:
            if base.get(f) in (None, {}, "") and m.get(f) not in (None, {}, ""):
                base[f] = m[f]
        if m.get("elo") is not None and (base.get("elo") or 0) < m["elo"]:
            base["elo"] = m["elo"]
        if m.get("superclue") is not None and (base.get("superclue") or 0) < m["superclue"]:
            base["superclue"] = m["superclue"]
    if aliases:
        prev = base.get("aliases") or []
        base["aliases"] = list(dict.fromkeys(prev + aliases))
    return base


# 同一模型在不同数据源里的版本后缀差异（instruct / preview / beta / 编号等）
AUTO_STOP = {"instruct", "preview", "beta", "exp", "latest", "online", "chat", "it", "4k", "8k"}


def auto_norm(name: str) -> str:
    toks = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", str(name).lower())
    keep = [t for t in toks if t not in AUTO_STOP and not t.isdigit()]
    return " ".join(keep)


def merge_auto_variants(models: list[dict]) -> tuple[list[dict], list[tuple]]:
    """同厂商、同 Elo、同价格、去掉版本后缀后同名 => 同一实体，合并。"""
    buckets: dict[tuple, list[dict]] = {}
    for m in models:
        if m.get("elo") is None:
            continue
        nm = auto_norm(m.get("name", ""))
        if not nm:
            continue
        key = (m.get("provider"), m["elo"], m.get("priceIn"), m.get("priceOut"), nm)
        buckets.setdefault(key, []).append(m)
    auto_pairs: list[tuple] = []
    replaced: dict[int, dict] = {}
    dropped: set[int] = set()
    for key, g in buckets.items():
        if len(g) < 2:
            continue
        base = max(g, key=lambda m: (api_style(m["id"]), -len(m["id"]), completeness(m), m["id"]))
        merged = merge_group([base] + [x for x in g if x is not base], base=base)
        for x in g:
            if x is not base:
                dropped.add(id(x))
        replaced[id(base)] = merged
        auto_pairs.append((f"auto:{key[4]}", [m["id"] for m in g]))
    out = []
    for m in models:
        if id(m) in dropped:
            continue
        out.append(replaced.get(id(m), m))
    return out, auto_pairs


def dedupe_model_list(models: list[dict]) -> tuple[list[dict], list[tuple]]:
    groups: dict[str, list[dict]] = {}
    first_pos: dict[str, int] = {}
    for i, m in enumerate(models):
        k = canon(m["id"])
        groups.setdefault(k, []).append(m)
        first_pos.setdefault(k, i)
    # 显式别名合并：别名 id 归入规范 id 所在组
    for alias, target in MERGE_ALIASES.items():
        ak, tk = canon(alias), canon(target)
        if ak != tk and ak in groups and tk in groups:
            groups[tk].extend(groups.pop(ak))
            first_pos[tk] = min(first_pos[tk], first_pos.pop(ak))
    out, merged_pairs = [], []
    for key, g in groups.items():
        if len(g) == 1:
            out.append(g[0])
        else:
            out.append(merge_group(g))
            merged_pairs.append((key, [m["id"] for m in g]))
    # 保持原有相对顺序（取组内首次出现的位置）
    out.sort(key=lambda m: first_pos.get(canon(m["id"]), 10**9))
    out, auto_pairs = merge_auto_variants(out)
    merged_pairs.extend(auto_pairs)
    return out, merged_pairs


def dedupe_snapshot_models(models: list) -> list:
    """快照里的模型行（含 id）按同一规则去重，保留规范条目。"""
    if not models or not isinstance(models[0], dict) or "id" not in models[0]:
        return models
    alias_key = {canon(a): canon(t) for a, t in MERGE_ALIASES.items()}
    preferred = set(MERGE_ALIASES.values())
    groups: dict[str, list] = {}
    for m in models:
        k = alias_key.get(canon(m["id"]), canon(m["id"]))
        groups.setdefault(k, []).append(m)

    def snap_key(m):
        return (m["id"] in preferred, api_style(m["id"]), m.get("elo") or 0)

    best = {k: max(g, key=snap_key) for k, g in groups.items()}
    ordered, seen = [], set()
    for m in models:
        k = alias_key.get(canon(m["id"]), canon(m["id"]))
        if k in seen:
            continue
        seen.add(k)
        ordered.append(best[k])
    return ordered


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    models_path = ROOT / "data" / "models.json"
    data = json.loads(models_path.read_text(encoding="utf-8"))
    models, pairs = dedupe_model_list(data["models"])

    print(f"原始 {len(data['models'])} 个 -> 合并后 {len(models)} 个（消除 {len(data['models']) - len(models)} 个重复）")
    for key, ids in pairs:
        print(f"  {key}: {' + '.join(ids)}")

    # history / prev
    for fname in ("history.json", "prev.json"):
        p = ROOT / "data" / fname
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        if fname == "history.json":
            snaps = d.get("snapshots", [])
            n0 = sum(len(s.get("models", [])) for s in snaps)
            for s in snaps:
                s["models"] = dedupe_snapshot_models(s.get("models", []))
            n1 = sum(len(s.get("models", [])) for s in snaps)
            print(f"{fname}: 快照模型行 {n0} -> {n1}")
        else:
            ms = d.get("models", [])
            d["models"] = dedupe_snapshot_models(ms)
            print(f"{fname}: 模型行 {len(ms)} -> {len(d['models'])}")
        if not args.dry_run:
            p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if not args.dry_run:
        data["models"] = models
        models_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("已写入")
    else:
        print("(dry-run，未写入)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
