"""算力券账本：从 Issue 评论重建，重跑幂等。

设计要点
--------
- **评论是唯一原始凭证**。给定「提案 Issue 列表 + 每个 Issue 的评论（按创建时间排序）」，
  账本永远算出同一个结果——不依赖上次跑了什么，所以重放、补跑、漏跑后再跑都安全。
- **只认固定指令**：评论第一行开头的 `/vote N`、`投票 N`、`投票`、
  `/unvote`、`撤回投票`、`/claim …`、`认领导演 …`、`/unclaim`、`放弃认领`、
  主理人 `/confirm @某人`、`/extend`、`/release`。评论里的其他文字一律当普通留言，
  绝不当代码或 shell 执行。不合法的数字（0、负数、超过单条上限、小数、非数字）
  只回执、不记账。
- **算力券不是钱**：只是「喜爱程度的票数」，不能充值、购买、提现、转让，
  也不兑换真实 GPU 算力。

口径（与 GOVERNANCE.md 一字不差）
--------------------------------
- 每人每天（北京时间自然日）免费获得 3 张券（`config.json` 的 `daily_vouchers`）；
  当天没用完的留在手里。余额**跨提案共用**：当天投给 A 的券，不能再投给 B。
- 每 4 周（28 天）一季。赛季结束时，手中**未投出**的余额清零并重新按天发放。
- **已投出的券永不清零、撤回才扣减**：提案的门槛判定看「有效券数」= 全周期累计
  投出且未撤回的券（`total_all_seasons`），换季不会掉回征集中；达门槛但当月名额
  没排上的提案保留券数进入下期，不用重新拉票。
- 单条评论投 1–3 张（`vote_max_per_comment`）；不写数字时投 `default_vote` 张。每人对同一提案
  累计最多 20 张（`per_proposal_vote_cap`，跨赛季累计，防一人包场）。
- 撤回：只能撤回**本季**投出的券（上一季已结算的不退），按提案整体撤回
  「你本季在本提案投出的全部券」；撤回的券回到你本赛季余额，并从提案有效券数里扣掉。
- 认领：`/claim` 后进入 7 天锁定。锁定期内满足下面任一条件，就**不会**被自动释放：
  ① 导演本人发过「明确进度」评论（含 样片/成片/试映/首帧/交付/进度/分镜/更新 等字样，
  或贴了 http(s) 样片链接）；② 主理人已 `/confirm @导演`（进入制作期，由主理人
  `/release` 管理）。两个条件都没有、且过了截止时间，才由每日 cron 自动释放回池。
  主理人可 `/extend` 顺延一次：新截止 = max(批准时间, 原截止) + 7 天。
- 「导演认领中」标签：只在锁定期内、尚未被主理人 `/confirm` 时挂着；确认后摘掉，只留
  「状态:已认领」。`/unclaim`、`/release`、到期释放后同样摘掉。
- 状态标签：提案有效券数 ≥ 50 且仍处于「状态:征集中/状态:休眠/状态:冲刺开机」时
  自动改「状态:冲刺开机」（撤回后掉回门槛以下则退回征集中）；「状态:已认领 /
  状态:试映中 / 状态:已上映 / 状态:未过审」属人工状态，脚本**不会**自动改动。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from .config import BEIJING, Config, beijing_date, parse_dt

# ---- 状态标签 ----
STATUS_COLLECTING = "状态:征集中"
STATUS_SPRINT = "状态:冲刺开机"
STATUS_CLAIMED = "状态:已认领"
STATUS_SCREENING = "状态:试映中"
STATUS_RELEASED = "状态:已上映"
STATUS_DORMANT = "状态:休眠"
STATUS_REJECTED = "状态:未过审"
STATUS_LABELS = (
    STATUS_COLLECTING,
    STATUS_SPRINT,
    STATUS_CLAIMED,
    STATUS_SCREENING,
    STATUS_RELEASED,
    STATUS_DORMANT,
    STATUS_REJECTED,
)
# 人工状态：脚本的自动规则一律不碰（只由主理人手工流转）。
MANUAL_STATUSES = frozenset({STATUS_CLAIMED, STATUS_SCREENING, STATUS_RELEASED, STATUS_REJECTED})
# 自动状态：脚本可以在「征集中 ↔ 冲刺开机」之间按券数切换；「休眠」保持到券数重新达标。
AUTO_STATUSES = frozenset({STATUS_COLLECTING, STATUS_DORMANT, STATUS_SPRINT})

CLAIM_LABEL = "导演认领中"          # 锁定期内、尚未被主理人 /confirm 的认领才挂；确认后摘掉
LABEL_CLAIM_REQUEST = "认领招募"
LABEL_REDLINE_HOLD = "红线待改"       # 标题/摘要命中公开红线禁词 → 不进展厅，改干净后机器人自动摘掉

# 指令词全表：只认第一行开头的固定写法，后面的自然语言（制作思路等）原样保留。
# 绝不求值、不执行：只做字符串匹配和严格的十进制数字解析。
# 中文别名只保留不易误触的「动词+名词」写法：「确认」「顺延」这类日常词不算指令，
# 主理人必须写 /confirm、/extend、/release（或「确认认领」「顺延认领」「释放认领」）。
_DIGITS_RE = re.compile(r"^[0-9]+$")
_VOTE_WORDS = ("/vote", "投票")
_UNVOTE_WORDS = ("/unvote", "撤回投票")
_CLAIM_WORDS = ("/claim", "认领导演")
_UNCLAIM_WORDS = ("/unclaim", "放弃认领")
_CONFIRM_WORDS = ("/confirm", "确认认领")
_EXTEND_WORDS = ("/extend", "顺延认领")
_RELEASE_WORDS = ("/release", "释放认领")

# 指令别名全表（给文档/测试用；与 parse_command 的匹配逻辑一一对应）
COMMAND_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("vote", _VOTE_WORDS),
    ("unvote", _UNVOTE_WORDS),
    ("claim", _CLAIM_WORDS),
    ("unclaim", _UNCLAIM_WORDS),
    ("confirm", _CONFIRM_WORDS),
    ("extend", _EXTEND_WORDS),
    ("release", _RELEASE_WORDS),
)

# 「明确进度 / 交样片」评论的判定词：导演在锁定期内发含这些字样（或贴链接）的普通评论，
# 记为一次有效进度，认领不再被每日 cron 自动释放。
DELIVERY_KEYWORDS = ("样片", "成片", "试映", "首帧", "交付")
PROGRESS_KEYWORDS = DELIVERY_KEYWORDS + ("进度", "分镜", "更新")


def looks_like_delivery(body: str) -> bool:
    text = body or ""
    return any(k in text for k in DELIVERY_KEYWORDS)


def looks_like_progress(body: str) -> bool:
    text = body or ""
    return any(k in text for k in PROGRESS_KEYWORDS) or "http://" in text or "https://" in text

# 注释块（自动写回 Issue 正文的统计区）
STATS_START = "<!-- VOTE_STATS_START -->"
STATS_END = "<!-- VOTE_STATS_END -->"


def _first_line(body: str) -> str:
    for line in (body or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


@dataclass(frozen=True)
class Command:
    """一条评论解析后的指令。kind 为 None 表示不是指令（普通留言）。"""

    kind: str | None  # vote / unvote / claim / unclaim / confirm / extend / release
    amount: int = 0  # 仅 vote 用（已通过语法校验的原始数字）
    target: str = ""  # 仅 confirm 用
    text: str = ""  # 指令后的自然语言
    error: str = ""  # 语法不合法的原因（记账时跳过并回执）
    raw: str = ""


def _match_verb(head: str, words: tuple[str, ...]) -> str | None:
    low = head.lower()
    for w in words:
        if low == w.lower():
            return w
    return None


def _match_vote_verb(head: str) -> tuple[str | None, str]:
    """识别 /vote、投票、/vote2、投票2；返回 (指令词, 紧贴的数字串)。"""
    low = head.lower()
    for w in _VOTE_WORDS:
        wl = w.lower()
        if low == wl:
            return w, ""
        if low.startswith(wl) and head[len(wl):len(wl) + 1] in tuple("0123456789"):
            return w, head[len(wl):]
    return None, ""


def parse_command(body: str, default_vote: int = 1) -> Command:
    """解析一条评论第一行开头的指令。只做字符串匹配与数字范围校验，不做任何求值。

    default_vote 来自 config.json（`default_vote`），「投票」「/vote」不写数字时用它。
    """
    line = _first_line(body)
    if not line:
        return Command(kind=None)
    parts = line.split(None, 1)
    head = parts[0]
    tail = parts[1].strip() if len(parts) > 1 else ""

    # --- 投票：/vote [N] / 投票 [N] / /voteN / 投票N ---
    verb, glued = _match_vote_verb(head)
    if verb:
        if glued:
            if not _DIGITS_RE.match(glued):
                return Command(kind="vote", amount=0, text=tail, error="参数不合法（要 1–3 的整数）", raw=line)
            digits_str, rest = glued, tail
        else:
            sub = tail.split(None, 1)
            first_arg = sub[0] if sub else ""
            rest = sub[1].strip() if len(sub) > 1 else ""
            if not first_arg:
                return Command(kind="vote", amount=default_vote, text="", raw=line)
            if not _DIGITS_RE.match(first_arg):
                # /vote 2.5、/vote -1、/vote abc、/vote 2abc、/vote $(...) 一律判非法，不记账、不执行。
                return Command(kind="vote", amount=0, text=tail, error="参数不合法（要 1–3 的整数）", raw=line)
            digits_str = first_arg
        if len(digits_str) > 6:
            return Command(kind="vote", amount=0, text=rest, error="数字过大", raw=line)
        return Command(kind="vote", amount=int(digits_str), text=rest, raw=line)

    # 「认领导演：思路…」「认领导演:思路…」：冒号紧贴在指令词后面也算。
    for w in _CLAIM_WORDS:
        if head.startswith(w) and head[len(w):len(w) + 1] in ("：", ":"):
            glued_text = (head[len(w) + 1:] + " " + tail).strip()
            return Command(kind="claim", text=glued_text, raw=line)

    low = head.lower()
    if head in _UNVOTE_WORDS or low == "/unvote":
        return Command(kind="unvote", text=tail, raw=line)
    if head in _CLAIM_WORDS or low == "/claim":
        if tail[:1] in (":", "："):
            tail = tail[1:].strip()
        return Command(kind="claim", text=tail, raw=line)
    if head in _UNCLAIM_WORDS or low == "/unclaim":
        return Command(kind="unclaim", text=tail, raw=line)
    if head in _EXTEND_WORDS or low == "/extend":
        return Command(kind="extend", text=tail, raw=line)
    if head in _RELEASE_WORDS or low == "/release":
        return Command(kind="release", text=tail, raw=line)
    if head in _CONFIRM_WORDS or low == "/confirm":
        sub = tail.split(None, 1)
        if not sub or not sub[0].lstrip("@"):
            return Command(kind="confirm", target="", error="缺少要确认的用户名", raw=line)
        return Command(kind="confirm", target=sub[0].lstrip("@"), text=(sub[1].strip() if len(sub) > 1 else ""), raw=line)

    return Command(kind=None, raw=line)


@dataclass
class Comment:
    id: int
    author: str
    body: str
    created_at: str
    url: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Comment":
        return cls(
            id=int(d["id"]),
            author=str(d["author"]),
            body=str(d.get("body", "")),
            created_at=str(d["created_at"]),
            url=str(d.get("url", "")),
        )


@dataclass
class Claim:
    director: str
    opened_at: str  # 认领（或顺延后重新计时）的起点
    deadline: str
    confirmed: bool = False
    extended: bool = False
    status: str = "active"  # active / expired / released
    last_progress_at: str = ""  # 锁定期内导演本人最近一次「明确进度」评论时间
    last_delivery_at: str = ""  # 其中含 样片/成片/试映/首帧/交付 字样的最近一次
    confirmed_at: str = ""


@dataclass
class Receipt:
    """对一条评论的处理结果，用来写回执评论/状态。"""

    proposal: int
    comment_id: int
    author: str
    kind: str
    status: str  # ok / rejected / info / noop / expired / none
    message: str
    counted: int = 0  # 实际入账的券数


@dataclass
class ProposalState:
    number: int
    title: str = ""
    url: str = ""
    labels: list[str] = field(default_factory=list)
    voters: dict[str, dict[str, int]] = field(default_factory=dict)  # login -> {赛季: 券数}
    claim: Claim | None = None
    claim_history: list[dict[str, Any]] = field(default_factory=list)
    receipts: list[Receipt] = field(default_factory=list)
    progress_notes: list[dict[str, Any]] = field(default_factory=list)
    _seen: set[int] = field(default_factory=set)

    def votes_in_season(self, login: str, season: int) -> int:
        return self.voters.get(login, {}).get(str(season), 0)

    def user_total(self, login: str) -> int:
        """某用户对本提案的累计券数（跨赛季，用于每人上限）。"""
        return sum(self.voters.get(login, {}).values())

    def total_in_season(self, season: int) -> int:
        return sum(v.get(str(season), 0) for v in self.voters.values())

    def total_all_seasons(self) -> int:
        return sum(sum(v.values()) for v in self.voters.values())

    def distinct_voters(self) -> int:
        return sum(1 for v in self.voters.values() if any(n > 0 for n in v.values()))

    def claim_status(self, now: str | datetime) -> str | None:
        """按 now 判定认领状态：None（无认领）/ active / expired / released。纯判定，不写回。

        已 `/confirm` 或锁定期内有过「明确进度/交付」评论的认领不会被判过期（由主理人 `/release` 管理）；
        没有进度、也没确认的认领，过了截止时间才算 expired。
        """
        if not self.claim:
            return None
        if self.claim.status != "active":
            return self.claim.status
        if self.claim.confirmed or self.claim.last_progress_at:
            return "active"
        if parse_dt(now) > parse_dt(self.claim.deadline):
            return "expired"
        return "active"


class Ledger:
    """全部提案的账本。输入事件 → 输出状态；状态可序列化成 data/ledger.json。"""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.proposals: dict[int, ProposalState] = {}
        # 用户在某季第一次出现（评论）的北京时间日期；券从这个「入局日」开始按每天发放，
        # 防止赛季中途冒出来的新号一次性领到整季的券。
        self._first_seen: dict[str, dict[int, date]] = {}

    # ---------- 构建输入 ----------
    def ensure_proposal(self, number: int, title: str = "", url: str = "", labels: Iterable[str] | None = None) -> ProposalState:
        state = self.proposals.get(number)
        if state is None:
            state = ProposalState(number=number, title=title, url=url, labels=list(labels or []))
            self.proposals[number] = state
        else:
            if title:
                state.title = title
            if url:
                state.url = url
            if labels is not None:
                state.labels = list(labels)
        return state

    # ---------- 券的发放与余额 ----------
    def season_issued(self, season: int, upto_day: date) -> int:
        """赛季 season 到 upto_day（含）为止已经发放的券数。"""
        start = self.cfg.season_epoch + timedelta(days=season * self.cfg.season_days)
        last = start + timedelta(days=self.cfg.season_days - 1)
        effective_end = min(upto_day, last)
        if effective_end < start:
            return 0
        return ((effective_end - start).days + 1) * self.cfg.daily_vouchers

    def spent_in_season(self, login: str, season: int) -> int:
        """该用户在某季各提案上投出的券总数（跨提案共用一份余额）。"""
        total = 0
        for state in self.proposals.values():
            total += state.voters.get(login, {}).get(str(season), 0)
        return total

    def _mark_seen(self, login: str, created: datetime) -> None:
        day = beijing_date(created)
        season = self.cfg.season_index(day)
        if season < 0:
            return
        seen = self._first_seen.setdefault(login, {})
        if season not in seen or day < seen[season]:
            seen[season] = day

    def first_seen(self, login: str, season: int) -> date | None:
        return self._first_seen.get(login, {}).get(season)

    def balance(self, login: str, now: str | datetime, season: int | None = None) -> int:
        """手里还能投的券：从该用户本季「入局日」到 now 每天发 daily_vouchers 张，减去本季已投出。
        上下季之间不累计（上一季没投完的余额在换季时清零）。"""
        day = beijing_date(now)
        s = self.cfg.season_index(day) if season is None else season
        first = self.first_seen(login, s)
        if first is None:
            return 0
        issued = self.season_issued(s, day) - self.season_issued(s, first - timedelta(days=1))
        return max(issued - self.spent_in_season(login, s), 0)

    def days_until_season_end(self, now: str | datetime) -> int:
        day = beijing_date(now)
        return (self.cfg.season_end(day) - day).days + 1

    # ---------- 事件处理 ----------
    def process_comment(
        self,
        proposal: int,
        comment: Comment,
        now: str | datetime,
        issue_author: str = "",
        labels: Iterable[str] | None = None,
    ) -> Receipt:
        """处理一条评论。同一条评论（按 id）重复处理不会重复记账。"""
        now_dt = parse_dt(now)
        state = self.ensure_proposal(proposal, labels=labels)
        if comment.id in state._seen:
            return Receipt(proposal, comment.id, comment.author, "noop", "noop", "这条评论已经处理过，不重复记账")
        state._seen.add(comment.id)
        created = parse_dt(comment.created_at)
        self._mark_seen(comment.author, created)

        cmd = parse_command(comment.body, self.cfg.default_vote)
        if cmd.kind is None:
            self._note_progress(state, comment)
            return Receipt(proposal, comment.id, comment.author, "none", "info", "")

        if cmd.kind == "vote":
            return self._handle_vote(state, comment, cmd, created, now_dt)
        if cmd.kind == "unvote":
            return self._handle_unvote(state, comment, created, now_dt)
        if cmd.kind == "claim":
            return self._handle_claim(state, comment, cmd, created)
        if cmd.kind == "unclaim":
            return self._handle_unclaim(state, comment, created)
        if cmd.kind == "confirm":
            return self._handle_confirm(state, comment, cmd, created)
        if cmd.kind == "extend":
            return self._handle_extend(state, comment, created)
        if cmd.kind == "release":
            return self._handle_release(state, comment, created)
        return Receipt(proposal, comment.id, comment.author, cmd.kind, "info", "")

    def _record(self, state: ProposalState, receipt: Receipt) -> Receipt:
        state.receipts.append(receipt)
        return receipt

    def _handle_vote(self, state: ProposalState, comment: Comment, cmd: Command, created: datetime, now: datetime) -> Receipt:
        cfg = self.cfg
        login = comment.author
        if cmd.error:
            return self._record(state, Receipt(state.number, comment.id, login, "vote", "rejected",
                               f"没记上：{cmd.error}，单条评论投 1–{cfg.vote_max_per_comment} 张。"))
        if cmd.amount < 1 or cmd.amount > cfg.vote_max_per_comment:
            return self._record(state, Receipt(state.number, comment.id, login, "vote", "rejected",
                               f"没记上：单条评论投 1–{cfg.vote_max_per_comment} 张，你写的是 {cmd.amount}。"))

        day = beijing_date(created)
        season = cfg.season_index(day)
        if season < 0:
            return self._record(state, Receipt(state.number, comment.id, login, "vote", "rejected",
                               "没记上：评论时间早于赛季起点。"))

        # 每人每提案累计上限（跨赛季累计）。
        already_total = state.user_total(login)
        room = cfg.per_proposal_vote_cap - already_total
        if room <= 0:
            return self._record(state, Receipt(state.number, comment.id, login, "vote", "rejected",
                               f"没记上：你在本提案已累计投满 {cfg.per_proposal_vote_cap} 张（每人同一提案上限 {cfg.per_proposal_vote_cap} 张）。"))

        # 余额按评论发生当天结算（回放旧评论时不会因为今天余额多而多记）。
        bal = self.balance(login, created, season)
        if bal <= 0:
            return self._record(state, Receipt(state.number, comment.id, login, "vote", "rejected",
                               f"没记上：本赛季（{cfg.season_label(day)}）的券已经投完（每人每天 {cfg.daily_vouchers} 张，{cfg.season_weeks} 周一季清零未投余额）。"))

        counted = min(cmd.amount, room, bal)
        bucket = state.voters.setdefault(login, {})
        bucket[str(season)] = bucket.get(str(season), 0) + counted
        now_bal = self.balance(login, created)
        if counted == cmd.amount:
            msg = f"已记 {counted} 张算力券（你在本提案累计 {already_total + counted} 张；本赛季余额 {now_bal} 张）。"
        else:
            msg = f"只记了 {counted} 张（你要投 {cmd.amount} 张，受单提案上限/本赛季余额约束；你在本提案累计 {already_total + counted} 张）。"
        msg += "算力券只是喜爱程度的票数，不是钱。"
        return self._record(state, Receipt(state.number, comment.id, login, "vote", "ok", msg, counted=counted))

    def _handle_unvote(self, state: ProposalState, comment: Comment, created: datetime, now: datetime) -> Receipt:
        login = comment.author
        day = beijing_date(created)
        season = self.cfg.season_index(day)
        have = state.votes_in_season(login, season)
        if have <= 0:
            return self._record(state, Receipt(state.number, comment.id, login, "unvote", "rejected",
                               f"没记上：你在本提案本季（{self.cfg.season_label(day)}）没有可撤回的券（只支持撤回本季投出的券，上一季已结算的不退）。"))
        bucket = state.voters[login]
        bucket.pop(str(season), None)
        if not bucket:
            del state.voters[login]
        remaining = self.balance(login, created, season)
        return self._record(state, Receipt(state.number, comment.id, login, "unvote", "ok",
                           f"已撤回你在本提案本季投出的 {have} 张券，券回到你本赛季余额（本赛季余额 {remaining} 张）。"))

    def _handle_claim(self, state: ProposalState, comment: Comment, cmd: Command, created: datetime) -> Receipt:
        cfg = self.cfg
        login = comment.author
        labels = set(state.labels)
        blocked = labels & {STATUS_RELEASED, STATUS_REJECTED, STATUS_SCREENING, STATUS_CLAIMED}
        if blocked:
            pretty = "、".join(sorted(blocked))
            return self._record(state, Receipt(state.number, comment.id, login, "claim", "rejected",
                               f"没记上：本提案已经是「{pretty}」，不再接受新的认领。"))
        # 先把到期的旧认领释放，再看是否有人占着。
        self.apply_expiry(created, only=state.number)
        cur = state.claim
        if cur and cur.status == "active" and cur.director != login:
            return self._record(state, Receipt(state.number, comment.id, login, "claim", "rejected",
                               f"没记上：@{cur.director} 正在认领中（锁定到 {parse_dt(cur.deadline).strftime('%Y-%m-%d %H:%M')} 北京时间，到期未交样片会自动释放回池）。你可以先评论你的制作想法，到期后也可以竞争认领。"))
        if cur and cur.status == "active" and cur.director == login:
            return self._record(state, Receipt(state.number, comment.id, login, "claim", "info",
                               f"你已经在认领本提案（锁定到 {parse_dt(cur.deadline).strftime('%Y-%m-%d %H:%M')} 北京时间）。到期前交样片或写进度；需要顺延请让主理人评论 /extend。"))

        deadline = created + timedelta(days=cfg.claim_lock_days)
        state.claim = Claim(director=login, opened_at=created.isoformat(), deadline=deadline.isoformat())
        state.claim_history.append({"director": login, "action": "claim", "at": created.isoformat(), "comment_id": comment.id})
        has_plan = bool(re.search(r"\d+\s*(天|日|周|星期|个?月|号|前|内)", cmd.text))
        msg = (f"@{login} 认领导演登记成功，锁定期 {cfg.claim_lock_days} 天，截止 {deadline.strftime('%Y-%m-%d %H:%M')}（北京时间）。"
               + ("" if has_plan else "提醒：认领时最好写一句制作思路和预计交付日期，主理人会和竞选者的方案一起看。")
               + " 到期没有进度或样片会自动释放回池；锁定期内主理人确认后进入「状态:已认领」。")
        return self._record(state, Receipt(state.number, comment.id, login, "claim", "ok", msg))

    def _handle_unclaim(self, state: ProposalState, comment: Comment, created: datetime) -> Receipt:
        login = comment.author
        cur = state.claim
        if not cur or cur.status != "active" or cur.director != login:
            return self._record(state, Receipt(state.number, comment.id, login, "unclaim", "rejected",
                               "没记上：你当前不是本提案的认领导演。"))
        cur.status = "released"
        state.claim_history.append({"director": login, "action": "unclaim", "at": created.isoformat(), "comment_id": comment.id})
        return self._record(state, Receipt(state.number, comment.id, login, "unclaim", "ok",
                           f"@{login} 已放弃认领，提案释放回池，欢迎其他人认领导演。"))

    def _handle_confirm(self, state: ProposalState, comment: Comment, cmd: Command, created: datetime) -> Receipt:
        if not self.cfg.is_maintainer(comment.author):
            return self._record(state, Receipt(state.number, comment.id, comment.author, "confirm", "rejected",
                               "没记上：只有主理人可以确认认领。"))
        # 先按确认时间清一次到期：已过期又没进度的认领不能再确认。
        self.apply_expiry(created, only=state.number)
        cur = state.claim
        if not cur or cur.status != "active":
            return self._record(state, Receipt(state.number, comment.id, comment.author, "confirm", "rejected",
                               "没记上：目前没有进行中的认领（已到期释放的认领不能补确认）。"))
        if cur.director.lower() != cmd.target.lower():
            return self._record(state, Receipt(state.number, comment.id, comment.author, "confirm", "rejected",
                               f"没记上：当前认领人是 @{cur.director}，不是 @{cmd.target}。"))
        cur.confirmed = True
        cur.confirmed_at = created.isoformat()
        state.claim_history.append({"director": cur.director, "action": "confirm", "at": created.isoformat(), "comment_id": comment.id})
        return self._record(state, Receipt(state.number, comment.id, comment.author, "confirm", "ok",
                           f"主理人已确认 @{cur.director} 为导演，提案进入「{STATUS_CLAIMED}」。确认后不再受 {self.cfg.claim_lock_days} 天锁定期自动释放约束，改由主理人 /release 管理。"))

    def _handle_extend(self, state: ProposalState, comment: Comment, created: datetime) -> Receipt:
        if not self.cfg.is_maintainer(comment.author):
            return self._record(state, Receipt(state.number, comment.id, comment.author, "extend", "rejected",
                               "没记上：只有主理人可以批准顺延。"))
        # 先按批准时间清一次到期：已过期释放的认领不能再顺延。
        self.apply_expiry(created, only=state.number)
        cur = state.claim
        if not cur or cur.status != "active":
            return self._record(state, Receipt(state.number, comment.id, comment.author, "extend", "rejected",
                               "没记上：目前没有进行中的认领（已到期释放的认领不能再顺延）。"))
        if cur.extended:
            return self._record(state, Receipt(state.number, comment.id, comment.author, "extend", "rejected",
                               f"没记上：@{cur.director} 这次认领已经顺延过一次，不能再顺延。"))
        cur.extended = True
        # 顺延基准：从「原截止时间」与「批准时间」中较晚的那个往后加顺延天数，
        # 提前批准不会反而缩短截止（例如第 2 天批准：原截止第 7 天 → 第 14 天）。
        base = max(created, parse_dt(cur.deadline))
        cur.deadline = (base + timedelta(days=self.cfg.claim_extension_days)).isoformat()
        state.claim_history.append({"director": cur.director, "action": "extend", "at": created.isoformat(), "comment_id": comment.id})
        return self._record(state, Receipt(state.number, comment.id, comment.author, "extend", "ok",
                           f"已批准 @{cur.director} 顺延 {self.cfg.claim_extension_days} 天，新截止 {parse_dt(cur.deadline).strftime('%Y-%m-%d %H:%M')}（北京时间，从原截止时间起算）。"))

    def _handle_release(self, state: ProposalState, comment: Comment, created: datetime) -> Receipt:
        if not self.cfg.is_maintainer(comment.author):
            return self._record(state, Receipt(state.number, comment.id, comment.author, "release", "rejected",
                               "没记上：只有主理人可以释放认领。"))
        cur = state.claim
        if not cur or cur.status != "active":
            return self._record(state, Receipt(state.number, comment.id, comment.author, "release", "rejected",
                               "没记上：目前没有进行中的认领。"))
        cur.status = "released"
        state.claim_history.append({"director": cur.director, "action": "release", "at": created.isoformat(), "comment_id": comment.id})
        return self._record(state, Receipt(state.number, comment.id, comment.author, "release", "ok",
                           f"主理人已释放 @{cur.director} 的认领，提案释放回池。"))

    def _note_progress(self, state: ProposalState, comment: Comment) -> None:
        """锁定期内导演自己的普通评论：如果含「明确进度/交样片」字样（或贴了链接），
        记为一次有效进度。有了有效进度的认领不再被每日 cron 自动释放（由主理人 /release 管理）。"""
        cur = state.claim
        if not cur or cur.status != "active" or cur.director != comment.author:
            return
        at = parse_dt(comment.created_at)
        if at < parse_dt(cur.opened_at) or at > parse_dt(cur.deadline):
            return  # 只认锁定期内的评论
        if not looks_like_progress(comment.body):
            return
        cur.last_progress_at = at.isoformat()
        if looks_like_delivery(comment.body):
            cur.last_delivery_at = cur.last_progress_at
        state.progress_notes.append({"at": cur.last_progress_at, "comment_id": comment.id})

    # ---------- 到期清理（每日 cron / workflow_dispatch） ----------
    @staticmethod
    def claim_past_due(cur: Claim, now: datetime) -> bool:
        """认领是否属于「到期未交样片或明确进度」：过了截止时间，且既没确认、也没有效进度。"""
        return (
            cur.status == "active"
            and not cur.confirmed
            and not cur.last_progress_at
            and now > parse_dt(cur.deadline)
        )

    def apply_expiry(self, now: str | datetime, only: int | None = None) -> list[dict[str, Any]]:
        """只释放「到期未交样片或明确进度」的认领。返回本次释放的记录。

        已 `/confirm` 的（制作期）与锁定期内发过有效进度评论的认领不会被自动释放。
        """
        now_dt = parse_dt(now)
        released: list[dict[str, Any]] = []
        for state in self.proposals.values():
            if only is not None and state.number != only:
                continue
            cur = state.claim
            if cur and self.claim_past_due(cur, now_dt):
                cur.status = "expired"
                entry = {"proposal": state.number, "director": cur.director, "at": now_dt.isoformat()}
                state.claim_history.append({"director": cur.director, "action": "expired", "at": now_dt.isoformat()})
                released.append(entry)
        return released

    # ---------- 输入：GitHub Issue / 评论 ----------
    def ingest_issue(self, issue: dict[str, Any], now: str | datetime) -> ProposalState:
        labels = [l["name"] if isinstance(l, dict) else str(l) for l in issue.get("labels", [])]
        state = self.ensure_proposal(
            int(issue["number"]),
            title=str(issue.get("title", "")),
            url=str(issue.get("html_url", "") or issue.get("url", "")),
            labels=labels,
        )
        comments = [Comment.from_dict(c) for c in issue.get("comments", [])]
        comments.sort(key=lambda c: (parse_dt(c.created_at), c.id))
        for c in comments:
            self.process_comment(state.number, c, now, issue_author=str(issue.get("user", "")), labels=labels)
        return state

    @classmethod
    def from_issues(cls, cfg: Config, issues: Iterable[dict[str, Any]], now: str | datetime) -> "Ledger":
        """从 Issue 列表重建账本。所有评论按时间全局排序后回放，保证交叉评论下结果稳定。"""
        ledger = cls(cfg)
        events: list[tuple[datetime, int, int, Comment]] = []
        for issue in issues:
            labels = [l["name"] if isinstance(l, dict) else str(l) for l in issue.get("labels", [])]
            number = int(issue["number"])
            ledger.ensure_proposal(
                number,
                title=str(issue.get("title", "")),
                url=str(issue.get("html_url", "") or issue.get("url", "")),
                labels=labels,
            )
            for raw in issue.get("comments", []):
                c = Comment.from_dict(raw)
                events.append((parse_dt(c.created_at), number, c.id, c))
        events.sort(key=lambda e: (e[0], e[2]))
        for _, number, _, c in events:
            ledger.process_comment(number, c, now)
        return ledger

    # ---------- 输出 ----------
    def desired_labels(self, state: ProposalState, now: str | datetime) -> list[str]:
        """按当前账本，这个提案应有的「状态类 + 认领类」标签。

        门槛看「有效券数」= 全周期累计投出且未撤回的券（total_all_seasons）：
        已投出的券跨季不清零，换季不掉回征集中；只有撤回会让券数下降。
        """
        now_dt = parse_dt(now)
        total = state.total_all_seasons()
        status = next((l for l in state.labels if l in STATUS_LABELS), STATUS_COLLECTING)
        claim_state = state.claim_status(now_dt)
        confirmed_active = claim_state == "active" and state.claim is not None and state.claim.confirmed
        out: list[str] = []
        if status in MANUAL_STATUSES:
            out.append(status)  # 已认领/试映中/已上映/未过审：不自动改
        elif status in AUTO_STATUSES:
            if confirmed_active:
                out.append(STATUS_CLAIMED)
            elif total >= self.cfg.threshold:
                out.append(STATUS_SPRINT)  # 征集中/休眠 只要券够门槛 → 冲刺开机
            elif status == STATUS_SPRINT:
                out.append(STATUS_COLLECTING)  # 券被撤回、掉回门槛以下 → 退回征集中
            else:
                out.append(status)  # 征集中保持征集中；休眠保持休眠（等主理人或新券再唤醒）
        # 「导演认领中」只表示「锁定期内、还等主理人确认」：/confirm 确认后摘掉，只留「状态:已认领」。
        if claim_state == "active" and not (state.claim is not None and state.claim.confirmed):
            out.append(CLAIM_LABEL)
        return out

    def label_changes(self, state: ProposalState, now: str | datetime) -> dict[str, list[str]]:
        """要加的标签、要删的标签（不碰与状态无关的标签，如「提案」「难度:高」）。"""
        want = self.desired_labels(state, now)
        managed = set(STATUS_LABELS) | {CLAIM_LABEL}
        have = set(state.labels)
        add = [l for l in want if l not in have]
        remove = [l for l in have if l in managed and l not in want]
        return {"add": add, "remove": remove}

    def to_dict(self, now: str | datetime | None = None) -> dict[str, Any]:
        now_dt = parse_dt(now) if now else datetime.now(BEIJING)
        day = beijing_date(now_dt)
        season = self.cfg.season_index(day)
        props = []
        for number in sorted(self.proposals):
            s = self.proposals[number]
            claim_state = s.claim_status(now_dt)
            props.append({
                "number": s.number,
                "title": s.title,
                "url": s.url,
                "labels": list(s.labels),
                "votes_season": s.total_in_season(season),
                "votes_all_time": s.total_all_seasons(),
                "votes_effective": s.total_all_seasons(),  # 门槛判定用的有效券数（全周期累计、撤回扣减）
                "distinct_voters": s.distinct_voters(),
                "voters": {k: dict(v) for k, v in s.voters.items()},
                "claim_status": claim_state,
                "claim": None if not s.claim else {
                    "director": s.claim.director,
                    "opened_at": s.claim.opened_at,
                    "deadline": s.claim.deadline,
                    "confirmed": s.claim.confirmed,
                    "extended": s.claim.extended,
                    "status": s.claim.status,
                    "last_progress_at": s.claim.last_progress_at,
                    "last_delivery_at": s.claim.last_delivery_at,
                    "confirmed_at": s.claim.confirmed_at,
                },
                "claim_history": s.claim_history,
            })
        return {
            "schema": 1,
            "generated_at": now_dt.isoformat(),
            "season": {
                "index": season,
                "label": self.cfg.season_label(day),
                "start": self.cfg.season_start(day).isoformat(),
                "end": self.cfg.season_end(day).isoformat(),
                "days_until_end": self.days_until_season_end(day),
            },
            "config": {
                "daily_vouchers": self.cfg.daily_vouchers,
                "default_vote": self.cfg.default_vote,
                "vote_max_per_comment": self.cfg.vote_max_per_comment,
                "per_proposal_vote_cap": self.cfg.per_proposal_vote_cap,
                "threshold": self.cfg.threshold,
                "monthly_slots": self.cfg.monthly_slots,
                "claim_lock_days": self.cfg.claim_lock_days,
                "claim_extension_days": self.cfg.claim_extension_days,
                "season_weeks": self.cfg.season_weeks,
                "season_days": self.cfg.season_days,
            },
            "proposals": props,
        }

    def render_stats_block(self, state: ProposalState, now: str | datetime) -> str:
        """写回 Issue 正文的统计区内容（夹在 VOTE_STATS_START / END 之间）。"""
        now_dt = parse_dt(now)
        day = beijing_date(now_dt)
        season = self.cfg.season_index(day)
        total = state.total_all_seasons()  # 有效券数：跨季保留、撤回才扣减
        this_season = state.total_in_season(season)
        cfg = self.cfg
        pct = min(100, round(total * 100 / cfg.threshold)) if cfg.threshold else 0
        bar_len = 20
        filled = round(pct / 100 * bar_len)
        bar = "█" * filled + "░" * (bar_len - filled)
        claim = state.claim
        claim_state = state.claim_status(now_dt)
        if claim and claim_state == "active":
            if claim.confirmed:
                status_txt = f"，主理人已于 {parse_dt(claim.confirmed_at).strftime('%Y-%m-%d %H:%M') if claim.confirmed_at else '—'} 确认，制作中"
                claim_line = f"导演：@{claim.director}（{status_txt[1:]}" + ("，已顺延一次" if claim.extended else "") + "）"
            else:
                if claim.last_progress_at:
                    status_txt = f"，已有明确进度（{parse_dt(claim.last_progress_at).strftime('%Y-%m-%d %H:%M')}），不再自动释放"
                else:
                    status_txt = f"，锁定到 {parse_dt(claim.deadline).strftime('%Y-%m-%d %H:%M')} 北京时间，待主理人确认"
                claim_line = (f"导演认领中：@{claim.director}（{status_txt}"
                              + ("，已顺延一次" if claim.extended else "") + "）")
        elif claim and claim_state == "expired":
            claim_line = f"上一任认领（@{claim.director}）到期未交样片或明确进度，已释放回池，欢迎重新认领导演。"
        else:
            claim_line = "暂无人认领。想当导演？评论 `/claim 制作思路 + 预计交付日期`。"
        status = next((l for l in state.labels if l in STATUS_LABELS), STATUS_COLLECTING)
        lines = [
            STATS_START,
            "### 📊 算力券实时统计（机器人自动维护，不要手改这段）",
            "",
            f"- 当前赛季：{cfg.season_label(day)}（还剩 {self.days_until_season_end(day)} 天；换季只清未投出的余额，已投出的券不清零）",
            f"- 有效券数：**{total} / {cfg.threshold}**　`{bar}` {pct}%（本季新投 {this_season} 张）",
            f"- 门槛：{cfg.threshold} 券（达到后进入「冲刺开机」候选；还要有人认领 + 主理人审核 + 当月名额）",
            f"- 投票人数：{state.distinct_voters()} 人",
            f"- 认领：{claim_line}",
            f"- 状态：{status}",
            "",
            f"指令：`/vote 2`（投 1–{cfg.vote_max_per_comment} 张）/ `投票`（默认投 {cfg.default_vote} 张）/ `/unvote`（撤回本季在本提案的券）/ `/claim`（认领导演）/ `/unclaim`（放弃认领）。",
            "算力券只是喜爱程度的票数，不是钱，不能充值、提现或转让。",
            STATS_END,
        ]
        return "\n".join(lines)


def upsert_stats_block(body: str, block: str) -> str:
    """把统计区替换进正文；保留用户原文，只动两个注释标记之间的部分。"""
    if STATS_START in body and STATS_END in body:
        before = body.split(STATS_START, 1)[0]
        after = body.split(STATS_END, 1)[1]
        return f"{before}{block}{after}"
    sep = "\n\n---\n\n" if body.strip() else ""
    return f"{body.rstrip()}{sep}{block}\n"
