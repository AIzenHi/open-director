#!/usr/bin/env python3
"""init_labels.py — 一次性创建仓库标签（幂等：已存在会跳过）。

需要本机已登录 GitHub CLI（gh auth login）且有仓库写权限：
    python scripts/init_labels.py                 # 默认仓库读 config.json 的 repo
    python scripts/init_labels.py --repo AIzenHi/open-director
    python scripts/init_labels.py --dry-run       # 只打印将执行的 gh 命令

标签清单与 scripts/votes.py 里的常量、GOVERNANCE.md 的状态流转一致：
- 类型：提案、认领招募、规则建议
- 状态：状态:征集中、状态:冲刺开机、状态:已认领、状态:试映中、状态:已上映、状态:休眠、状态:未过审
- 认领：导演认领中、红线待改
- 难度：难度:低、难度:中、难度:高
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (名称, 颜色 hex 不带 #, 说明)
LABELS: list[tuple[str, str, str]] = [
    # 类型
    ("提案", "1d76db", "观众提交的短片点子，进入算力券投票池"),
    ("认领招募", "c2e0c6", "这条提案欢迎导演认领（可选标签，主理人手动挂）"),
    ("规则建议", "d4c5f9", "对规则、机器人、展厅的建议或问题单"),
    # 状态
    ("状态:征集中", "0e8a16", "🌱 征集中：正在收算力券与想法"),
    ("状态:冲刺开机", "fbca04", "🔥 冲刺开机：券已达门槛，等待认领导演、主理人审核与当月名额"),
    ("状态:已认领", "b60205", "🎬 已认领/制作中：导演已确认，锁定制作"),
    ("状态:试映中", "d93f0b", "🎞 试映中：样片已出，收集中"),
    ("状态:已上映", "5319e7", "✅ 已上映：成片已发布，展厅上墙"),
    ("状态:休眠", "e4e669", "💤 休眠：到期未达门槛或认领超时，可被新券唤醒"),
    ("状态:未过审", "000000", "🚫 未过审：版权/内容审核未通过，不排产"),
    # 认领
    ("导演认领中", "0052cc", "有导演在锁定期内认领（到期未交样片自动释放；主理人 /confirm 后摘掉）"),
    ("红线待改", "e11d21", "提案标题/摘要命中公开红线禁词，暂时不进展厅；改干净后机器人自动摘掉并恢复"),
    # 难度
    ("难度:低", "c5def5", "新手导演可尝试：空镜/剪影为主，镜头少"),
    ("难度:中", "bfdadc", "需要一定分镜与声音设计"),
    ("难度:高", "f9d0c4", "大场面/多角色/复杂一致性，建议有经验导演接手"),
]


def build_commands(repo: str) -> list[list[str]]:
    cmds = []
    for name, color, desc in LABELS:
        cmds.append(["gh", "label", "create", name, "--repo", repo, "--color", color, "--description", desc, "--force"])
    return cmds


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="创建 open-director 仓库标签")
    ap.add_argument("--repo", default=None, help="owner/name；默认读 config.json")
    ap.add_argument("--dry-run", action="store_true", help="只打印命令，不执行")
    args = ap.parse_args(argv)
    repo = args.repo
    if not repo:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        repo = cfg["repo"]
    cmds = build_commands(repo)
    if args.dry_run:
        for c in cmds:
            print(" ".join(f'"{x}"' if " " in x or ":" in x else x for x in c))
        print(f"# 共 {len(cmds)} 个标签（--force 会更新同名标签的颜色/说明，可安全重跑）")
        return 0
    if not shutil.which("gh"):
        print("没找到 gh（GitHub CLI）。先安装并 gh auth login；或加 --dry-run 只打印命令。", file=sys.stderr)
        return 2
    failed = 0
    for c in cmds:
        r = subprocess.run(c, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            failed += 1
            print(f"[fail] {c[3]}: {r.stderr.strip()[:200]}", file=sys.stderr)
        else:
            print(f"[ok] {c[3]}")
    print(f"完成：{len(cmds) - failed}/{len(cmds)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
