#!/usr/bin/env python3
"""build_site.py — 自动展厅生成器（纯标准库，离线可跑）。

读：
  - proposals/**/proposal.md   （种子提案，Markdown）
  - data/snapshot.json         （账本快照：投票/认领/状态；没有就只用 proposals 离线构建）
  - data/releases.json         （已上映墙；没有就是空墙）
  - scripts/proposals_catalog.json（可选：给种子提案补排序与短钩子，缺失也能跑）

写：
  - _site/index.html           （单文件，内联 CSS/JS，无 CDN、无外链图片）
  - _site/.nojekyll

用法：
  python scripts/build_site.py                 # 默认输出 _site/
  python scripts/build_site.py --out _site --open
  python scripts/build_site.py --snapshot path/to/snapshot.json --releases path/to/releases.json
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.check_public_redlines import scan_text as redline_scan  # noqa: E402
from scripts.config import BEIJING, Config, load_config, parse_dt  # noqa: E402
from scripts.votes import (  # noqa: E402
    LABEL_CLAIM_REQUEST, STATUS_CLAIMED, STATUS_COLLECTING, STATUS_DORMANT, STATUS_LABELS, STATUS_REJECTED,
    STATUS_RELEASED, STATUS_SCREENING, STATUS_SPRINT,
)

# 人工状态（已有主/已上映/未过审）不算「招募导演」
NOT_RECRUITING_STATUSES = frozenset({STATUS_CLAIMED, STATUS_SCREENING, STATUS_RELEASED, STATUS_REJECTED})

PAGES_SUFFIX = "https://aizenhi.github.io/open-director/"
ISSUE_NEW = "https://github.com/AIzenHi/open-director/issues/new?template=proposal.yml"
ISSUE_CLAIM_NEW = "https://github.com/AIzenHi/open-director/issues/new?template=proposal.yml&title=%E8%AE%A4%E9%A2%86%E5%AF%BC%E6%BC%94%EF%BC%9A"
ISSUE_RULE_NEW = "https://github.com/AIzenHi/open-director/issues/new?template=bug_or_rule.yml"

# 状态 → 展厅过滤器分组
STATUS_GROUP = {
    STATUS_COLLECTING: "collecting",
    STATUS_SPRINT: "sprint",
    STATUS_CLAIMED: "claimed",
    STATUS_SCREENING: "screening",
    STATUS_RELEASED: "released",
    STATUS_DORMANT: "dormant",
    STATUS_REJECTED: "rejected",
}


# ---------------------------------------------------------------------------
# 极简 Markdown → HTML（只支持本仓库提案用到的语法，够用且安全：先转义再排版）
# ---------------------------------------------------------------------------
def esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def inline_md(text: str) -> str:
    """行内：转义 → 粗体 → 行内代码 → 链接（只允许 http/https，且禁用 javascript:）。"""
    s = esc(text)
    s = _BOLD.sub(r"<strong>\1</strong>", s)
    s = _INLINE_CODE.sub(r"<code>\1</code>", s)

    def _link(m: re.Match[str]) -> str:
        label, url = m.group(1), m.group(2)
        if not re.match(r"^https?://", url, re.I):
            return label
        return f'<a href="{url}" rel="noopener" target="_blank">{label}</a>'

    # 只把 http/https 的 Markdown 链接转成 <a>；其他写法（如 javascript:）只去掉括号保留文字。
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", _link, s)
    s = re.sub(r"\[([^\]]+)\]\(([^)\s]*)\)", r"\1", s)
    return s


def parse_md(text: str) -> dict[str, Any]:
    """把 proposal.md 拆成：标题、钩子、表格、各二级标题下的原文块、分镜行。"""
    lines = text.replace("\r\n", "\n").split("\n")
    title = ""
    hook = ""
    sections: list[dict[str, Any]] = []
    tables: list[list[dict[str, str]]] = []
    cur: dict[str, Any] | None = None
    buf: list[str] = []
    i = 0

    def flush() -> None:
        nonlocal buf
        if cur is not None:
            cur["text"] = "\n".join(buf).strip()
            sections.append(cur)
        buf = []

    while i < len(lines):
        line = lines[i]
        if line.startswith("# ") and not title:
            title = line[2:].strip()
            i += 1
            continue
        if line.startswith("## "):
            flush()
            cur = {"heading": line[3:].strip(), "text": "", "rows": []}
            i += 1
            continue
        if line.strip().startswith(">") and not hook and cur is None:
            hook = line.strip().lstrip(">").strip()
            hook = re.sub(r"^(一句话钩子|钩子)\s*[:：]\s*", "", hook)
            i += 1
            continue
        # 表格：连续的 | 行（含分隔行）
        if line.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[i + 1]):
            header = [c.strip() for c in line.strip().strip("|").split("|")]
            rows: list[dict[str, str]] = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                cells += [""] * (len(header) - len(cells))
                rows.append({header[k]: cells[k] for k in range(len(header))})
                i += 1
            if cur is None:
                cur = {"heading": "", "text": "", "rows": []}
            cur["rows"].extend(rows)
            tables.append(rows)
            continue
        buf.append(line)
        i += 1
    flush()
    return {"title": title, "hook": hook, "sections": sections, "tables": tables}


def _kv(rows: list[dict[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in rows:
        vals = list(r.values())
        if len(vals) >= 2:
            out[vals[0]] = vals[1]
    return out


def md_block_to_html(text: str) -> str:
    """把一段简单 Markdown 渲染成 HTML：小标题、列表、段落、表格以外的行。粗体/代码/链接走 inline_md。"""
    out: list[str] = []
    in_list = False
    for raw in text.split("\n"):
        line = raw.rstrip()
        if not line.strip():
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        if line.startswith("### "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h4>{inline_md(line[4:].strip())}</h4>")
        elif line.startswith("- ") or line.startswith("* "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline_md(line[2:].strip())}</li>")
        elif re.match(r"^\s+-\s+", line):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li class='sub'>{inline_md(re.sub(r'^\s+-\s+', '', line).strip())}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<p>{inline_md(line.strip())}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 数据装配
# ---------------------------------------------------------------------------
def load_proposal_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    parsed = parse_md(text)
    meta: dict[str, str] = {}
    rhythm_rows: list[dict[str, str]] = []
    shot_rows: list[dict[str, str]] = []
    story_html = ""
    style_items: list[str] = []
    for sec in parsed["sections"]:
        h = sec["heading"]
        if "梗概" in h or "故事" in h:
            story_html += md_block_to_html(sec["text"])
        elif "节奏" in h:
            rhythm_rows = sec["rows"]
        elif "分镜" in h:
            shot_rows = sec["rows"]
        elif "风格" in h:
            style_items = [l.strip()[2:].strip() for l in sec["text"].split("\n") if l.strip().startswith(("- ", "* "))]
    if parsed["tables"]:
        first = parsed["tables"][0]
        if first and list(first[0].keys())[0] == "项":
            meta = _kv(first)
    return {
        "dir": path.parent.name,
        "path": path,
        "raw": text,
        "title": parsed["title"] or path.parent.name,
        "hook": parsed["hook"],
        "meta": meta,
        "rhythm": rhythm_rows,
        "shots": shot_rows,
        "story_html": story_html,
        "style_items": style_items,
        "sections": parsed["sections"],
    }


def _parse_days(value: str, default: int = 60) -> int:
    m = re.search(r"(\d+)", value or "")
    return int(m.group(1)) if m else default


def _difficulty(meta: dict[str, str]) -> str:
    v = meta.get("制作难度", "")
    for d in ("低", "中", "高"):
        if d in v:
            return d
    return "中"


def _poster_palette(seed: str) -> tuple[str, str, str]:
    """按标题稳定地分配一组电影感配色（不随机，构建可复现）。"""
    palettes = [
        ("#0f2a3d", "#1f6f8b", "#f2c14e"),
        ("#1b1035", "#5b2a86", "#f7b267"),
        ("#2b1d0e", "#7a4e2d", "#ffd166"),
        ("#12222b", "#2f6690", "#e8e9eb"),
        ("#1a1423", "#3d2c8d", "#c77dff"),
        ("#0b2027", "#1c6e8c", "#f4d58d"),
        ("#2d1e2f", "#6d3b6e", "#f0a6ca"),
    ]
    idx = sum(ord(ch) for ch in seed) % len(palettes)
    return palettes[idx]


def _safe_url(url: str) -> str:
    u = (url or "").strip()
    return u if re.match(r"^https?://", u, re.I) else ""


def _snap_cfg(snapshot: dict[str, Any], key: str, cfg: Config) -> int:
    """规则数值优先读快照里的（机器人写入时从 config.json 抄的快照），没有就用 config.json。"""
    try:
        v = snapshot.get(key)
        if v is not None:
            return int(v)
        v = (snapshot.get("config") or {}).get(key)
        if v is not None:
            return int(v)
    except (TypeError, ValueError):
        pass
    return int(getattr(cfg, key))


def _norm_container(val: Any) -> tuple[list[str], list[str]]:
    """contributors 可以是 ['a','b'] 或 [{'github':'a','type':'分镜','url':'...'}]。返回 (github 列表, 类型列表)。"""
    users: list[str] = []
    types: list[str] = []
    for item in val or []:
        if isinstance(item, dict):
            u = str(item.get("github") or item.get("login") or "").strip().lstrip("@")
            if u:
                users.append(u)
            for k in ("type", "types", "contribution"):
                if item.get(k):
                    types.append(str(item[k]))
        else:
            u = str(item).strip().lstrip("@")
            if u:
                users.append(u)
    return users, types


def _add_field_defaults(p: dict[str, Any], cfg: Config, snapshot: dict[str, Any], snap: dict[str, Any] | None, fallback_url: str) -> None:
    """给一条提案补上展厅卡片/详情需要的统一字段。"""
    votes = int(snap.get("votes", 0)) if snap else 0
    issue_number = int(snap.get("issue_number", 0)) if snap else 0
    issue_url = _safe_url(snap.get("issue_url", "")) if snap else ""
    if not issue_url:
        issue_url = fallback_url
    status = snap.get("status") if snap else ""
    if not status or status not in STATUS_LABELS:
        status = STATUS_COLLECTING
    claim_raw = snap.get("claim") if snap else None
    claim = claim_raw if (isinstance(claim_raw, dict) and claim_raw.get("status", "active") == "active") else None  # 只有活跃认领才算「导演认领中」
    labels = list(snap.get("labels", [])) if snap else []
    users, types = _norm_container(snap.get("contributors") if snap else None)
    status_group = STATUS_GROUP.get(status, "collecting")
    # R2-N1「招募导演」= 还在找导演的提案：眼下没有活跃认领，且不在人工状态（已认领/试映/上映/未过审）里。
    #   认领过期/被释放（claim_status=expired/released）→ 回到招募池；已认领（claim 在）→ 不在招募池。
    prior = str((snap or {}).get("claim_status") or "") if snap else ""
    if not prior and isinstance(claim_raw, dict):
        prior = str(claim_raw.get("status") or "")
    is_recruiting = (claim is None) and (status not in NOT_RECRUITING_STATUSES)
    p.update({
        "votes": votes,
        "issue_number": issue_number,
        "issue_url": issue_url,
        "has_issue": bool(issue_number),
        "status": status,
        "status_group": status_group,
        "is_released": status == STATUS_RELEASED,
        "is_recruiting": is_recruiting,
        "claim": claim,
        "claim_prev_status": prior if claim is None and prior in ("expired", "released") else "",
        "labels": labels,
        "voters": int(snap.get("voters", 0)) if snap else 0,
        "pct": min(100, round(votes * 100 / max(int(snapshot.get("threshold", cfg.threshold) or 1), 1))),
        "palette": _poster_palette(p["title"]),
        "contributors": users,
        "contributor_types": types,
    })


def build_data(cfg: Config, proposals_dir: Path, snapshot_path: Path, releases_path: Path, catalog_path: Path, now: datetime) -> dict[str, Any]:
    files = sorted(proposals_dir.rglob("proposal.md"))
    files.sort(key=lambda p: p.parent.name)
    catalog: dict[str, dict[str, Any]] = {}
    if catalog_path.exists():
        try:
            for item in json.loads(catalog_path.read_text(encoding="utf-8")):
                catalog[str(item.get("dir", ""))] = item
        except Exception:
            catalog = {}

    snapshot: dict[str, Any] = {}
    if snapshot_path.exists():
        try:
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        except Exception:
            snapshot = {}
    snap_by_slug: dict[str, dict[str, Any]] = {}
    snap_by_prefix: dict[str, dict[str, Any]] = {}
    snap_by_number: dict[int, dict[str, Any]] = {}
    for p in snapshot.get("proposals", []):
        slug = str(p.get("slug", ""))
        if slug:
            snap_by_slug[slug] = p
            m = re.match(r"^(\d{3})-", slug)
            if m:
                snap_by_prefix.setdefault(m.group(1), p)
        if p.get("issue_number"):
            snap_by_number[int(p["issue_number"])] = p

    season = snapshot.get("season") or {}
    threshold = int(season_threshold(snapshot, cfg))
    monthly_slots = int((snapshot.get("config") or {}).get("monthly_slots", snapshot.get("monthly_slots", cfg.monthly_slots)))

    proposals: list[dict[str, Any]] = []
    matched_snap_ids: set[int] = set()
    for f in files:
        p = load_proposal_file(f)
        prefix = p["dir"].split("-", 1)[0]
        cat = catalog.get(p["dir"], {})
        # 匹配顺序：目录名（完整 slug）→ slug 的 3 位编号前缀（如 001-fixture 对应 001-雨的第七种写法）
        # → 无 slug 的条目按 Issue 号兜底（仅当该条目的 slug 为空或以本目录编号开头时；否则 Issue #1 的社区提案
        # 会被误当成种子 001）。
        snap = snap_by_slug.get(p["dir"]) or snap_by_slug.get(p["dir"].split("-", 1)[0]) or snap_by_prefix.get(prefix)
        if snap is None and prefix.isdigit():
            cand = snap_by_number.get(int(prefix))
            cand_slug = str((cand or {}).get("slug", ""))
            if cand is not None and (not cand_slug or cand_slug == prefix or cand_slug.startswith(prefix + "-")):
                snap = cand
        if snap is not None:
            matched_snap_ids.add(id(snap))
        p = dict(p)
        p.pop("raw", None)
        p["id"] = prefix if prefix.isdigit() else p["dir"]
        p["number"] = int(prefix) if prefix.isdigit() else 0
        p["community"] = False
        p["meta"] = dict(p["meta"])
        if cat:
            # catalog 只补缺，不覆盖 proposal.md 的内容
            for k in ("duration", "orient", "genre", "difficulty", "license"):
                p["meta"].setdefault({"duration": "目标时长", "orient": "画幅", "genre": "风格类型",
                                      "difficulty": "制作难度", "license": "授权状态"}[k], str(cat.get(k, "")))
            if not p["hook"]:
                p["hook"] = str(cat.get("hook", ""))
        dur = _parse_days(p["meta"].get("目标时长", "60"))
        diff = p["meta"].get("制作难度", "")
        diff_level = "低" if "低" in diff else ("高" if "高" in diff else "中")
        p["duration"] = dur
        p["orientation"] = p["meta"].get("画幅", "竖屏 9:16")
        p["orientation_key"] = "vertical" if "竖" in p["orientation"] else "horizontal"
        p["genre"] = p["meta"].get("风格类型", "奇幻")
        p["genre_key"] = _genre_key(p["genre"])
        p["difficulty"] = diff_level
        p["license"] = p["meta"].get("授权状态", "原创")
        p["license_key"] = "original" if "原创" in p["license"] else "other"
        p.setdefault("rhythm", [])
        p.setdefault("shots", [])
        p.setdefault("style_items", [])
        p.setdefault("story_html", "")
        # 没有 snapshot 时：不编造链接；投票入口指向「提案」标签的 Issue 列表，并明确提示。
        fallback = f"{cfg.repo_url()}/issues?q=is%3Aissue+label%3A{html.escape('提案')}"
        _add_field_defaults(p, cfg, snapshot, snap, fallback)
        p["short"] = p["hook"]
        p["subtitle"] = f"{p['genre']} · {p['duration']}s · {p['orientation'].split('（')[0]}"
        proposals.append(p)

    # ---- 社区 Issue 提案：snapshot 里有、但本地 proposals/ 没有对应目录的条目 ----
    # R2-B1 纵深兜底：机器人写 snapshot 前已隔离红线命中项；这里再扫一遍 title/excerpt，
    # 命中就整条不渲染（防有人手工往 data/snapshot.json 塞脏数据绕过机器人）。
    community: list[dict[str, Any]] = []
    blocked_community = 0
    for snap in snapshot.get("proposals", []):
        if id(snap) in matched_snap_ids:
            continue
        number = int(snap.get("issue_number", 0) or 0)
        title = str(snap.get("title", "") or f"Issue #{number}")
        if title.startswith("提案："):
            title = title[len("提案："):].strip() or title
        excerpt = str(snap.get("excerpt", "") or "")
        if redline_scan(title + "\n" + excerpt, "snapshot-prop", allow_blocks=False):
            blocked_community += 1
            continue
        p = {
            "dir": "",
            "path": None,
            "title": title,
            "hook": excerpt,
            "short": excerpt,
            "meta": {},
            "rhythm": [],
            "shots": [],
            "style_items": [],
            "story_html": f"<p>{inline_md(excerpt)}</p>" if excerpt else "",
            "sections": [],
            "id": f"issue-{number}",
            "number": 0,
            "sort_number": 900 + number,
            "community": True,
            "duration": 0,
            "orientation": "未填",
            "orientation_key": "any",
            "genre": "社区提案",
            "genre_key": "other",
            "difficulty": "未标",
            "license": "按投稿条款（CC BY 4.0）",
            "license_key": "original",
            "subtitle": f"社区 Issue 提案 · #{number}" if number else "社区 Issue 提案",
            "created_at": str(snap.get("created_at", "") or ""),
        }
        # 有本地目录的条目不会走到这里；fallback 指向该 Issue 本身。
        _add_field_defaults(p, cfg, snapshot, snap, _safe_url(snap.get("issue_url", "")) or cfg.repo_url())
        community.append(p)
    community.sort(key=lambda x: (-x["votes"], x["id"]))
    proposals.extend(community)
    # 统一兜底：任何要渲染的标题/公开文案命中红线的一律不渲染（种子来自仓库内已扫描文件，正常不会命中）。
    proposals = [x for x in proposals if not redline_scan(f"{x['title']}\n{x.get('short', '')}\n{x.get('subtitle', '')}", "site-prop", allow_blocks=False)]

    # 已上映墙
    releases: list[dict[str, Any]] = []
    if releases_path.exists():
        try:
            raw_rel = json.loads(releases_path.read_text(encoding="utf-8"))
            if isinstance(raw_rel, dict):
                raw_rel = raw_rel.get("releases", [])
            for r in raw_rel:
                vid = _safe_url(str(r.get("video_url", "")))
                if not vid:
                    continue  # 没有成片外链的不上墙
                rel_text = "\n".join(str(r.get(k, "")) for k in ("title", "director", "proposer", "note", "proposal", "ai_label")) + "\n" + str(r.get("contributors") or "")
                if redline_scan(rel_text, "releases", allow_blocks=False):
                    continue  # 纵深兜底：已上映条目含红线词不上墙
                users, _t = _norm_container(r.get("contributors"))
                releases.append({
                    "title": str(r.get("title", "未命名")),
                    "director": str(r.get("director", "")),
                    "proposer": str(r.get("proposer", "")),
                    "contributors": users,
                    "video_url": vid,
                    "proposal": str(r.get("proposal", "")),
                    "released_at": str(r.get("released_at", "")),
                    "note": str(r.get("note", "")),
                    "ai_label": str(r.get("ai_label", "AI 生成")),
                })
        except Exception:
            releases = []

    season_label = str(snapshot.get("season_label") or season.get("label") or cfg.season_label(now.date()))
    days_until_end = snapshot.get("season_days_until_end")
    if days_until_end is None:
        days_until_end = season.get("days_until_end", (cfg.season_end(now.date()) - now.date()).days + 1)
    season_info = {
        "label": season_label,
        "days_until_end": int(days_until_end),
        "generated_at": snapshot.get("generated_at") or "",
        "has_snapshot": bool(snapshot.get("generated_at")),
    }
    ranked = sorted(proposals, key=lambda p: (-p["votes"], p.get("sort_number", p["number"]), p["id"]))
    sprint = [p for p in proposals if p["status_group"] == "sprint" or (p["status_group"] in ("collecting", "dormant") and p["votes"] >= threshold)]
    sprint.sort(key=lambda p: (-p["votes"], p["id"]))
    genres = []
    for p in proposals:
        if p["community"]:
            continue  # 社区提案统一归入「社区提案」筛选，不污染种子风格下拉
        if p["genre"] not in genres:
            genres.append(p["genre"])
    rules = {
        "daily_vouchers": _snap_cfg(snapshot, "daily_vouchers", cfg),
        "default_vote": _snap_cfg(snapshot, "default_vote", cfg),
        "vote_max_per_comment": _snap_cfg(snapshot, "vote_max_per_comment", cfg),
        "per_proposal_vote_cap": _snap_cfg(snapshot, "per_proposal_vote_cap", cfg),
        "claim_lock_days": _snap_cfg(snapshot, "claim_lock_days", cfg),
        "claim_extension_days": _snap_cfg(snapshot, "claim_extension_days", cfg),
        "season_weeks": _snap_cfg(snapshot, "season_weeks", cfg),
        "season_days": _snap_cfg(snapshot, "season_days", cfg),
    }
    return {
        "proposals": proposals,
        "seed_count": sum(1 for x in proposals if not x.get("community")),
        "community_count": sum(1 for x in proposals if x.get("community")),
        "blocked_community": blocked_community,
        "ranked": ranked,
        "sprint": sprint,
        "genres": genres,
        "releases": releases,
        "threshold": threshold,
        "monthly_slots": monthly_slots,
        "rules": rules,
        "season": season_info,
        "generated_at": now.isoformat(),
        "has_snapshot": season_info["has_snapshot"],
    }


def season_threshold(snapshot: dict[str, Any], cfg: Config) -> int:
    try:
        return int(snapshot.get("threshold", cfg.threshold))
    except Exception:
        return cfg.threshold


def _genre_key(genre: str) -> str:
    table = [
        ("奇幻", "fantasy"), ("治愈", "healing"), ("悬疑", "suspense"), ("温情", "warm"),
        ("科幻", "scifi"), ("怀旧", "nostalgia"), ("童话", "fairy"), ("寓言", "fable"),
        ("搞笑", "comedy"), ("脑洞", "comedy"), ("日常", "daily"),
    ]
    return next((k for word, k in table if word in genre), "other")


# ---------------------------------------------------------------------------
# HTML 渲染
# ---------------------------------------------------------------------------
def _poster(p: dict[str, Any], size: str = "card") -> str:
    c1, c2, c3 = p["palette"]
    chars = [ch for ch in p["title"] if "\u4e00" <= ch <= "\u9fff"]
    initial = esc(chars[0] if chars else p["id"][-1:])
    if p.get("community"):
        no = esc(f"社区 · #{p['issue_number']}" if p.get("issue_number") else "社区提案")
    else:
        no = "NO." + esc(str(p["id"]))
    hook_short = esc(p["short"][:46] + ("…" if len(p["short"]) > 46 else ""))
    return (
        f'<div class="poster poster-{size}" style="--c1:{c1};--c2:{c2};--c3:{c3};" aria-hidden="true">'
        f'<div class="poster-grain"></div>'
        f'<div class="poster-no">{no}</div>'
        f'<div class="poster-glyph">{initial}</div>'
        f'<div class="poster-title">{esc(p["title"])}</div>'
        f'<div class="poster-hook">{hook_short}</div>'
        f'<div class="poster-meta">{esc(p["subtitle"])}</div>'
        f'<div class="poster-clap"></div>'
        f'</div>'
    )


def _status_chip(status: str) -> str:
    icons = {
        STATUS_COLLECTING: "🌱 征集中", STATUS_SPRINT: "🔥 冲刺开机", STATUS_CLAIMED: "🎬 已认领/制作中",
        STATUS_SCREENING: "🎞 试映中", STATUS_RELEASED: "✅ 已上映", STATUS_DORMANT: "💤 休眠", STATUS_REJECTED: "🚫 未过审",
    }
    cls = STATUS_GROUP.get(status, "collecting")
    return f'<span class="chip chip-{cls}">{esc(icons.get(status, status))}</span>'


def _diff_chip(d: str) -> str:
    if d not in ("低", "中", "高"):
        return ""  # 社区提案没填难度就不显示难度角标
    cls = {"低": "low", "中": "mid", "高": "high"}[d]
    return f'<span class="chip chip-diff-{cls}">难度:{esc(d)}</span>'


def _progress(p: dict[str, Any], threshold: int) -> str:
    pct = p["pct"]
    return (
        f'<div class="progress" role="img" aria-label="券进度 {p["votes"]}/{threshold}">'
        f'<div class="progress-bar" style="width:{pct}%"></div></div>'
        f'<div class="progress-num"><strong>{p["votes"]}</strong> / {threshold} 券</div>'
    )


def render_sprint_card(p: dict[str, Any], threshold: int, cfg: Config, monthly_slots: int | None = None) -> str:
    claim = p.get("claim")
    slots = cfg.monthly_slots if monthly_slots is None else monthly_slots
    if claim:
        claim_html = (f'<div class="claim-flag active">🎬 导演认领中：<strong>@{esc(claim.get("director", ""))}</strong>'
                      + ("（主理人已确认，制作中）" if claim.get("confirmed") else "（待主理人确认）")
                      + (f' · 锁定到 {esc(str(claim.get("deadline", ""))[:16].replace("T", " "))}' if not claim.get("confirmed") else "")
                      + '</div>')
    elif p.get("claim_prev_status") == "expired":
        claim_html = '<div class="claim-flag expired">上一任导演到期未交样片或进度，已释放回池——现在缺一位导演</div>'
    else:
        claim_html = '<div class="claim-flag open">🎬 还缺一位导演——评论 <code>/claim 制作思路 + 预计交付日期</code> 就能认领</div>'
    issue_link = p["issue_url"]
    vote_link = issue_link
    genre_chip = "" if p.get("community") else f'<span class="chip">{esc(p["genre"])}</span>'
    return f"""
<article class="sprint-card" data-id="{esc(p['id'])}">
  <div class="sprint-left">{_poster(p, "sprint")}</div>
  <div class="sprint-right">
    <div class="sprint-tags"><span class="chip chip-sprint">🔥 冲刺开机</span>{_diff_chip(p["difficulty"])}{genre_chip}</div>
    <h3 class="sprint-title">{esc(p["title"])}</h3>
    <p class="sprint-hook">{esc(p["short"])}</p>
    {_progress(p, threshold)}
    {claim_html}
    <div class="sprint-foot">
      <span class="muted">门槛到了不等于自动开拍：还要有人认领 + 主理人审核 + 当月名额（{slots} 部/月）。</span>
      <span class="sprint-actions">
        <a class="btn btn-ghost" href="{esc(issue_link)}" target="_blank" rel="noopener">{"去 Issue 看提案原文" if p.get("community") else "去提案页看分镜"}</a>
        <a class="btn btn-primary" href="{esc(vote_link)}" target="_blank" rel="noopener">投算力券</a>
      </span>
    </div>
  </div>
</article>"""


def render_card(p: dict[str, Any], threshold: int, rank: int) -> str:
    claim = p.get("claim")
    claim_txt = ""
    if claim:
        claim_txt = f'<div class="card-claim">🎬 导演认领中：@{esc(claim.get("director", ""))}</div>'
    votes_txt = f'{p["votes"]} / {threshold} 券 · {p["voters"]} 人投过' if p["has_issue"] else f'尚无投票记录 · 门槛 {threshold} 券'
    issue_link = p["issue_url"]
    genre_chip = "" if p.get("community") else f'<span class="chip">{esc(p["genre"])}</span>'
    search = f'{p["title"]} {p["short"]} {p["genre"]} {p["subtitle"]} 难度{p["difficulty"]}'.lower()
    rank_attr = rank
    open_label = "看详情 →" if p.get("community") else "看分镜 →"
    return f"""
<article class="card" data-id="{esc(p['id'])}" data-status="{esc(p['status_group'])}" data-rec="{"1" if p.get("is_recruiting") else "0"}" data-released="{"1" if p.get("is_released") else "0"}" data-community="{"1" if p.get("community") else "0"}" data-genre="{esc(p['genre'])}" data-orient="{esc(p['orientation_key'])}" data-diff="{esc(p['difficulty'])}" data-dur="{p['duration']}" data-rank="{rank_attr}" data-votes="{p['votes']}" data-search="{esc(search)}">
  <div class="card-poster">{_poster(p)}</div>
  <div class="card-body">
    <div class="card-tags">{_status_chip(p["status"])}{_diff_chip(p["difficulty"])}{genre_chip}</div>
    <h3 class="card-title">{esc(p["title"])}</h3>
    <p class="card-hook">{esc(p["short"])}</p>
    {claim_txt}
    <div class="card-progress">{_progress(p, threshold)}</div>
    <div class="card-meta"><span>{votes_txt}</span><span>{esc(p["subtitle"])}</span></div>
    <div class="card-actions">
      <a class="btn btn-ghost" href="{esc(issue_link)}" target="_blank" rel="noopener">{"去提案页投票" if p["has_issue"] else "去 Issue 区找它"}</a>
      <button class="btn btn-link" type="button" data-open="{esc(p['id'])}">{open_label}</button>
    </div>
  </div>
</article>"""


def _claim_box_html(p: dict[str, Any], rules: dict[str, int]) -> str:
    claim = p.get("claim")
    lock = rules["claim_lock_days"]
    ext = rules["claim_extension_days"]
    if claim:
        if claim.get("confirmed"):
            return (f'<div class="claim-flag active">🎬 导演认领中：<strong>@{esc(claim.get("director", ""))}</strong>'
                    f'（主理人已确认，制作中；确认后不再受 {lock} 天锁定期自动释放约束，由主理人 /release 管理）</div>')
        if claim.get("last_progress_at"):
            return (f'<div class="claim-flag active">🎬 导演认领中：<strong>@{esc(claim.get("director", ""))}</strong>'
                    f'（已在锁定期内提交明确进度，不再自动释放；截止 {esc(str(claim.get("deadline", ""))[:16].replace("T", " "))}）</div>')
        return (f'<div class="claim-flag active">🎬 导演认领中：<strong>@{esc(claim.get("director", ""))}</strong>'
                f'（待主理人确认） · 锁定到 {esc(str(claim.get("deadline", ""))[:16].replace("T", " "))} 北京时间'
                f' · {lock} 天内没交样片或明确进度会自动释放回池</div>')
    if p.get("claim_prev_status") == "expired":
        return ('<div class="claim-flag expired">上一任导演到期未交样片或明确进度，已释放回池。'
                f'想接？去提案 Issue 评论 <code>/claim 制作思路 + 预计交付日期</code>，锁定 {lock} 天。</div>')
    return ('<div class="claim-flag open">🎬 还没有导演认领。想拍它？去提案 Issue 评论 '
            f'<code>/claim 制作思路 + 预计交付日期</code>，锁定 {lock} 天；主理人可再顺延一次（+{ext} 天）。</div>')


def _contributors_html(p: dict[str, Any]) -> str:
    users = p.get("contributors") or []
    if not users:
        return ('<div class="detail-block contributors"><h4>共创者名单</h4>'
                '<p class="muted">还没有共创贡献者。分镜、台词、设定、首帧图、配乐、代码都可以用 PR 贡献——'
                '成片片尾与这里都会署名（贡献者 + 贡献类型）。</p></div>')
    types = p.get("contributor_types") or []
    items = "".join(f'<li><strong>@{esc(u)}</strong></li>' for u in users)
    extra = f'<p class="muted">贡献类型：{esc("、".join(types))}</p>' if types else ""
    return f'<div class="detail-block contributors"><h4>共创者名单</h4><ul class="contrib-list">{items}</ul>{extra}</div>'


def render_detail(p: dict[str, Any], threshold: int, rules: dict[str, int] | None = None) -> str:
    rules = rules or {"daily_vouchers": 0, "default_vote": 1, "vote_max_per_comment": 0, "per_proposal_vote_cap": 0,
                      "claim_lock_days": 7, "claim_extension_days": 7}
    lock = rules["claim_lock_days"]
    claim_box = _claim_box_html(p, rules)
    rhythm_html = ""
    if p["rhythm"]:
        head = list(p["rhythm"][0].keys())
        rows = "".join(
            "<tr>" + "".join(f"<td>{inline_md(r.get(h, ''))}</td>" for h in head) + "</tr>" for r in p["rhythm"]
        )
        rhythm_html = f'<div class="detail-block"><h4>60 秒节奏表</h4><div class="table-wrap"><table><thead><tr>' + \
            "".join(f"<th>{inline_md(h)}</th>" for h in head) + f"</tr></thead><tbody>{rows}</tbody></table></div></div>"
    shots_html = ""
    if p["shots"]:
        head = list(p["shots"][0].keys())
        cards = []
        for i, r in enumerate(p["shots"], 1):
            rows = "".join(
                f'<div class="shot-row"><span>{inline_md(h)}</span><div>{inline_md(r.get(h, ""))}</div></div>'
                for h in head[2:]
            )
            cards.append(
                f'<div class="shot-card"><div class="shot-no">{inline_md(r.get(head[0], str(i)))}</div>'
                f'<div class="shot-name">{inline_md(r.get(head[1], ""))}</div>'
                f'<div class="shot-pic" aria-hidden="true"><span>镜头 {i} · 首帧占位</span></div>'
                f'<div class="shot-rows">{rows}</div>'
                f'</div>'
            )
        shots_html = '<div class="detail-block"><h4>6 镜头分镜</h4><div class="shots">' + "".join(cards) + "</div></div>"
    style_html = ""
    if p["style_items"]:
        style_html = '<div class="detail-block"><h4>风格参考词</h4><ul class="style-list">' + "".join(
            f"<li>{inline_md(s)}</li>" for s in p["style_items"]) + "</ul></div>"
    meta_rows = "".join(
        f'<div class="meta-item"><span>{esc(k)}</span><strong>{esc(v)}</strong></div>' for k, v in p["meta"].items()
    )
    if p.get("community"):
        meta_rows = (
            f'<div class="meta-item"><span>来源</span><strong>社区 Issue 提案 #{p.get("issue_number", "")}</strong></div>'
            f'<div class="meta-item"><span>提案人</span><strong>@<a href="{esc(p["issue_url"])}" target="_blank" rel="noopener">去 Issue 看原文</a></strong></div>'
            + meta_rows
        )
    issue_link = p["issue_url"]
    story_html = p.get("story_html") or ""
    genre_chip = "" if p.get("community") else f'<span class="chip">{esc(p["genre"])}</span>'
    if p.get("community"):
        tail = ('<div class="detail-block"><h4>提案全文</h4><p class="muted">这是社区成员用 Issue 模板提交的提案。'
                '完整内容、投票与认领都在提案 Issue 里——展厅只展示标题、摘要与实时券数。</p></div>')
    else:
        tail = f'<div class="detail-block"><h4>最全内容</h4><p class="muted">完整设定、预算与授权状态见提案 Issue 与仓库 <code>proposals/{esc(p["dir"])}/proposal.md</code>。</p></div>'
    contributors = _contributors_html(p)
    return f"""
<div class="detail-head">
  <div class="detail-poster">{_poster(p, "detail")}</div>
  <div class="detail-info">
    <div class="card-tags">{_status_chip(p["status"])}{_diff_chip(p["difficulty"])}{genre_chip}</div>
    <h3 id="detail-title">{esc(p["title"])}</h3>
    <p class="detail-hook">{esc(p["short"])}</p>
    {_progress(p, threshold)}
    <div class="meta-grid">{meta_rows}</div>
    {claim_box}
    <div class="detail-actions">
      <a class="btn btn-primary" href="{esc(issue_link)}" target="_blank" rel="noopener">{"去提案 Issue 投票 / 认领" if p["has_issue"] else "去 Issue 区找它"}</a>
      <span class="muted">评论 <code>/vote 2</code> 投 1–{rules["vote_max_per_comment"]} 张（只写 <code>投票</code> 默认 {rules["default_vote"]} 张）；<code>/claim</code> 认领导演；<code>/unvote</code> 撤回本季券。</span>
    </div>
  </div>
</div>
<div class="story">{story_html}</div>
{rhythm_html}
{shots_html}
{style_html}
{contributors}
{tail}
"""


def render_html(data: dict[str, Any], cfg: Config) -> str:
    threshold = data["threshold"]
    season = data["season"]
    sprint = data["sprint"]
    ranked = data["ranked"]
    rules = data.get("rules") or {
        "daily_vouchers": cfg.daily_vouchers, "default_vote": cfg.default_vote,
        "vote_max_per_comment": cfg.vote_max_per_comment, "per_proposal_vote_cap": cfg.per_proposal_vote_cap,
        "claim_lock_days": cfg.claim_lock_days, "claim_extension_days": cfg.claim_extension_days,
        "season_weeks": cfg.season_weeks, "season_days": cfg.season_days,
    }
    slots = data["monthly_slots"]

    sprint_html = "".join(render_sprint_card(p, threshold, cfg, slots) for p in sprint) if sprint else (
        '<div class="empty-card">🔥 这一季还没有冲到门槛的提案。投出你手里的算力券，把喜欢的点子顶上去。</div>'
    )
    cards_html = "".join(render_card(p, threshold, i) for i, p in enumerate(ranked))
    details_json = json.dumps({p["id"]: render_detail(p, threshold, rules) for p in data["proposals"]}, ensure_ascii=False).replace("</", "<\\/")
    genre_opts = "".join(f'<option value="{esc(g)}">{esc(g)}</option>' for g in data["genres"])
    release_cards = []
    for r in data["releases"]:
        contrib = "、".join(esc(c) for c in r["contributors"]) or "（暂无）"
        release_cards.append(f"""
<article class="release-card">
  <div class="release-screen" aria-hidden="true"><span>▶ 成片外链</span></div>
  <div class="release-body">
    <h3>{esc(r["title"])}</h3>
    <p class="release-credit">导演：<strong>@{esc(r["director"])}</strong> · 提案人：@{esc(r["proposer"])} · 共创：{contrib}</p>
    <p class="release-note">{esc(r["note"])}</p>
    <div class="release-foot"><span class="chip">{esc(r["ai_label"])}</span><a class="btn btn-primary" href="{esc(r["video_url"])}" target="_blank" rel="noopener">看成片 ↗</a></div>
  </div>
</article>""")
    release_html = "".join(release_cards) if release_cards else (
        '<div class="empty-card">🎞 还没有上映的片子。第一部会是谁的？<a href="#proposals">去看看提案 →</a></div>'
    )

    data_fresh = ""
    if not data["has_snapshot"]:
        data_fresh = ('<div class="notice">当前是离线快照：还没连上账本数据，券数以提案页评论为准。'
                      '机器人跑过一次后这里会显示实时进度。</div>')

    gen = parse_dt(data["generated_at"]).strftime("%Y-%m-%d %H:%M")
    n_sprint = len(sprint)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<meta name="description" content="开源导演局 open-director：下一条片子拍什么、谁来当导演，大家投票说了算。任何人都能提点子、投算力券、认领导演、用 PR 共创。">
<title>开源导演局 open-director · 下一条片子拍什么，大家投票说了算</title>
<style>
:root {{
  --bg: #0a0b0f; --bg2: #12141b; --panel: #161923; --panel2: #1d2130;
  --line: #2a2f40; --text: #eef0f5; --muted: #9aa3b5; --dim: #6b7386;
  --gold: #f2c14e; --red: #e5484d; --green: #3fb950; --blue: #5aa9ff; --purple: #b388ff;
  --radius: 14px; --shadow: 0 10px 30px rgba(0,0,0,.45);
  --font: "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei", "Noto Sans SC", system-ui, -apple-system, "Segoe UI", sans-serif;
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{ margin: 0; background: var(--bg); color: var(--text); font-family: var(--font); line-height: 1.6; -webkit-font-smoothing: antialiased; }}
a {{ color: var(--gold); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
code {{ background: #23283a; border: 1px solid var(--line); border-radius: 6px; padding: 1px 6px; font-size: .9em; color: #ffd98a; }}
.wrap {{ max-width: 1180px; margin: 0 auto; padding: 0 18px; }}
.muted {{ color: var(--muted); font-size: 13px; }}
.chip {{ display: inline-flex; align-items: center; gap: 4px; font-size: 12px; padding: 2px 9px; border-radius: 999px; background: #232838; border: 1px solid var(--line); color: #cfd6e6; white-space: nowrap; }}
.chip-collecting {{ background: rgba(63,185,80,.12); border-color: rgba(63,185,80,.4); color: #7ee089; }}
.chip-sprint {{ background: rgba(242,193,78,.14); border-color: rgba(242,193,78,.5); color: var(--gold); font-weight: 700; }}
.chip-claimed {{ background: rgba(229,72,77,.14); border-color: rgba(229,72,77,.45); color: #ff8a8f; }}
.chip-screening {{ background: rgba(90,169,255,.14); border-color: rgba(90,169,255,.4); color: #8ec5ff; }}
.chip-released {{ background: rgba(179,136,255,.16); border-color: rgba(179,136,255,.45); color: #cdb2ff; }}
.chip-dormant {{ background: rgba(154,163,181,.14); border-color: rgba(154,163,181,.35); color: #c3cad9; }}
.chip-rejected {{ background: rgba(120,120,120,.2); border-color: #555; color: #aaa; }}
.chip-diff-low {{ background: rgba(63,185,80,.1); border-color: rgba(63,185,80,.35); color: #8fe39a; }}
.chip-diff-mid {{ background: rgba(242,193,78,.1); border-color: rgba(242,193,78,.35); color: #f5d27a; }}
.chip-diff-high {{ background: rgba(229,72,77,.12); border-color: rgba(229,72,77,.4); color: #ff9a9e; }}
.btn {{ display: inline-flex; align-items: center; gap: 6px; padding: 9px 16px; border-radius: 10px; font-size: 14px; font-weight: 600; border: 1px solid transparent; cursor: pointer; white-space: nowrap; transition: transform .12s ease, background .12s ease; }}
.btn:hover {{ text-decoration: none; transform: translateY(-1px); }}
.btn-primary {{ background: var(--gold); color: #1a1405; }}
.btn-primary:hover {{ background: #ffd166; }}
.btn-ghost {{ background: transparent; color: var(--text); border-color: var(--line); }}
.btn-ghost:hover {{ background: #1f2433; }}
.btn-link {{ background: none; border: none; color: var(--gold); padding: 9px 6px; }}
/* ---- 顶部 ---- */
.topbar {{ position: sticky; top: 0; z-index: 50; background: rgba(10,11,15,.86); backdrop-filter: blur(10px); border-bottom: 1px solid var(--line); }}
.topbar-in {{ display: flex; align-items: center; justify-content: space-between; height: 56px; }}
.brand {{ display: flex; align-items: center; gap: 10px; font-weight: 800; letter-spacing: .5px; color: var(--text); }}
.clap {{ width: 30px; height: 22px; position: relative; display: inline-block; flex: none; }}
.clap i {{ position: absolute; left: 0; right: 0; height: 8px; border-radius: 2px; background: repeating-linear-gradient(115deg, #1b1b1b 0 7px, #f4f4f4 7px 14px); }}
.clap i:first-child {{ top: 0; transform: rotate(-14deg); transform-origin: left bottom; border: 1px solid #333; }}
.clap i:last-child {{ bottom: 2px; height: 10px; border: 1px solid #333; background: repeating-linear-gradient(115deg, #151515 0 7px, #ececec 7px 14px); }}
.nav {{ display: flex; gap: 18px; font-size: 14px; }}
.nav a {{ color: var(--muted); }}
.nav a:hover {{ color: var(--text); text-decoration: none; }}
/* ---- Hero ---- */
.hero {{ position: relative; overflow: hidden; padding: 64px 0 44px; background:
  radial-gradient(900px 380px at 15% -10%, rgba(242,193,78,.16), transparent 60%),
  radial-gradient(700px 380px at 90% 0%, rgba(90,169,255,.14), transparent 60%),
  repeating-linear-gradient(0deg, rgba(255,255,255,.025) 0 1px, transparent 1px 46px),
  var(--bg); }}
.hero::before {{ content: ""; position: absolute; inset: 0; pointer-events: none;
  background: repeating-linear-gradient(90deg, rgba(255,255,255,.02) 0 1px, transparent 1px 46px); }}
.hero-kicker {{ display: inline-block; font-size: 12px; letter-spacing: 3px; color: var(--gold); border: 1px solid rgba(242,193,78,.45); padding: 3px 12px; border-radius: 999px; margin-bottom: 18px; }}
.hero h1 {{ font-size: clamp(30px, 5.2vw, 54px); line-height: 1.16; margin: 0 0 14px; letter-spacing: .5px; }}
.hero h1 em {{ font-style: normal; color: var(--gold); }}
.hero p.lead {{ font-size: clamp(15px, 1.8vw, 19px); color: #c8cfdd; max-width: 720px; margin: 0 0 26px; }}
.hero-cta {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 22px; }}
.hero-cta .btn {{ padding: 12px 22px; font-size: 15px; }}
.hero-stats {{ display: flex; flex-wrap: wrap; gap: 10px 26px; font-size: 13px; color: var(--muted); }}
.hero-stats b {{ color: var(--text); font-size: 16px; }}
.notice {{ margin-top: 18px; font-size: 13px; color: #d8c58f; background: rgba(242,193,78,.08); border: 1px solid rgba(242,193,78,.3); border-radius: 10px; padding: 10px 14px; }}
/* ---- 通用区块 ---- */
section {{ padding: 38px 0; }}
.sec-head {{ display: flex; align-items: baseline; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin-bottom: 18px; }}
.sec-head h2 {{ margin: 0; font-size: clamp(20px, 2.6vw, 28px); }}
.sec-head .sub {{ color: var(--muted); font-size: 13px; }}
/* ---- 冲刺开机大卡 ---- */
.sprint-card {{ display: grid; grid-template-columns: 250px 1fr; gap: 22px; background: linear-gradient(135deg, #171a24, #12141c); border: 1px solid rgba(242,193,78,.35); border-radius: 18px; padding: 20px; margin-bottom: 18px; box-shadow: var(--shadow); position: relative; overflow: hidden; }}
.sprint-card::after {{ content: ""; position: absolute; right: -40px; top: -40px; width: 160px; height: 160px; border-radius: 50%; background: radial-gradient(circle, rgba(242,193,78,.22), transparent 70%); pointer-events: none; }}
.sprint-title {{ margin: 10px 0 6px; font-size: clamp(20px, 2.6vw, 26px); }}
.sprint-hook {{ color: #cdd4e3; margin: 0 0 16px; }}
.sprint-tags {{ display: flex; gap: 6px; flex-wrap: wrap; }}
.progress {{ height: 12px; background: #232838; border-radius: 999px; overflow: hidden; border: 1px solid var(--line); }}
.progress-bar {{ height: 100%; border-radius: 999px; background: linear-gradient(90deg, #f2c14e, #ff8a3d); box-shadow: 0 0 12px rgba(242,193,78,.5); }}
.progress-num {{ margin-top: 6px; font-size: 14px; color: var(--muted); }}
.progress-num strong {{ color: var(--gold); font-size: 20px; }}
.claim-flag {{ margin-top: 14px; padding: 9px 12px; border-radius: 10px; font-size: 13px; border: 1px solid var(--line); background: #1a1e2b; }}
.claim-flag.active {{ border-color: rgba(229,72,77,.5); background: rgba(229,72,77,.08); color: #ffb3b6; }}
.claim-flag.expired {{ border-color: rgba(154,163,181,.4); color: #c3cad9; }}
.claim-flag.open {{ border-color: rgba(242,193,78,.4); background: rgba(242,193,78,.06); color: #f5d27a; }}
.sprint-foot {{ display: flex; justify-content: space-between; align-items: center; gap: 14px; flex-wrap: wrap; margin-top: 16px; }}
.sprint-actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
.empty-card {{ border: 1px dashed var(--line); border-radius: 14px; padding: 22px; color: var(--muted); text-align: center; background: var(--bg2); }}
/* ---- 海报 ---- */
.poster {{ position: relative; overflow: hidden; border-radius: 10px; background: linear-gradient(155deg, var(--c1), var(--c2) 62%, #05060a); color: #fff; display: flex; flex-direction: column; justify-content: flex-end; padding: 14px; border: 1px solid rgba(255,255,255,.08); isolation: isolate; }}
.poster-grain {{ position: absolute; inset: 0; z-index: -1; opacity: .5; background:
  radial-gradient(120% 80% at 80% 10%, color-mix(in srgb, var(--c3) 45%, transparent), transparent 60%),
  repeating-linear-gradient(0deg, rgba(255,255,255,.035) 0 1px, transparent 1px 4px); }}
.poster-card {{ aspect-ratio: 3 / 4; min-height: 240px; }}
.poster-sprint {{ aspect-ratio: 3 / 4; height: 100%; min-height: 280px; }}
.poster-detail {{ aspect-ratio: 3 / 4; min-height: 260px; }}
.poster-no {{ position: absolute; top: 12px; left: 14px; font-size: 11px; letter-spacing: 2px; opacity: .8; font-weight: 700; }}
.poster-glyph {{ position: absolute; top: 8%; right: -4%; font-size: clamp(90px, 12vw, 150px); font-weight: 900; line-height: 1; color: rgba(255,255,255,.1); -webkit-text-stroke: 1px rgba(255,255,255,.25); }}
.poster-title {{ font-size: 18px; font-weight: 800; line-height: 1.25; text-shadow: 0 2px 10px rgba(0,0,0,.6); }}
.poster-hook {{ font-size: 12px; opacity: .82; margin-top: 6px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }}
.poster-meta {{ font-size: 11px; opacity: .7; margin-top: 8px; letter-spacing: .5px; }}
.poster-clap {{ position: absolute; top: 0; left: 0; right: 0; height: 7px; background: repeating-linear-gradient(115deg, #0d0d0d 0 8px, #f2f2f2 8px 16px); opacity: .85; }}
/* ---- 筛选条 ---- */
.filters {{ position: sticky; top: 56px; z-index: 40; background: rgba(10,11,15,.92); backdrop-filter: blur(8px); border: 1px solid var(--line); border-radius: 14px; padding: 12px; display: flex; flex-direction: column; gap: 10px; margin-bottom: 18px; }}
.filter-row {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
.filter-row .lab {{ font-size: 12px; color: var(--dim); margin-right: 4px; }}
.pill {{ font-size: 13px; padding: 5px 12px; border-radius: 999px; background: #1b2030; border: 1px solid var(--line); color: #c3cad9; cursor: pointer; }}
.pill:hover {{ border-color: #48506a; }}
.pill.on {{ background: var(--gold); color: #1a1405; border-color: var(--gold); font-weight: 700; }}
.filter-row select, .filter-row input {{ background: #1b2030; color: var(--text); border: 1px solid var(--line); border-radius: 9px; padding: 6px 10px; font-size: 13px; outline: none; }}
.filter-row input {{ min-width: 150px; flex: 1; }}
.filter-count {{ font-size: 12px; color: var(--muted); margin-left: auto; }}
/* ---- 提案卡网格 ---- */
.grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(255px, 1fr)); gap: 16px; }}
.card {{ background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden; display: flex; flex-direction: column; transition: transform .15s ease, border-color .15s ease; }}
.card:hover {{ transform: translateY(-3px); border-color: #3b4359; }}
.card.hide {{ display: none; }}
.card-poster {{ padding: 10px 10px 0; }}
.card-body {{ padding: 12px 14px 14px; display: flex; flex-direction: column; gap: 8px; flex: 1; }}
.card-tags {{ display: flex; flex-wrap: wrap; gap: 6px; }}
.card-title {{ margin: 2px 0 0; font-size: 17px; line-height: 1.3; }}
.card-hook {{ margin: 0; color: #bcc4d6; font-size: 13px; flex: 1; }}
.card-claim {{ font-size: 12px; color: #ffb3b6; }}
.card-meta {{ display: flex; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--dim); flex-wrap: wrap; }}
.card-actions {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }}
.card-actions .btn {{ padding: 7px 12px; font-size: 13px; }}
/* ---- 详情面板 ---- */
.overlay {{ position: fixed; inset: 0; background: rgba(0,0,0,.72); z-index: 90; display: none; align-items: flex-start; justify-content: center; padding: 24px 12px; overflow-y: auto; }}
.overlay.open {{ display: flex; }}
.detail {{ width: min(920px, 100%); background: var(--bg2); border: 1px solid var(--line); border-radius: 18px; padding: 20px; position: relative; box-shadow: var(--shadow); }}
.detail-close {{ position: absolute; top: 12px; right: 12px; background: #232838; color: var(--text); border: 1px solid var(--line); border-radius: 10px; width: 36px; height: 36px; font-size: 18px; cursor: pointer; z-index: 2; }}
.detail-head {{ display: grid; grid-template-columns: 230px 1fr; gap: 20px; }}
.detail-hook {{ color: #cdd4e3; margin: 8px 0 14px; font-size: 15px; }}
.meta-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; margin: 14px 0; }}
.meta-item {{ background: #191d29; border: 1px solid var(--line); border-radius: 10px; padding: 8px 10px; font-size: 12px; display: flex; flex-direction: column; gap: 2px; }}
.meta-item span {{ color: var(--dim); }}
.meta-item strong {{ font-size: 13px; color: #e6e9f2; }}
.detail-actions {{ display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-top: 14px; }}
.detail-block {{ margin-top: 22px; }}
.detail-block h4 {{ margin: 0 0 10px; font-size: 16px; color: var(--gold); letter-spacing: .5px; }}
.story p {{ margin: 0 0 10px; color: #c8cfdd; }}
.table-wrap {{ overflow-x: auto; border: 1px solid var(--line); border-radius: 10px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; min-width: 620px; }}
th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; }}
th {{ background: #1a1f2d; color: #dfe4f0; font-weight: 600; white-space: nowrap; }}
tr:last-child td {{ border-bottom: none; }}
.shots {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 12px; }}
.shot-card {{ background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 12px; }}
.shot-no {{ font-size: 12px; color: var(--gold); font-weight: 700; }}
.shot-name {{ font-weight: 700; margin: 2px 0 8px; font-size: 14px; }}
.shot-pic {{ height: 86px; border-radius: 8px; background: repeating-linear-gradient(135deg, #1d2232 0 10px, #191d2a 10px 20px); border: 1px dashed #343b52; display: flex; align-items: center; justify-content: center; color: var(--dim); font-size: 12px; margin-bottom: 8px; }}
.shot-row {{ display: grid; grid-template-columns: 54px 1fr; gap: 6px; font-size: 12px; margin-top: 4px; }}
.shot-row span {{ color: var(--dim); }}
.style-list {{ margin: 0; padding-left: 18px; color: #c8cfdd; font-size: 13px; }}
.style-list li {{ margin-bottom: 4px; }}
.contrib-list {{ margin: 0; padding-left: 18px; color: #c8cfdd; font-size: 13px; }}
.contrib-list li {{ margin-bottom: 4px; }}
/* ---- 已上映墙 ---- */
.release-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 16px; }}
.release-card {{ background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden; display: flex; flex-direction: column; }}
.release-screen {{ aspect-ratio: 16 / 9; background: radial-gradient(circle at 50% 40%, #2a3148, #0c0e14 70%); display: flex; align-items: center; justify-content: center; color: #8b93a8; font-size: 13px; letter-spacing: 2px; }}
.release-body {{ padding: 14px; display: flex; flex-direction: column; gap: 6px; flex: 1; }}
.release-body h3 {{ margin: 0; font-size: 17px; }}
.release-credit {{ margin: 0; font-size: 13px; color: #c3cad9; }}
.release-note {{ margin: 0; font-size: 13px; color: var(--muted); flex: 1; }}
.release-foot {{ display: flex; justify-content: space-between; align-items: center; margin-top: 6px; }}
/* ---- 底部规则 ---- */
.rules {{ background: var(--bg2); border-top: 1px solid var(--line); margin-top: 20px; }}
.rules-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 14px; }}
.rule-card {{ background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 14px; font-size: 13px; color: #c3cad9; }}
.rule-card h3 {{ margin: 0 0 8px; font-size: 15px; color: var(--text); }}
.rule-card ul {{ margin: 0; padding-left: 18px; }}
.rule-card li {{ margin-bottom: 4px; }}
.rule-table {{ width: 100%; min-width: 0; margin-top: 6px; font-size: 12px; }}
.rule-table th, .rule-table td {{ padding: 6px 8px; }}
footer {{ padding: 26px 0 40px; color: var(--dim); font-size: 12px; }}
footer a {{ color: var(--muted); }}
.ai-note {{ margin-top: 14px; padding: 12px 14px; border: 1px solid var(--line); border-radius: 10px; background: #10131b; color: var(--muted); font-size: 12px; line-height: 1.7; }}
/* ---- 移动端 ---- */
@media (max-width: 820px) {{
  .nav {{ display: none; }}
  .hero {{ padding: 40px 0 30px; }}
  .sprint-card {{ grid-template-columns: 1fr; }}
  .sprint-left {{ max-width: 220px; }}
  .poster-sprint {{ min-height: 0; }}
  .detail-head {{ grid-template-columns: 1fr; }}
  .detail-poster {{ max-width: 220px; }}
  .filters {{ position: static; }}
  .grid {{ grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 10px; }}
  .card-title {{ font-size: 15px; }}
  .card-hook {{ font-size: 12px; }}
  .card-actions .btn {{ padding: 6px 9px; font-size: 12px; }}
  .overlay {{ padding: 8px 6px; }}
  .detail {{ padding: 14px; border-radius: 14px; }}
  .shots {{ grid-template-columns: 1fr; }}
}}
@media (max-width: 420px) {{
  .grid {{ grid-template-columns: 1fr 1fr; }}
  .poster-card {{ min-height: 180px; }}
  .poster-title {{ font-size: 14px; }}
  .poster-hook {{ display: none; }}
  .hero-cta .btn {{ width: 100%; justify-content: center; }}
}}
@media (prefers-reduced-motion: reduce) {{ * {{ transition: none !important; scroll-behavior: auto !important; }} }}
</style>
</head>
<body>
<header class="topbar"><div class="wrap topbar-in">
  <a class="brand" href="#top"><span class="clap" aria-hidden="true"><i></i><i></i></span>开源导演局 <span style="color:var(--dim);font-weight:500;font-size:13px">open-director</span></a>
  <nav class="nav">
    <a href="#sprint">🔥 冲刺开机</a>
    <a href="#proposals">🎬 提案展厅</a>
    <a href="#released">🎞 已上映墙</a>
    <a href="#rules">📜 规则</a>
  </nav>
</div></header>

<main id="top">
<div class="hero"><div class="wrap">
  <span class="hero-kicker">OPEN DIRECTOR · 开源短片共创</span>
  <h1>下一条片子拍什么、<br>谁来当导演，<em>大家投票说了算</em>。</h1>
  <p class="lead">「开源导演局」不是主理人的个人选题号。任何人都能提点子、投算力券、<strong>认领导演</strong>、用 PR 贡献分镜台词——一题可以多拍，同一主题欢迎不同导演各拍一版。</p>
  <div class="hero-cta">
    <a class="btn btn-primary" href="#proposals" id="cta-director">🎬 我想当导演</a>
    <a class="btn btn-ghost" href="{esc(ISSUE_NEW)}" target="_blank" rel="noopener">💡 我要提案</a>
    <a class="btn btn-ghost" href="{esc(cfg.repo_url())}/issues?q=is%3Aissue+label%3A%22状态%3A冲刺开机%22" target="_blank" rel="noopener">去投票 →</a>
  </div>
  <div class="hero-stats">
    <span>本季：<b>{esc(season["label"])}</b>（还剩 {season["days_until_end"]} 天）</span>
    <span>开机门槛：<b>{threshold} 券</b></span>
    <span>每月名额：<b>{slots} 部</b></span>
    <span>冲刺中：<b>{n_sprint} 部</b></span>
    <span>提案池：<b>{len(data["proposals"])} 部</b></span>
  </div>
  {data_fresh}
</div></div>

<section id="sprint"><div class="wrap">
  <div class="sec-head">
    <h2>🔥 冲刺开机</h2>
    <span class="sub">有效券数到门槛（{threshold} 券）的提案在这里排队。注意：<strong>门槛到了≠自动开拍</strong>，还要有人认领导演、主理人审核通过、且排得上当月名额（每月最多 {slots} 部）；没排上的<strong>保留券数进入下期</strong>，不用重新拉票。已投出的券永不清零，换季也不掉冲刺。</span>
  </div>
  {sprint_html}
</div></section>

<section id="proposals"><div class="wrap">
  <div class="sec-head">
    <h2>🎬 提案展厅</h2>
    <span class="sub">点卡片「看分镜」看 60 秒节奏表、6 镜头分镜与风格参考词；投票和认领都在提案 Issue 的评论区。</span>
  </div>
  <div class="filters" role="search">
    <div class="filter-row" id="f-status">
      <span class="lab">状态</span>
      <button class="pill on" data-v="all" type="button">全部</button>
      <button class="pill" data-v="sprint" type="button">🔥 冲刺开机</button>
      <button class="pill" data-v="collecting" type="button">🌱 征集中</button>
      <button class="pill" data-v="claimed" type="button">🎬 已认领</button>
      <button class="pill" data-v="recruiting" type="button">🎬 招募导演</button>
      <button class="pill" data-v="released" type="button">✅ 已上映</button>
      <button class="pill" data-v="dormant" type="button">💤 休眠</button>
    </div>
    <div class="filter-row" id="f-orient">
      <span class="lab">画幅</span>
      <button class="pill on" data-v="all" type="button">不限</button>
      <button class="pill" data-v="vertical" type="button">竖屏</button>
      <button class="pill" data-v="horizontal" type="button">横屏</button>
    </div>
    <div class="filter-row" id="f-diff">
      <span class="lab">难度</span>
      <button class="pill on" data-v="all" type="button">不限</button>
      <button class="pill" data-v="低" type="button">低</button>
      <button class="pill" data-v="中" type="button">中</button>
      <button class="pill" data-v="高" type="button">高</button>
      <select id="f-genre" aria-label="按风格筛选"><option value="all">全部风格</option>{genre_opts}</select>
      <select id="f-sort" aria-label="排序">
        <option value="rank">排序：默认</option>
        <option value="votes">券数从高到低</option>
        <option value="new">编号从新到旧</option>
        <option value="dur-asc">时长短→长</option>
        <option value="dur-desc">时长长→短</option>
      </select>
      <input id="f-q" type="search" placeholder="搜标题 / 钩子 / 风格…" aria-label="搜索提案">
      <span class="filter-count" id="f-count"></span>
    </div>
  </div>
  <div class="grid" id="grid" data-threshold="{threshold}">{cards_html}</div>
  <div class="empty-card" id="grid-empty" style="display:none;margin-top:14px">没有符合条件的提案，换个筛选试试。</div>
  <noscript><style>.filters{{display:none}}</style></noscript>
</div></section>

<section id="released"><div class="wrap">
  <div class="sec-head">
    <h2>🎞 已上映墙</h2>
    <span class="sub">成片外链 + 导演署名 + 提案人署名 + 共创贡献者名单。每个版本都按「AI 生成」标识规范标注。</span>
  </div>
  <div class="release-grid">{release_html}</div>
</div></section>
</main>

<section class="rules" id="rules"><div class="wrap">
  <div class="sec-head"><h2>📜 规则速览</h2><span class="sub">与 <a href="{esc(cfg.repo_url())}/blob/main/GOVERNANCE.md" target="_blank" rel="noopener">GOVERNANCE.md</a> 和 <code>config.json</code> 同源</span></div>
  <div class="rules-grid">
    <div class="rule-card"><h3>🪙 算力券是什么</h3><ul>
      <li>算力券只是<strong>喜爱程度的票数</strong>：不是钱、不是币，不能充值、购买、提现、转让，也不兑换真实 GPU 算力。</li>
      <li>每人每天（北京时间自然日）免费获得 <strong>{rules["daily_vouchers"]} 张</strong>；当天没用完的留着；余额<strong>跨提案共用</strong>。</li>
      <li>单条评论投 1–{rules["vote_max_per_comment"]} 张（<code>/vote 2</code> 或 <code>投票 2</code>，<code>投票</code> 默认 {rules["default_vote"]} 张）；每人同一提案累计最多 <strong>{rules["per_proposal_vote_cap"]} 张</strong>。</li>
      <li>每 {rules["season_weeks"]} 周（{rules["season_days"]} 天）一季：换季只清<strong>未投出</strong>的余额；<strong>已投出的券永不清零</strong>（撤回才扣减）——门槛按有效券数算，换季不掉冲刺。</li>
      <li>撤回：<code>/unvote</code> 撤回你本季在该提案投出的券。</li>
      <li>👍 reaction 只是热度，不计券。</li>
    </ul></div>
    <div class="rule-card"><h3>🚦 开机绿灯三条件</h3><ul>
      <li>算力券达到当期门槛（当前 <strong>{threshold} 券</strong>）。</li>
      <li>有人认领导演（<code>/claim 制作思路 + 预计交付日期</code>），主理人确认。</li>
      <li>主理人内容/版权审核通过，并给当月开机名额。</li>
      <li><strong>每月开机名额有限（当前默认每月最多 {slots} 部）</strong>。门槛到了不自动欠债开拍，而是进入「待立项确认」，有档期才排产；没排上的保留券数进入下期（已投出的券不清零，换季不掉冲刺）。</li>
    </ul></div>
    <div class="rule-card"><h3>🎬 导演认领</h3><ul>
      <li>任何人在提案 Issue 评论 <code>/claim</code>（或「认领导演」）并附一句制作思路与预计交付日期。</li>
      <li>认领锁定期 <strong>{rules["claim_lock_days"]} 天</strong>；到期未交样片或明确进度才自动释放回池。锁定期内发过进度/样片评论，或主理人已 <code>/confirm @导演</code> 的，不再自动释放。</li>
      <li>可顺延一次：主理人 <code>/extend</code>，新截止 = max(批准时间, 原截止) + {rules["claim_extension_days"]} 天（再 {rules["claim_extension_days"]} 天）。</li>
      <li>多人竞争时，主理人按「方案靠谱度 + 过往成片」公开指认。</li>
      <li>成片片头/片尾、Issue、展厅页都要署：导演 + 提案人 + 共创贡献者。</li>
    </ul></div>
    <div class="rule-card"><h3>⚖️ 版权与 AI 标识</h3><ul>
      <li>投稿即授予本项目非独占的改编与拍摄权（保留署名），鼓励「一题多拍」。</li>
      <li>禁止搬运侵权剧本、未授权真人肖像、名人换脸、血腥违法或政治敏感题材。</li>
      <li>AI 生成的画面/配音/配乐发布时按平台规则标注「AI 生成」。</li>
      <li>主理人保留对不合规内容的下架权。</li>
    </ul></div>
  </div>
  <div class="ai-note">
    <strong>版权与 AI 标识声明：</strong>本站代码以 <strong>MIT</strong> 许可开源；提案故事文本默认以 <strong>CC BY 4.0</strong> 授权（投稿即视为同意，保留署名）。展厅内所有海报为 CSS 概念占位图，不是成片画面。已上映内容如含 AI 生成画面、配音或配乐，均已按平台规则标注「AI 生成」；如发现侵权或不当内容，请在仓库提 Issue，主理人将核实下架。算力券仅为社区互动积分，不具有任何货币价值。
  </div>
</div></section>

<footer><div class="wrap">
  <p>开源导演局 open-director · <a href="{esc(cfg.repo_url())}" target="_blank" rel="noopener">GitHub 仓库</a> · <a href="{esc(ISSUE_NEW)}" target="_blank" rel="noopener">提提案</a> · <a href="{esc(ISSUE_RULE_NEW)}" target="_blank" rel="noopener">规则建议 / 报 Bug</a> · <a href="{esc(cfg.repo_url())}/blob/main/GOVERNANCE.md" target="_blank" rel="noopener">治理章程</a></p>
  <p>本页由 <code>scripts/build_site.py</code> 在 {esc(gen)} 生成（北京时间）· 纯静态、无追踪、无外链资源 · 每月开机名额 {slots} 部 · 门槛 {threshold} 券</p>
</div></footer>

<div class="overlay" id="overlay" role="dialog" aria-modal="true" aria-labelledby="detail-title">
  <div class="detail" id="detail"><button class="detail-close" id="detail-close" type="button" aria-label="关闭">✕</button><div id="detail-content"></div></div>
</div>

<script id="detail-data" type="application/json">{details_json}</script>
<script>
(function () {{
  var DETAILS = JSON.parse(document.getElementById('detail-data').textContent);
  var overlay = document.getElementById('overlay');
  var content = document.getElementById('detail-content');
  function openDetail(id) {{
    if (!DETAILS[id]) return;
    content.innerHTML = DETAILS[id];
    overlay.classList.add('open');
    document.body.style.overflow = 'hidden';
    overlay.scrollTop = 0;
  }}
  function closeDetail() {{ overlay.classList.remove('open'); document.body.style.overflow = ''; }}
  document.getElementById('grid').addEventListener('click', function (e) {{
    var b = e.target.closest('[data-open]');
    if (b) openDetail(b.getAttribute('data-open'));
  }});
  document.getElementById('detail-close').addEventListener('click', closeDetail);
  overlay.addEventListener('click', function (e) {{ if (e.target === overlay) closeDetail(); }});
  document.addEventListener('keydown', function (e) {{ if (e.key === 'Escape') closeDetail(); }});
  var cta = document.getElementById('cta-director');
  if (cta) cta.addEventListener('click', function () {{ /* 跳转到提案区，卡片里可认领 */ }});

  // ---- 筛选 + 搜索 + 排序 ----
  var grid = document.getElementById('grid');
  var cards = Array.prototype.slice.call(grid.querySelectorAll('.card'));
  var state = {{ status: 'all', orient: 'all', diff: 'all', genre: 'all', q: '', sort: 'rank' }};
  function bindGroup(containerId, key) {{
    var box = document.getElementById(containerId);
    box.addEventListener('click', function (e) {{
      var p = e.target.closest('.pill');
      if (!p) return;
      box.querySelectorAll('.pill').forEach(function (x) {{ x.classList.remove('on'); }});
      p.classList.add('on');
      state[key] = p.getAttribute('data-v');
      apply();
    }});
  }}
  // 画幅与难度是两个独立容器，各自绑定，互不清空对方的高亮/状态。
  bindGroup('f-status', 'status');
  bindGroup('f-orient', 'orient');
  bindGroup('f-diff', 'diff');
  document.getElementById('f-genre').addEventListener('change', function (e) {{ state.genre = e.target.value; apply(); }});
  document.getElementById('f-sort').addEventListener('change', function (e) {{ state.sort = e.target.value; apply(); }});
  var qTimer = null;
  document.getElementById('f-q').addEventListener('input', function (e) {{
    clearTimeout(qTimer);
    qTimer = setTimeout(function () {{ state.q = e.target.value.trim().toLowerCase(); apply(); }}, 120);
  }});
  function apply() {{
    var shown = 0;
    cards.forEach(function (c) {{
      var ok = true;
      var st = c.getAttribute('data-status');
      if (state.status !== 'all') {{
        if (state.status === 'recruiting') {{
          ok = ok && c.getAttribute('data-rec') === '1';  // 招募导演：还缺导演的提案（没有活跃认领，且不在已认领/试映/已上映/未过审）
        }} else if (state.status === 'released') {{
          ok = ok && c.getAttribute('data-released') === '1';
        }} else if (state.status === 'sprint') {{
          ok = ok && (st === 'sprint' || (c.getAttribute('data-votes') >= {threshold} && (st === 'collecting' || st === 'dormant')));
        }} else {{
          ok = ok && st === state.status;
        }}
      }}
      if (state.orient !== 'all') ok = ok && c.getAttribute('data-orient') === state.orient;
      if (state.diff !== 'all') ok = ok && c.getAttribute('data-diff') === state.diff;
      if (state.genre !== 'all') ok = ok && c.getAttribute('data-genre') === state.genre;
      if (state.q) ok = ok && c.getAttribute('data-search').indexOf(state.q) !== -1;
      c.classList.toggle('hide', !ok);
      if (ok) shown++;
    }});
    var sorted = cards.slice().sort(function (a, b) {{
      var va = +a.getAttribute('data-votes'), vb = +b.getAttribute('data-votes');
      var ia = +a.getAttribute('data-id'), ib = +b.getAttribute('data-id');
      var da = +a.getAttribute('data-dur'), db = +b.getAttribute('data-dur');
      if (state.sort === 'votes') return vb - va || ia - ib;
      if (state.sort === 'new') return ib - ia;
      if (state.sort === 'dur-asc') return da - db || ia - ib;
      if (state.sort === 'dur-desc') return db - da || ia - ib;
      return +a.getAttribute('data-rank') - +b.getAttribute('data-rank');
    }});
    sorted.forEach(function (c) {{ grid.appendChild(c); }});
    document.getElementById('f-count').textContent = '显示 ' + shown + ' / ' + cards.length + ' 部';
    document.getElementById('grid-empty').style.display = shown ? 'none' : 'block';
  }}
  apply();
}})();
</script>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 open-director 静态展厅")
    ap.add_argument("--out", default=str(ROOT / "_site"), help="输出目录（默认 _site）")
    ap.add_argument("--proposals", default=str(ROOT / "proposals"), help="proposals 目录")
    ap.add_argument("--snapshot", default=str(ROOT / "data" / "snapshot.json"), help="账本快照路径")
    ap.add_argument("--releases", default=str(ROOT / "data" / "releases.json"), help="已上映清单路径")
    ap.add_argument("--catalog", default=str(ROOT / "scripts" / "proposals_catalog.json"), help="种子提案目录（可选）")
    ap.add_argument("--config", default=None, help="config.json 路径")
    ap.add_argument("--now", default=None, help="注入当前时间（ISO），默认取系统时间（北京时间）")
    ap.add_argument("--open", action="store_true", help="生成后用默认浏览器打开（本地预览）")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    now = parse_dt(args.now) if args.now else datetime.now(BEIJING)
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    data = build_data(cfg, Path(args.proposals), Path(args.snapshot), Path(args.releases), Path(args.catalog), now)
    html_text = render_html(data, cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    index = out_dir / "index.html"
    index.write_text(html_text, encoding="utf-8", newline="\n")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    blocked = data.get("blocked_community", 0)
    blocked_note = f"，红线拦截 {blocked} 条" if blocked else ""
    print(f"生成 {index}（{len(html_text.encode('utf-8'))} 字节，{len(data['proposals'])} 部提案（种子 {data['seed_count']} + 社区 {data['community_count']}），冲刺 {len(data['sprint'])} 部，已上映 {len(data['releases'])} 部，快照={'有' if data['has_snapshot'] else '无（离线模式）'}{blocked_note}）")
    if args.open:
        import webbrowser
        webbrowser.open(index.as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
