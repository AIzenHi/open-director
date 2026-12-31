"""配置的唯一来源：仓库根目录的 config.json。

代码默认值、README / GOVERNANCE 里写的数值、展厅底部的规则速览，
全部从这一份配置来。改规则只改 config.json 一处。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"

# 北京时间固定 UTC+8（无夏令时），不依赖系统时区库。
BEIJING = timezone(timedelta(hours=8))


def parse_dt(value: str | datetime) -> datetime:
    """把 ISO 时间字符串解析成带时区的 datetime；没带时区的按北京时间理解。"""
    if isinstance(value, datetime):
        dt = value
    else:
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING)
    return dt.astimezone(BEIJING)


def beijing_date(value: str | datetime | date) -> date:
    """北京时间自然日。传 date 时原样返回。"""
    if isinstance(value, datetime):
        return parse_dt(value).date()
    if isinstance(value, date):
        return value
    return parse_dt(value).date()


@dataclass(frozen=True)
class Config:
    daily_vouchers: int
    default_vote: int
    vote_max_per_comment: int
    per_proposal_vote_cap: int
    threshold: int
    monthly_slots: int
    claim_lock_days: int
    claim_extension_days: int
    season_weeks: int
    season_days: int
    season_epoch: date
    maintainers: tuple[str, ...]
    repo: str
    timezone_offset_hours: int

    # ---- 赛季（每 4 周 = 28 天为一季，固定锚点，不随运行时间漂移） ----
    def season_index(self, d: date) -> int:
        return (d - self.season_epoch).days // self.season_days

    def season_start(self, d: date) -> date:
        return self.season_epoch + timedelta(days=self.season_index(d) * self.season_days)

    def season_end(self, d: date) -> date:
        """该季最后一天（含）。"""
        return self.season_start(d) + timedelta(days=self.season_days - 1)

    def season_label(self, d: date) -> str:
        start = self.season_start(d)
        end = self.season_end(d)
        return f"S{self.season_index(d) + 1}（{start.isoformat()} ~ {end.isoformat()}）"

    def repo_url(self) -> str:
        return f"https://github.com/{self.repo}"

    def is_maintainer(self, login: str) -> bool:
        return login.lower() in {m.lower() for m in self.maintainers}


def load_config(path: str | Path | None = None) -> Config:
    cfg_path = Path(path) if path else CONFIG_PATH
    raw: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
    epoch = date.fromisoformat(raw["season_epoch"])
    cfg = Config(
        daily_vouchers=int(raw["daily_vouchers"]),
        default_vote=int(raw.get("default_vote", 1)),
        vote_max_per_comment=int(raw["vote_max_per_comment"]),
        per_proposal_vote_cap=int(raw["per_proposal_vote_cap"]),
        threshold=int(raw["threshold"]),
        monthly_slots=int(raw["monthly_slots"]),
        claim_lock_days=int(raw["claim_lock_days"]),
        claim_extension_days=int(raw["claim_extension_days"]),
        season_weeks=int(raw["season_weeks"]),
        season_days=int(raw["season_days"]),
        season_epoch=epoch,
        maintainers=tuple(raw.get("maintainers", [])),
        repo=str(raw.get("repo", "AIzenHi/open-director")),
        timezone_offset_hours=int(raw.get("timezone_offset_hours", 8)),
    )
    if cfg.season_days != cfg.season_weeks * 7:
        raise ValueError("config.json: season_days 必须等于 season_weeks * 7")
    return cfg


def doc_phrases(cfg: Config) -> dict[str, str]:
    """README / GOVERNANCE / 展厅里必须一字不差出现的规则短语。

    文档和测试都引用这里的格式；数值只有一个来源：config.json。
    """
    return {
        "daily": f"每人每天 {cfg.daily_vouchers} 张",
        "default_vote": f"默认投 {cfg.default_vote} 张",
        "per_comment": f"单条评论投 1–{cfg.vote_max_per_comment} 张",
        "cap": f"每人同一提案最多 {cfg.per_proposal_vote_cap} 张",
        "threshold": f"{cfg.threshold} 券",
        "slots": f"每月 {cfg.monthly_slots} 部",
        "lock": f"{cfg.claim_lock_days} 天",
        "extension": f"顺延 {cfg.claim_extension_days} 天",
        "season": f"{cfg.season_weeks} 周（{cfg.season_days} 天）一季",
    }
