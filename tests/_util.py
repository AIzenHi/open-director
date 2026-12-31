"""测试共用小工具（只用标准库）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.config import load_config  # noqa: E402
from scripts.votes import Comment, Ledger  # noqa: E402

CFG = load_config()
FIXTURES = Path(__file__).resolve().parent / "fixtures"
# 固定「现在」：2026-12-31 12:00 北京时间（S13 赛季内）
NOW = "2026-12-31T12:00:00+08:00"

_next_id = [500000]


def mk_comment(author: str, body: str, at: str, cid: int | None = None) -> Comment:
    if cid is None:
        _next_id[0] += 1
        cid = _next_id[0]
    return Comment(id=cid, author=author, body=body, created_at=at)


def new_ledger(labels: list[str] | None = None, number: int = 12) -> tuple[Ledger, int]:
    """建一个带单条提案的账本；labels 默认 ['提案', '状态:征集中']。"""
    ledger = Ledger(CFG)
    ledger.ensure_proposal(number, title="测试提案", url=f"https://github.com/AIzenHi/open-director/issues/{number}",
                           labels=list(labels if labels is not None else ["提案", "状态:征集中"]))
    return ledger, number


def day(n: int, hour: int = 9, minute: int = 0) -> str:
    """2026-12 的某一天（北京时间），n 为日。"""
    return f"2026-12-{n:02d}T{hour:02d}:{minute:02d}:00+08:00"
