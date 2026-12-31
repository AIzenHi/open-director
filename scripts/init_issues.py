#!/usr/bin/env python3
"""init_issues.py — 建仓后一次性创建 5 个种子提案 Issue（幂等）。

需要本机已登录 GitHub CLI（gh auth login）且有仓库写权限：
    python scripts/init_issues.py --dry-run   # 只打印将创建的 Issue（标题/标签/正文长度），不联网
    python scripts/init_issues.py             # 真正调用 gh issue create
    python scripts/init_issues.py --repo AIzenHi/open-director

每个种子提案 Issue：
- 标题：`提案：<标题>`（例如 `提案：雨的第七种写法`）
- 标签：`提案`、`状态:征集中`、`难度:低/中/高`
- 正文：`proposal.md` 全文 + 隐藏的 `<!-- slug: 001-雨的第七种写法 -->`（展厅靠它把投票数据挂到对应种子提案）
  + `<!-- VOTE_STATS_START -->…<!-- VOTE_STATS_END -->` 占位（机器人第一次同步时填上实时统计）。
- 幂等：已存在带同一 slug 注释的 Issue，或同标题 Issue 时跳过。
先跑 `python scripts/init_labels.py` 把标签建好（gh issue create 遇到不存在的标签会报错）。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PROPOSAL_LABEL = "提案"
STATUS_COLLECTING = "状态:征集中"


def _slug_comment(dir_name: str) -> str:
    return f"<!-- slug: {dir_name} -->"


def difficulty_from_text(text: str) -> str:
    m = re.search(r"^\|\s*制作难度\s*\|\s*([^\n|]+?)\s*\|", text, re.M)
    raw = m.group(1) if m else ""
    for d in ("低", "中", "高"):
        if d in raw:
            return d
    return "中"


def title_from_text(text: str, dir_name: str) -> str:
    m = re.search(r"^#\s+(.+?)\s*$", text, re.M)
    title = m.group(1).strip() if m else dir_name
    # 「001 · 雨的第七种写法」→「雨的第七种写法」
    title = re.sub(r"^\d{3}\s*[·.\-、:：]\s*", "", title)
    return title


def build_issue_specs(proposals_dir: Path | None = None) -> list[dict[str, Any]]:
    """扫描 proposals/*/proposal.md，生成 5 条 Issue 规格（纯函数，--dry-run 与测试共用）。"""
    base = proposals_dir or (ROOT / "proposals")
    specs: list[dict[str, Any]] = []
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        f = d / "proposal.md"
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8").replace("\r\n", "\n")
        title = title_from_text(text, d.name)
        diff = difficulty_from_text(text)
        labels = [PROPOSAL_LABEL, STATUS_COLLECTING, f"难度:{diff}"]
        body = f"{_slug_comment(d.name)}\n\n{text.rstrip()}\n"
        specs.append({
            "slug": d.name,
            "title": f"提案：{title}",
            "labels": labels,
            "difficulty": diff,
            "body": body,
        })
    return specs


def _run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def existing_issues(repo: str) -> list[dict[str, Any]]:
    """列出仓库全部 Issue（含正文，用来检查 slug 注释）；gh 不支持时返回空列表。"""
    r = _run(["gh", "issue", "list", "--repo", repo, "--state", "all", "--limit", "200", "--json", "number,title,body"])
    if r.returncode != 0:
        return []
    try:
        return json.loads(r.stdout or "[]")
    except ValueError:
        return []


def is_already_created(spec: dict[str, Any], issues: list[dict[str, Any]]) -> int | None:
    slug_c = _slug_comment(spec["slug"])
    for it in issues:
        if slug_c in str(it.get("body") or ""):
            return int(it.get("number", 0)) or None
    for it in issues:
        if str(it.get("title", "")).strip() == spec["title"]:
            return int(it.get("number", 0)) or None
    return None


def create_issue(repo: str, spec: dict[str, Any]) -> tuple[bool, str]:
    import tempfile
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as tf:
        tf.write(spec["body"])
        body_file = tf.name
    try:
        cmd = ["gh", "issue", "create", "--repo", repo, "--title", spec["title"], "--body-file", body_file]
        for lb in spec["labels"]:
            cmd += ["--label", lb]
        r = _run(cmd)
        if r.returncode != 0:
            return False, (r.stderr or r.stdout).strip()[:300]
        return True, (r.stdout or "").strip()
    finally:
        try:
            Path(body_file).unlink()
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="创建 5 个种子提案 Issue")
    ap.add_argument("--repo", default=None, help="owner/name；默认读 config.json")
    ap.add_argument("--dry-run", action="store_true", help="只打印将创建的 Issue，不联网、不调用 gh")
    args = ap.parse_args(argv)
    repo = args.repo
    if not repo:
        repo = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["repo"]
    specs = build_issue_specs()
    if len(specs) != 5:
        print(f"警告：找到 {len(specs)} 条种子提案（预期 5 条）", file=sys.stderr)
    if args.dry_run:
        for s in specs:
            print(f"- {s['title']}  标签={s['labels']}  slug={s['slug']}  正文 {len(s['body'])} 字")
        print(f"# 共 {len(specs)} 个种子提案 Issue（先用 init_labels.py 建标签；gh issue create 幂等跳过已存在的）")
        return 0
    if not shutil.which("gh"):
        print("没找到 gh（GitHub CLI）。先安装并 gh auth login；或加 --dry-run 只看规格。", file=sys.stderr)
        return 2
    issues = existing_issues(repo)
    failed = 0
    for s in specs:
        num = is_already_created(s, issues)
        if num:
            print(f"[skip] 已存在 #{num} {s['title']}")
            continue
        ok, info = create_issue(repo, s)
        if ok:
            print(f"[ok] {s['title']} -> {info}")
        else:
            failed += 1
            print(f"[fail] {s['title']}: {info}", file=sys.stderr)
    print(f"完成：{len(specs) - failed}/{len(specs)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
