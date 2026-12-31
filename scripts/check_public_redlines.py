#!/usr/bin/env python3
"""公开红线扫描：仓库文本 + 生成展厅 HTML。

扫两类东西：
1. **身份标签禁词**（最高优先）：任何文件、示例、网页、引流文案都不得出现或暗示
   体制内/公职身份标签；对外公开身份只能是「AI 实践者／内容创作者／开源发起人」。
2. **隐私串**：本机用户目录路径、账号名等。

白名单只有两处，且都是设计上必须的：
- `scripts/check_public_redlines.py`：扫描器自身要携带词表（词用 \\u 转义写，不出现明文）。
- `tests/test_redlines.py`：自测必须投喂禁词样例才能证明扫描器抓得住。
- `GOVERNANCE.md` 里夹在 `<!-- redline-allow:start -->` 与 `<!-- redline-allow:end -->`
  之间的规则条款段落，用于列举「禁止哪些身份标签」本身；其它文件里写同样的标记无效。

用法：
    python scripts/check_public_redlines.py            # 扫全仓（含 _site/ 如已生成）
    python scripts/check_public_redlines.py --root .   # 指定根目录
    python scripts/check_public_redlines.py --no-site  # 不扫 _site/
命中 → 打印位置并以退出码 1 结束；0 命中 → 退出码 0。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT_DEFAULT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# 词表
# ---------------------------------------------------------------------------
# 身份标签禁词（中文词）。用 \u 转义写，避免扫描器自身命中自己的词表。
IDENTITY_WORDS: tuple[str, ...] = (
    "\u4f53\u5236\u5185",          # 体制内
    "\u516c\u52a1\u5458",          # 公务员
    "\u7f16\u5236",                # 编制
    "\u4e8b\u4e1a\u7f16",          # 事业编
    "\u673a\u5173",                # 机关
    "\u5355\u4f4d",                # 单位
    "\u516c\u6587",                # 公文
    "\u9886\u5bfc",                # 领导
    "\u79d1\u5ba4",                # 科室
    "\u9074\u9009",                # 遴选
    "\u53bf\u57ce\u516c\u804c",    # 县城公职
    # 同类衍生说法（同样是身份标签，一并不允许）
    "\u4e8b\u4e1a\u5355\u4f4d",    # 事业单位
    "\u516c\u804c\u4eba\u5458",    # 公职人员
    "\u56fd\u5bb6\u516c\u52a1\u5458",  # 国家公务员
    "\u5f53\u5c40\u8005",          # 当局者
    "\u8003\u7f16",                # 考编
    "\u5165\u7f16",                # 入编
    "\u526f\u5904",                # 副处
    "\u6b63\u5904",                # 正处
    "\u79d1\u957f",                # 科长
    "\u5904\u957f",                # 处长
    "\u5c40\u957f",                # 局长
    "\u9886\u5bfc\u5e72\u90e8",    # 领导干部
    "\u673a\u5173\u5355\u4f4d",    # 机关单位
    "\u884c\u653f\u7f16\u5236",    # 行政编制
    "\u4e8b\u4e1a\u7f16\u5236",    # 事业编制
    "\u56fd\u5bb6\u673a\u5173",    # 国家机关
)

# 隐私串：正则（不区分大小写）
PRIVACY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("本机用户目录路径", r"[A-Za-z]:\\+Users\\+[A-Za-z0-9_.\-]+"),
    ("Windows 用户目录", r"\\Users\\[A-Za-z0-9_.\-]+"),
    ("Administrator 账号", r"\bAdministrator\b"),
    ("aizenking 账号", r"\baizenking\b"),
    ("旧账号/邮箱串", r"aizenking@[A-Za-z0-9.\-]+"),
)

# 合法短语里恰好包含禁词子串的情况：扫描前先屏蔽（只屏蔽这几个固定短语本身）。
# 「认领导演」= 认领 + 导演（本平台法定指令词），其中的「领导」不是身份标签。
SAFE_PHRASES: tuple[str, ...] = (
    "\u8ba4\u9886\u5bfc\u6f14",  # 认领导演
)

# 设计上必须携带禁词/样例的文件（相对路径，正斜杠）
ALLOW_FILES: frozenset[str] = frozenset({
    "scripts/check_public_redlines.py",
    "tests/test_redlines.py",
})

# 只有这个文件里的 redline-allow 区块被承认
ALLOW_BLOCK_FILE = "GOVERNANCE.md"
ALLOW_START = "<!-- redline-allow:start -->"
ALLOW_END = "<!-- redline-allow:end -->"

BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".pdf", ".zip", ".gz", ".7z",
    ".pyc", ".pyo", ".exe", ".dll", ".so", ".mp4", ".mov", ".mp3", ".wav", ".woff", ".woff2",
}
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".idea", ".vscode"}
MAX_BYTES = 2 * 1024 * 1024  # 单文件超过 2MB 不扫（本仓不会有）


def _compile() -> list[tuple[str, re.Pattern[str]]]:
    pats: list[tuple[str, re.Pattern[str]]] = []
    for w in IDENTITY_WORDS:
        pats.append((w, re.compile(re.escape(w))))
    for label, rx in PRIVACY_PATTERNS:
        pats.append((f"[隐私:{label}]", re.compile(rx, re.IGNORECASE)))
    return pats


def _allow_ranges(text: str) -> list[tuple[int, int]]:
    """返回允许区间的 (起始行号, 结束行号)，1 起算，含首尾。"""
    ranges: list[tuple[int, int]] = []
    start: int | None = None
    for i, line in enumerate(text.splitlines(), 1):
        if ALLOW_START in line and start is None:
            start = i
        elif ALLOW_END in line and start is not None:
            ranges.append((start, i))
            start = None
    return ranges


def scan_text(text: str, rel_path: str = "", allow_blocks: bool = False) -> list[dict[str, object]]:
    """扫描一段文本，返回命中列表 [{path, line, col, word, excerpt}]。"""
    hits: list[dict[str, object]] = []
    if rel_path.replace("\\", "/") in ALLOW_FILES:
        return hits
    patterns = _compile()
    ranges = _allow_ranges(text) if (allow_blocks and rel_path.replace("\\", "/") == ALLOW_BLOCK_FILE) else []
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        if any(a <= lineno <= b for a, b in ranges):
            continue
        line = raw_line
        for phrase in SAFE_PHRASES:
            line = line.replace(phrase, "\u2588" * len(phrase))  # 等长占位，列号不变
        for word, rx in patterns:
            for m in rx.finditer(line):
                hits.append({
                    "path": rel_path,
                    "line": lineno,
                    "col": m.start() + 1,
                    "word": word,
                    "excerpt": raw_line.strip()[:120],
                })
    return hits


def iter_files(root: Path, include_site: bool = True) -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        rel_dir = Path(dirpath).relative_to(root)
        if not include_site and rel_dir.parts and rel_dir.parts[0] == "_site":
            continue
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.suffix.lower() in BINARY_EXT:
                continue
            try:
                if p.stat().st_size > MAX_BYTES:
                    continue
            except OSError:
                continue
            out.append(p)
    return out


def scan_repo(root: Path, include_site: bool = True, extra_texts: dict[str, str] | None = None) -> tuple[list[dict[str, object]], int]:
    hits: list[dict[str, object]] = []
    scanned = 0
    for p in iter_files(root, include_site=include_site):
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        scanned += 1
        rel = p.relative_to(root).as_posix()
        hits.extend(scan_text(text, rel, allow_blocks=True))
    for rel, text in (extra_texts or {}).items():
        scanned += 1
        hits.extend(scan_text(text, rel, allow_blocks=False))
    return hits, scanned


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _force_utf8()
    ap = argparse.ArgumentParser(description="open-director 公开红线扫描")
    ap.add_argument("--root", default=str(ROOT_DEFAULT), help="仓库根目录（默认本仓库）")
    ap.add_argument("--no-site", action="store_true", help="不扫 _site/ 生成的展厅")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出命中")
    ap.add_argument("--quiet", action="store_true", help="只输出汇总行")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.exists():
        print(f"目录不存在：{root}", file=sys.stderr)
        return 2
    hits, scanned = scan_repo(root, include_site=not args.no_site)
    if args.json:
        print(json.dumps({"scanned_files": scanned, "hit_count": len(hits), "hits": hits}, ensure_ascii=False, indent=2))
    elif hits:
        for h in hits:
            print(f"{h['path']}:{h['line']}:{h['col']}: 命中「{h['word']}」  >> {h['excerpt']}")
        print(f"\n公开红线扫描：扫了 {scanned} 个文件，命中 {len(hits)} 处 —— 不通过。", file=sys.stderr)
    else:
        site_note = "（含 _site/）" if not args.no_site else "（不含 _site/）"
        print(f"公开红线扫描：扫了 {scanned} 个文件{site_note}，0 命中 —— 通过。")
    if hits:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
