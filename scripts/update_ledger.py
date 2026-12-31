#!/usr/bin/env python3
"""update_ledger.py — 算力券与认领记账的运行入口（GitHub Actions 与本地 dry-run 共用）。

用法：
  # 本地模拟：读 fixture，不联网、不写仓库
  python scripts/update_ledger.py --dry-run --fixture tests/fixtures/comments.json

  # GitHub Actions（由 .github/workflows/vote-ledger.yml 调用）
  GITHUB_TOKEN=... GITHUB_REPOSITORY=AIzenHi/open-director GITHUB_EVENT_NAME=issue_comment \
  GITHUB_EVENT_PATH=/path/to/event.json python scripts/update_ledger.py

做的事
------
1. 拉取带 `提案` 标签的全部 Issue 及其全部评论（忽略机器人自己的评论）。
2. 用 scripts/votes.py 对**全局**评论做回放重建账本（评论是唯一原始凭证，重跑幂等）。
   issue_comment 事件与每日 cron / workflow_dispatch 走的是同一条全量回放路径——
   同一个人同一天在不同提案下的投票共用一份每日余额，不会因为事件只看到单条 Issue 而多记。
3. 按需更新：Issue 正文的统计区（只动 VOTE_STATS 标记之间）、状态/认领标签、
   回执评论（带隐藏标记，同一评论只回一次）、触发评论的 👍 reaction。
4. 写出 data/ledger.json 与 data/snapshot.json（内容没变就不提交，提交信息带 [skip ci]）。
5. 数据有变化时，用 workflow_dispatch 显式触发 Pages 重建（机器人用 GITHUB_TOKEN 的提交
   不会再触发 push 类工作流，所以必须显式 dispatch）。

公开红线隔离（UGC 防线）
-----------------------
- 社区提案的标题/摘要是用户可控文本。写进 data/、进展厅之前，先用
  scripts.check_public_redlines.scan_text 扫描 title 与摘要：
  命中身份标签禁词/隐私串的提案**整条隔离**——不写进 data/snapshot.json，data/ledger.json
  里的标题换成占位，不进展厅卡片/冲刺区；Issue 上挂 `红线待改` 标签并发一条去重提醒
  （提醒里不回显命中词）。改干净后（Issue edited 事件 / 评论 / 每日 cron 任一触发）
  自动摘掉标签并恢复进展厅。
- build_site.py 渲染社区条目前会再扫一遍（纵深兜底，防有人手工往 snapshot 塞脏数据）。

reaction 只发当次触发的评论
--------------------------
- 👍 reaction 只发给「本次触发事件的那条新评论」（`trigger_comment_id`），不会给全部历史
  投票重发；每日 cron / workflow_dispatch 不发任何 reaction。避免历史票越多、每条请求
  越打爆 GITHUB_TOKEN 每小时限额。

事件
----
- `issue_comment`：created（记账 + 对触发评论点 👍）/ edited / deleted（重放重算）。
- `issues`：edited / labeled / unlabeled（主理人改标题/正文/标签后即时重算；机器人自己
  改正文、加标签产生的事件按 sender 是 bot 直接跳过，不会自循环）。
- `schedule` / `workflow_dispatch`：全量重建。
- 所有事件都走同一条 collect_state → sync_all 路径，数据没变就不提交、不 dispatch。

边界
----
- 只用标准库（urllib）；只认固定指令，绝不执行评论里的任何代码或 shell。
- 403 限流 / 429 / 5xx 做指数退避重试；写文件遇到 409/422（sha 冲突）重新读取后再试。
- 写操作前先读现状，尽量幂等。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import votes as V  # noqa: E402
from scripts.check_public_redlines import scan_text as redline_scan  # noqa: E402
from scripts.config import BEIJING, Config, beijing_date, load_config, parse_dt  # noqa: E402

API_DEFAULT = "https://api.github.com"
PROPOSAL_LABEL = "提案"
RECEIPT_MARK = "<!-- receipt:{} -->"
EXPIRED_MARK = "<!-- claim-expired:{}:{} -->"
REDLINE_HOLD_MARK = "<!-- redline-hold:{} -->"
SLUG_RE = re.compile(r"<!--\s*slug:\s*([\w\-.\u4e00-\u9fff]+)\s*-->")
RETRY_STATUS = (403, 429, 500, 502, 503, 504)


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str, url: str = ""):
        super().__init__(f"GitHub API {status} {message} ({url})")
        self.status = status
        self.message = message


class GitHub:
    """极简 GitHub REST 客户端：标准库 urllib + 退避重试。"""

    def __init__(self, token: str, repo: str, base: str = API_DEFAULT, sleep=time.sleep, max_attempts: int = 5):
        self.token = token
        self.repo = repo
        self.base = base.rstrip("/")
        self.sleep = sleep
        self.max_attempts = max_attempts

    def _request(self, method: str, url: str, body: Any = None, accept: str = "application/vnd.github+json") -> tuple[Any, Any]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "open-director-ledger",
        }
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        last_err: Exception | None = None
        for attempt in range(self.max_attempts):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                    return (json.loads(raw) if raw.strip() else None), resp.headers
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "replace") if e.fp else ""
                try:
                    detail = json.loads(raw).get("message", raw) if raw.strip() else ""
                except ValueError:
                    detail = raw
                last_err = ApiError(e.code, (detail or raw)[:300], url)
                retry_after = e.headers.get("Retry-After") if e.headers else None
                # 403 是「限流」还是「没权限」：看响应头/正文决定是否重试（rate limit / secondary rate limit / Retry-After）。
                is_rate_limit = (
                    e.code == 429
                    or (e.code == 403 and (retry_after is not None or "rate limit" in raw.lower() or "secondary" in raw.lower()))
                )
                retryable = e.code in RETRY_STATUS and (e.code != 403 or is_rate_limit)
                if retryable and attempt < self.max_attempts - 1:
                    wait = float(retry_after) if retry_after and retry_after.replace(".", "", 1).isdigit() else min(2 ** attempt + 1, 30)
                    self.sleep(wait)
                    continue
                raise last_err
            except urllib.error.URLError as e:
                last_err = e
                if attempt < self.max_attempts - 1:
                    self.sleep(min(2 ** attempt + 1, 30))
                    continue
                raise
        raise last_err if last_err else RuntimeError("request failed")

    def request(self, method: str, path: str, body: Any = None) -> Any:
        url = path if path.startswith("http") else self.base + path
        result, _ = self._request(method, url, body)
        return result

    def get_paginated(self, path: str, per_page: int = 100) -> list[Any]:
        items: list[Any] = []
        sep = "&" if "?" in path else "?"
        page = 1
        while True:
            url = f"{self.base}{path}{sep}per_page={per_page}&page={page}"
            batch, headers = self._request("GET", url)
            if not isinstance(batch, list):
                break
            items.extend(batch)
            nxt = headers.get("Link", "") if headers else ""
            if f'rel="next"' not in nxt or len(batch) < per_page:
                break
            page += 1
            if page > 50:  # 安全阀
                break
        return items


# ---------------------------------------------------------------------------
# GitHub 对象 → 账本输入
# ---------------------------------------------------------------------------
def normalize_issue(issue: dict[str, Any], comments: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "number": int(issue["number"]),
        "title": str(issue.get("title", "")),
        "html_url": str(issue.get("html_url", "")),
        "user": (issue.get("user") or {}).get("login", ""),
        "body": str(issue.get("body") or ""),
        "labels": [l["name"] if isinstance(l, dict) else str(l) for l in issue.get("labels", [])],
        "comments": [normalize_comment(c) for c in comments if not is_bot_comment(c)],
    }


def is_bot_comment(c: dict[str, Any]) -> bool:
    if "author" in c and "user" not in c:  # 已是规范格式（fixture）
        return str(c.get("author", "")).lower().endswith("[bot]")
    user = c.get("user") or {}
    if user.get("type") == "Bot":
        return True
    return str(user.get("login", "")).lower().endswith("[bot]")


def is_bot_user(user: dict[str, Any] | None) -> bool:
    """GitHub 事件里的 user/sender 对象是不是机器人（github-actions[bot] 等）。"""
    user = user or {}
    if user.get("type") == "Bot":
        return True
    return str(user.get("login", "")).lower().endswith("[bot]")


def redline_hit(*texts: str) -> list[dict[str, Any]]:
    """对候选公开文本做红线扫描（身份标签禁词 + 隐私串）；返回命中列表，空表示干净。"""
    joined = "\n".join(str(t) for t in texts if t)
    if not joined.strip():
        return []
    return redline_scan(joined, "proposal", allow_blocks=False)


def normalize_comment(c: dict[str, Any]) -> dict[str, Any]:
    if "author" in c and "created_at" in c and "id" in c:
        return {"id": int(c["id"]), "author": str(c["author"]), "body": str(c.get("body", "")),
                "created_at": str(c["created_at"]), "url": str(c.get("url", ""))}
    return {
        "id": int(c["id"]),
        "author": (c.get("user") or {}).get("login", "ghost"),
        "body": str(c.get("body") or ""),
        "created_at": str(c.get("created_at", "")),
        "url": str(c.get("html_url", "")),
    }


# ---------------------------------------------------------------------------
# 快照（展厅只读这一份 + proposals/）
# ---------------------------------------------------------------------------
def extract_slug(body: str) -> str:
    m = SLUG_RE.search(body or "")
    return m.group(1) if m else ""


def _excerpt(body: str, limit: int = 160) -> str:
    # 去掉 HTML 注释（slug 标记）、代码块，以及机器人写回的统计区（否则摘要会随票数变化）
    text = re.sub(r"<!--\s*VOTE_STATS_START\s*-->.*?<!--\s*VOTE_STATS_END\s*-->", " ", body or "", flags=re.S)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[#>*`_\-\[\]()!]+", " ", text)
    text = " ".join(text.split())
    return text[:limit]


def _alias_login(login: str) -> str:
    """公开文件里要出现的 GitHub 用户名若命中隐私串（本机账号名等），换成稳定别名。"""
    if not login or not redline_hit(login):
        return login
    return "user-" + hashlib.sha1(login.encode("utf-8")).hexdigest()[:8]


def _safe_contributors(items: Any) -> list[Any]:
    """过滤掉命中红线扫描的共创者条目（防止有人手工往数据文件里塞禁词）。"""
    out: list[Any] = []
    for item in items or []:
        text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False, sort_keys=True)
        if not redline_hit(str(text)):
            out.append(item)
    return out


def _release_is_clean(r: dict[str, Any]) -> bool:
    fields = ("title", "director", "proposer", "note", "proposal", "released_at", "ai_label", "video_url")
    text = "\n".join(str(r.get(k, "")) for k in fields)
    text += "\n" + "\n".join(str(c) for c in (r.get("contributors") or []))
    return not redline_hit(text)


def load_contributors(path: Path | None = None) -> dict[str, list[Any]]:
    """读 data/contributors.json：{slug 或 Issue 编号: [贡献者...]}（维护者登记，可选）。"""
    p = path or (ROOT / "data" / "contributors.json")
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    table = raw.get("contributors", raw) if isinstance(raw, dict) else {}
    if not isinstance(table, dict):
        return {}
    return {str(k): (v if isinstance(v, list) else [v]) for k, v in table.items() if k and not str(k).startswith("_")}


def _contributors_for(slug: str, number: int, issue_number: int, table: dict[str, list[Any]], releases: list[dict[str, Any]]) -> list[Any]:
    """合并三处来源：data/contributors.json（按 slug / Issue 号）、已上映清单里同提案的 contributors。"""
    out: list[Any] = []
    for key in (slug, str(issue_number), f"#{issue_number}", str(number), f"#{number}"):
        if key and key in table and not key.startswith("#0"):
            out.extend(table[key])
    rel_keys = {k for k in (slug, f"#{issue_number}", f"#{number}", str(issue_number), str(number)) if k}
    for r in releases or []:
        if str(r.get("proposal", "") or "") in rel_keys:
            out.extend(r.get("contributors") or [])
    # 去重（按 github/文本）
    seen: set[str] = set()
    merged: list[Any] = []
    for item in out:
        key = item.get("github", "") if isinstance(item, dict) else str(item)
        key = str(key).strip().lstrip("@").lower()
        if key and key not in seen:
            seen.add(key)
            merged.append(item)
    return _safe_contributors(merged)


def compute_quarantine(ledger: V.Ledger, issues: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """R2-B1：找出「标题/摘要命中公开红线禁词」的提案（隔离名单）。

    只扫描要写进公开文件的文本：Issue 标题、_excerpt(body) 摘要；slug 也扫一下（会写进 snapshot）。
    命中 → 该提案不写进 snapshot（不进展厅卡片/冲刺区），ledger.json 里标题换成占位，
    Issue 上挂「红线待改」标签并给提案人去重提醒；改干净后自动恢复。
    """
    out: dict[int, dict[str, Any]] = {}
    for number, state in ledger.proposals.items():
        issue = issues.get(number, {})
        title = str(issue.get("title") or state.title or "")
        body = str(issue.get("body") or "")
        excerpt = _excerpt(body)
        slug = extract_slug(body)
        hits = redline_hit(title, excerpt, slug)
        if hits:
            # 标题/slug 命中（或其它无法归因到正文的命中）→ 需要人工/提案人改 Issue；渲染的提醒里不回显词。
            unfixable = redline_hit(title, slug)
            out[number] = {
                "number": number,
                "author": str(issue.get("user") or ""),
                "words": sorted({str(h.get("word", "")) for h in hits}),
                "count": len(hits),
                "needs_issue_edit": bool(unfixable),
            }
    return out


def redline_fingerprint(info: dict[str, Any]) -> str:
    """隔离提醒的去重指纹：只由命中词集合算，不含禁词原文。"""
    return hashlib.sha1(",".join(info.get("words") or []).encode("utf-8")).hexdigest()[:8]


def redline_hold_marker(info: dict[str, Any]) -> str:
    return REDLINE_HOLD_MARK.format(f"{info['number']}:{redline_fingerprint(info)}")


def redline_hold_message(info: dict[str, Any]) -> str:
    """给提案人的提醒（不回显命中的词原文）。"""
    who = f"@{info['author']} " if info.get("author") else ""
    return (
        f"{who}你的提案标题或摘要里出现了公开红线禁词（身份标签或隐私串），按规则暂时不进展厅，"
        "已挂「红线待改」标签。请修改标题或正文里对应的字词；改干净后机器人会自动摘掉标签并恢复进展厅，"
        "不用重新提交。"
    )


def build_snapshot(cfg: Config, ledger: V.Ledger, issues: dict[int, dict[str, Any]], now: str,
                   releases: list[dict[str, Any]] | None = None,
                   quarantined: dict[int, dict[str, Any]] | None = None,
                   contributors: dict[str, list[Any]] | None = None) -> dict[str, Any]:
    data = ledger.to_dict(now)
    quarantined = compute_quarantine(ledger, issues) if quarantined is None else quarantined
    table = load_contributors() if contributors is None else contributors
    clean_releases = [r for r in (releases or []) if isinstance(r, dict) and _release_is_clean(r)]
    props: list[dict[str, Any]] = []
    for p in data["proposals"]:
        number = p["number"]
        if number in quarantined:
            continue  # R2-B1：标题/摘要命中公开红线禁词 → 隔离，不进展厅
        issue = issues.get(number, {})
        state = ledger.proposals[number]
        claim_state = state.claim_status(now)
        claim = state.claim if state.claim and claim_state == "active" else None
        slug = extract_slug(issue.get("body", "")) or f"issue-{number}"
        props.append({
            "slug": slug,
            "issue_number": number,
            "issue_url": p["url"] or (f"{cfg.repo_url()}/issues/{number}" if number else ""),
            "title": p["title"],
            "excerpt": _excerpt(issue.get("body", "")),
            # votes = 门槛判定用的有效券数（全周期累计、撤回扣减，跨季保留）；
            # votes_season 只作参考（本季新投）。
            "votes": p["votes_all_time"],
            "votes_all_time": p["votes_all_time"],
            "votes_season": p["votes_season"],
            "voters": p["distinct_voters"],
            "labels": list(state.labels),  # 同步后的标签（sync_all 会把加/去标签写回 state.labels）
            # to_dict 的 labels 是同步前的旧标签；这里按账本算出同步后的状态（满额 → 冲刺开机）。
            "status": next((l for l in ledger.desired_labels(state, now) if l in V.STATUS_LABELS), V.STATUS_COLLECTING),
            # claim_status：active / expired / released，或 ""（从未认领）。展厅靠它区分
            # 「上一任到期未交已释放」和「从来没人认领」。
            "claim_status": claim_state or "",
            "claim": None if not claim else {
                "director": _alias_login(claim.director),
                "deadline": claim.deadline,
                "confirmed": claim.confirmed,
                "extended": claim.extended,
                "status": claim.status,
                "last_progress_at": claim.last_progress_at,
                "last_delivery_at": claim.last_delivery_at,
                "confirmed_at": claim.confirmed_at,
            },
            "contributors": _contributors_for(slug, number, number, table, clean_releases),
        })
    props.sort(key=lambda x: (0 if str(x["slug"]).startswith(("001", "002", "003", "004", "005")) else 1, x["slug"]))
    return {
        "schema": 1,
        "generated_at": parse_dt(now).isoformat(),
        "repo": cfg.repo,
        "threshold": cfg.threshold,
        "monthly_slots": cfg.monthly_slots,
        "daily_vouchers": cfg.daily_vouchers,
        "default_vote": cfg.default_vote,
        "vote_max_per_comment": cfg.vote_max_per_comment,
        "per_proposal_vote_cap": cfg.per_proposal_vote_cap,
        "claim_lock_days": cfg.claim_lock_days,
        "claim_extension_days": cfg.claim_extension_days,
        "season_label": data["season"]["label"],
        "season_days_until_end": data["season"]["days_until_end"],
        "season": data["season"],
        "config": data["config"],
        "proposals": props,
        "releases": clean_releases,
    }


def load_releases(cfg: Config, path: Path | None = None) -> list[dict[str, Any]]:
    p = path or (ROOT / "data" / "releases.json")
    if not p.exists():
        return []
    raw = json.loads(p.read_text(encoding="utf-8"))
    return raw if isinstance(raw, list) else list(raw.get("releases", []))


# ---------------------------------------------------------------------------
# 写回 GitHub（幂等）
# ---------------------------------------------------------------------------
def already_replied(bot_comments: list[dict[str, Any]], marker: str) -> bool:
    return any(marker in str(c.get("body") or "") for c in bot_comments)


def reply_marker(comment_id: int) -> str:
    return RECEIPT_MARK.format(comment_id)


def post_reply(client: GitHub, repo: str, number: int, marker: str, message: str) -> None:
    body = f"{message}\n\n{marker}\n<!-- 机器人自动回执；算力券不是钱，只是喜爱程度的票数 -->"
    client.request("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})


def add_reaction(client: GitHub, repo: str, comment_id: int, content: str = "+1") -> None:
    try:
        client.request("POST", f"/repos/{repo}/issues/comments/{comment_id}/reactions", {"content": content})
    except ApiError as e:
        # 已有相同 reaction（200/201 之外的 422）或权限不足：不影响记账。
        if e.status not in (200, 201, 422):
            print(f"[warn] reaction 失败：{e}", file=sys.stderr)


def sync_issue_state(client: GitHub, repo: str, cfg: Config, ledger: V.Ledger, state: V.ProposalState, issue: dict[str, Any], comments: list[dict[str, Any]], now: str, dry_run: bool = False, trigger_comment_id: int | None = None, quarantine: dict[str, Any] | None = None) -> list[str]:
    """把单个 Issue 的统计区、标签、回执同步到 GitHub。返回做了什么（便于 dry-run 打印）。

    - quarantine：该提案命中公开红线禁词时的信息（标题/摘要不进展厅）→ 挂「红线待改」并去重提醒；
      改干净后（quarantine 为空）自动摘掉标签。
    - trigger_comment_id：只有这条评论会收到 👍 reaction（历史票不重发，避免打爆 GITHUB_TOKEN 限额）。
    """
    actions: list[str] = []
    number = state.number
    body = str(issue.get("body") or "")
    block = ledger.render_stats_block(state, now)
    new_body = V.upsert_stats_block(body, block)
    if new_body != body:
        actions.append("更新正文统计区")
        if not dry_run:
            patch_issue_quietly(client, repo, number, {"body": new_body})

    changes = ledger.label_changes(state, now)
    hold = V.LABEL_REDLINE_HOLD
    have = set(state.labels)
    # 红线暂扣标签：隔离中且还没挂 → 加；已恢复但仍挂着 → 删。
    if quarantine and hold not in have:
        if hold not in changes["add"]:
            changes["add"].append(hold)
    if not quarantine and hold in have:
        if hold not in changes["remove"]:
            changes["remove"].append(hold)
    for label in changes["add"]:
        actions.append(f"加标签 {label}")
        if not dry_run:
            try:
                client.request("POST", f"/repos/{repo}/issues/{number}/labels", {"labels": [label]})
            except ApiError as e:
                if e.status != 422:
                    raise
        state.labels.append(label)
    for label in changes["remove"]:
        actions.append(f"去标签 {label}")
        if not dry_run:
            try:
                client.request("DELETE", f"/repos/{repo}/issues/{number}/labels/{urllib.parse.quote(label)}")
            except ApiError as e:
                if e.status != 404:
                    raise
        state.labels = [l for l in state.labels if l != label]

    bot_bodies = [c for c in comments if is_bot_comment(c)]
    # 红线隔离提醒（带指纹标记去重；改干净后不再提醒；提醒正文不回显命中词）。
    if quarantine and "skipped_needs_access" not in quarantine:
        marker = redline_hold_marker(quarantine)
        if not already_replied(bot_bodies, marker):
            actions.append("红线提醒")
            if not dry_run:
                message = redline_hold_message(quarantine)
                # 提醒里绝对不回显命中词（如果正文/标题原文有禁词，不引用原文）
                safe_message = redline_scan(message, "notice", allow_blocks=False) and "（提醒文本命中红线，已省略细节）" or message
                post_reply(client, repo, number, marker, safe_message)

    for r in state.receipts:
        if r.status in ("ok", "rejected", "info") and r.kind not in ("none",):
            marker = reply_marker(r.comment_id)
            needs_reply = r.status == "rejected" or r.kind in ("claim", "unclaim", "confirm", "extend", "release") or r.status == "info"
            if needs_reply and not already_replied(bot_bodies, marker):
                actions.append(f"回执@{r.author}（{r.kind}/{r.status}）")
                if not dry_run:
                    post_reply(client, repo, number, marker, f"@{r.author} {r.message}")
            # R2-B2：只给本次触发的新评论点 👍；历史投票不再重发 reaction，cron 不发。
            if (trigger_comment_id is not None and r.comment_id == trigger_comment_id
                    and r.status == "ok" and r.kind in ("vote", "unvote") and not dry_run):
                add_reaction(client, repo, r.comment_id, "+1")
                actions.append(f"reaction:{r.comment_id}")
    return actions


def patch_issue_quietly(client: GitHub, repo: str, number: int, payload: dict[str, Any]) -> None:
    """PATCH Issue；机器人自己的 PATCH 会回一条 issues.edited 事件（sender 是机器人），
    主流程按 sender 跳过，不会自循环。"""
    client.request("PATCH", f"/repos/{repo}/issues/{number}", payload)


# ---------------------------------------------------------------------------
# 主流程：全量拉取 → 全局回放 → 同步 Issue/标签/回执 → 写 data/ → 触发 Pages
# ---------------------------------------------------------------------------
def fetch_all_proposals(client: GitHub, repo: str) -> tuple[dict[int, dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """拉取带「提案」标签的全部 Issue 及其全部评论。

    返回 (issues, raw_comments)。issues 里的 comments 已规范化并过滤机器人评论；
    raw_comments 保留 GitHub 原始结构，用于回执去重与标记判断。
    """
    raw_issues = [
        r for r in client.get_paginated(f"/repos/{repo}/issues?state=open&labels={urllib.parse.quote(PROPOSAL_LABEL)}")
        if "pull_request" not in r
    ]
    issues: dict[int, dict[str, Any]] = {}
    raw_comments: dict[int, list[dict[str, Any]]] = {}
    for raw in raw_issues:
        number = int(raw["number"])
        comments = client.get_paginated(f"/repos/{repo}/issues/{number}/comments")
        raw_comments[number] = comments
        issues[number] = normalize_issue(raw, comments)
    return issues, raw_comments


def event_kind(event: dict[str, Any] | None) -> str:
    """事件类型：issue_comment / issues / cron（None）。"""
    if not event:
        return "cron"
    if event.get("__kind__"):
        return str(event["__kind__"])
    if "comment" in event:
        return "issue_comment"
    if "issue" in event and "action" in event:
        return "issues"
    return "cron"


def event_skip_reason(event: dict[str, Any] | None) -> str | None:
    """哪些事件直接跳过（防自循环 / 无关事件）。返回跳过原因，None 表示要处理。"""
    if event is None:
        return None
    kind = event_kind(event)
    if kind == "issues":
        # 机器人自己 PATCH 正文 / 加标签产生的 issues 事件：sender 是 bot → 跳过，避免自循环。
        if is_bot_user(event.get("sender")):
            return "机器人自己改 Issue 触发的事件，忽略"
        issue_raw = event.get("issue") or {}
        labels = [l["name"] if isinstance(l, dict) else str(l) for l in (issue_raw.get("labels") or [])]
        if PROPOSAL_LABEL not in labels:
            return f"issue #{issue_raw.get('number', 0)} 没有「{PROPOSAL_LABEL}」标签，不处理"
        action = str(event.get("action") or "")
        # 置顶/转交/锁定等不影响公开文本与标签，不必重算；只处理编辑/标签/新开/重开。
        if action not in ("edited", "labeled", "unlabeled", "opened", "reopened"):
            return f"issues.{action} 事件不触发账本重算"
        return None
    if kind == "issue_comment":
        issue_raw = event.get("issue") or {}
        number = int(issue_raw.get("number", 0) or 0)
        labels = [l["name"] if isinstance(l, dict) else str(l) for l in (issue_raw.get("labels") or [])]
        if not number or PROPOSAL_LABEL not in labels:
            return f"issue #{number} 没有「{PROPOSAL_LABEL}」标签，不处理"
        trigger = event.get("comment") or {}
        if trigger and is_bot_comment(trigger):
            return "机器人自己的评论，忽略"
        return None
    return None


def collect_state(client: GitHub, repo: str, cfg: Config, now: str, event: dict[str, Any] | None = None) -> dict[str, Any]:
    """拿「全局」账本：所有带「提案」标签的 Issue + 全部评论，按时间全局回放。

    - 评论事件、Issue 编辑、每日 cron / workflow_dispatch 走同一条路径：同一个人同一天在
      不同提案下的投票共用一份每日余额（不会因为只看单条 Issue 而每题各投 3 张）。
    - event 只用来保证「触发评论」一定在输入里（评论列表有轻微延迟时补上），并用于跳过
      机器人自己产生的事件。
    """
    skip = event_skip_reason(event)
    if skip:
        return {"skipped": skip}
    issues, raw_comments = fetch_all_proposals(client, repo)
    if event is not None and event_kind(event) == "issue_comment":
        issue_raw = event["issue"]
        number = int(issue_raw["number"])
        trigger = event.get("comment") or {}
        if number not in issues:
            # 列表接口还没反映出新标签时，用事件里的 issue 补上。
            raw_comments[number] = client.get_paginated(f"/repos/{repo}/issues/{number}/comments")
            issues[number] = normalize_issue(issue_raw, raw_comments[number])
        # R3-N1：deleted 事件里被删的评论已经不在 API 列表里，不能把它从 payload 补回去；
        # 只有 created / edited 才把触发评论兜底补进输入（列表接口有轻微延迟时用）。
        if trigger and not is_bot_comment(trigger) and str(event.get("action") or "created") != "deleted":
            norm = normalize_comment(trigger)
            if all(int(c.get("id", 0)) != norm["id"] for c in raw_comments[number]):
                raw_comments[number].append(trigger)
            if all(c["id"] != norm["id"] for c in issues[number]["comments"]):
                issues[number]["comments"].append(norm)
    ledger = V.Ledger.from_issues(cfg, list(issues.values()), now)
    expired = ledger.apply_expiry(now)
    return {"issues": issues, "comments": raw_comments, "ledger": ledger, "expired": expired}


def full_rebuild(client: GitHub, repo: str, cfg: Config, now: str, event: dict[str, Any] | None = None) -> dict[str, Any]:
    """兼容入口：等于 collect_state。"""
    return collect_state(client, repo, cfg, now, event=event)


def dispatch_pages(client: GitHub, repo: str, ref: str = "main") -> bool:
    """数据有变化时显式触发 Pages 工作流（workflow_dispatch）。

    机器人用 GITHUB_TOKEN 提交的 [skip ci] 不会触发 push 类工作流，所以必须显式 dispatch；
    失败不致命（每日 cron 会兜底重建），只记一条 warn。
    """
    try:
        client.request("POST", f"/repos/{repo}/actions/workflows/pages.yml/dispatches", {"ref": ref})
        return True
    except ApiError as e:
        print(f"[warn] 触发 Pages 重建失败（每日 cron 会兜底）：{e}", file=sys.stderr)
        return False


# 每次运行都会变、但不代表内容有变的字段：比较「内容是否变了」时忽略它们。
VOLATILE_KEYS = ("generated_at",)


def _same_content(old: str | None, new: str) -> bool:
    """内容是否实质相同：逐字相等，或去掉 generated_at 这类时间戳后 JSON 相等。"""
    if old is None:
        return False
    if old == new:
        return True
    try:
        a, b = json.loads(old), json.loads(new)
    except (ValueError, TypeError):
        return False
    if isinstance(a, dict) and isinstance(b, dict):
        a = {k: v for k, v in a.items() if k not in VOLATILE_KEYS}
        b = {k: v for k, v in b.items() if k not in VOLATILE_KEYS}
        return a == b
    return False


def write_repo_file(client: GitHub, repo: str, path: str, content: str, message: str, dry_run: bool = False, max_conflict_attempts: int = 3) -> bool:
    """通过 Contents API 写文件；内容没变就不提交。返回是否写入。

    「没变」= 逐字相同，或去掉 generated_at 这类每次运行都会变的时间戳后 JSON 相同
    （同一条评论重放 / 普通留言触发同步时不会每次都多一个空提交）。
    并发场景下别人刚改过同一文件会返回 409/422（sha 不匹配）：重新读取当前 sha 后再试。
    """
    url = f"/repos/{repo}/contents/{urllib.parse.quote(path)}"
    payload: dict[str, Any] = {"message": message, "content": base64.b64encode(content.encode("utf-8")).decode("ascii")}
    for attempt in range(max_conflict_attempts):
        try:
            current = client.request("GET", url)
        except ApiError as e:
            if e.status != 404:
                raise
            current = None
        if current and isinstance(current, dict):
            try:
                old = base64.b64decode(current.get("content", "")).decode("utf-8")
            except Exception:
                old = None
            if _same_content(old, content):
                return False
            if current.get("sha"):
                payload["sha"] = current["sha"]
        else:
            payload.pop("sha", None)
        if dry_run:
            return True
        try:
            client.request("PUT", url, payload)
            return True
        except ApiError as e:
            if e.status in (409, 422) and attempt < max_conflict_attempts - 1:
                continue  # sha 冲突：重新读 sha 再写
            raise
    return False


def _alias_ledger_users(data: dict[str, Any]) -> dict[str, Any]:
    """R3-B1：data/ledger.json 出口统一给用户名做隐私别名（不改内存里的原始账本，回放仍来自评论）。

    覆盖 Ledger.to_dict() 里所有含 GitHub login 的字段：voters 的 key、claim.director、
    claim_history[*].director（将来若另有 *director*/*login* 字段也一并处理）。命中隐私串的
    登录名换成 _alias_login 的稳定别名 user-<sha1前8位>，否则原样保留。
    """
    for p in data.get("proposals", []):
        # voters: {login: {"赛季": 券数}} —— 改名后若与已有别名撞车就合并计数
        voters = p.get("voters") or {}
        renamed: dict[str, dict[str, int]] = {}
        for login, seasons in voters.items():
            alias = _alias_login(str(login))
            bucket = renamed.setdefault(alias, {})
            for season, n in (seasons or {}).items():
                bucket[str(season)] = bucket.get(str(season), 0) + int(n)
        p["voters"] = renamed
        claim = p.get("claim")
        if isinstance(claim, dict) and claim.get("director"):
            claim["director"] = _alias_login(str(claim["director"]))
        history = p.get("claim_history") or []
        p["claim_history"] = [
            {**h, "director": _alias_login(str(h["director"]))} if isinstance(h, dict) and h.get("director") else dict(h)
            for h in history
        ]
    return data


def _quarantined_ledger_dict(ledger: V.Ledger, now: str, quarantined: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """data/ledger.json 的内容：命中红线隔离的提案，标题/链接换成占位（不把禁词提交进 main）；
    所有用户名走 _alias_ledger_users 脱敏（R3-B1：隐私串登录名不能把写盘复检打崩）。"""
    data = ledger.to_dict(now)
    for p in data["proposals"]:
        if p["number"] in quarantined:
            p["title"] = f"（标题含红线词，暂扣中 #{p['number']}）"
            p["url"] = ""
    return _alias_ledger_users(data)


def render_data_files(cfg: Config, ledger: V.Ledger, issues: dict[int, dict[str, Any]], now: str,
                      quarantined: dict[int, dict[str, Any]] | None = None,
                      contributors: dict[str, list[Any]] | None = None) -> tuple[str, str]:
    """算出 data/ledger.json 与 data/snapshot.json 的完整内容（确定性输出，便于幂等比较）。

    写盘前最后一道闸：两个文件的内容都会被红线扫描器再扫一遍；若还有命中（不应该发生），
    直接抛错不写 —— 宁可这次不更新，也不把禁词提交进 main（否则 Pages/CI 会被自己的红线扫描卡死）。
    """
    quarantined = compute_quarantine(ledger, issues) if quarantined is None else quarantined
    data = _quarantined_ledger_dict(ledger, now, quarantined)
    ledger_json = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    snapshot = build_snapshot(cfg, ledger, issues, now, load_releases(cfg), quarantined=quarantined, contributors=contributors)
    snapshot_json = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    for name, text in (("data/ledger.json", ledger_json), ("data/snapshot.json", snapshot_json)):
        hits = redline_scan(text, name, allow_blocks=False)
        if hits:
            raise RuntimeError(f"拒绝写入 {name}：数据里仍有公开红线命中 {sorted({h['word'] for h in hits})}（应先隔离）")
    return ledger_json, snapshot_json


def sync_all(client: GitHub, repo: str, cfg: Config, state: dict[str, Any], now: str, dry_run: bool = False,
             trigger_comment_id: int | None = None, event_kind: str = "cron", actor: str = "") -> dict[str, Any]:
    """把全局账本同步到 GitHub：到期说明、每个 Issue 的统计区/标签/回执、data/ 两个文件、Pages 触发。

    - trigger_comment_id：本次触发事件的评论 id（issue_comment created 才有）→ 只给它点 👍；
      cron / workflow_dispatch / 编辑删除 / issues 事件传 None → 不发任何 reaction。
    - actor：事件发送者（sender.login）；若发现 PATCH 之后出现的是机器人自己（events 里 sender 是 bot），
      主流程已在外层跳过；这里仅记录。
    """
    ledger: V.Ledger = state["ledger"]
    issues: dict[int, dict[str, Any]] = state["issues"]
    comments_by_issue: dict[int, list[dict[str, Any]]] = state["comments"]
    quarantined = compute_quarantine(ledger, issues)
    report: dict[str, Any] = {
        "issues": {}, "expired": state["expired"], "ledger_written": False, "snapshot_written": False,
        "pages_dispatched": False, "quarantined": sorted(quarantined),
    }

    # 1) 给到期释放的认领发一条说明（带标记，不重复发）。
    for entry in state["expired"]:
        number = entry["proposal"]
        st = ledger.proposals[number]
        claim_hist = [h for h in st.claim_history if h.get("action") == "expired" and h.get("director") == entry["director"]]
        at = claim_hist[-1]["at"] if claim_hist else entry["at"]
        marker = EXPIRED_MARK.format(entry["director"], at)
        bot = [c for c in comments_by_issue.get(number, []) if is_bot_comment(c)]
        if not already_replied(bot, marker):
            report["issues"].setdefault(number, []).append(f"到期释放说明@{entry['director']}")
            if not dry_run:
                when = parse_dt(at).strftime("%Y-%m-%d %H:%M")
                post_reply(client, repo, number, marker,
                           f"@{entry['director']} 的认领已到期（{when} 北京时间截止前未交样片或明确进度），已自动释放回池。欢迎其他导演评论 `/claim 制作思路 + 预计交付日期` 重新认领。")

    # 2) 每个 Issue：统计区、标签、回执、reaction（只对触发评论）。
    for number in sorted(issues):
        st = ledger.proposals[number]
        st.labels = list(issues[number]["labels"])
        actions = sync_issue_state(client, repo, cfg, ledger, st, issues[number], comments_by_issue.get(number, []), now,
                                   dry_run=dry_run, trigger_comment_id=trigger_comment_id, quarantine=quarantined.get(number))
        report["issues"].setdefault(number, []).extend(actions)
        # 回执里已回过的也记下来（便于测试/排查）
        for r in st.receipts:
            if r.status in ("ok", "rejected", "info") and r.kind != "none":
                report["issues"][number].append(f"receipt:{r.kind}:{r.comment_id}:{r.status}")

    # 3) data/ledger.json 与 data/snapshot.json：内容没变不提交；写前再扫一遍红线。
    ledger_json, snapshot_json = render_data_files(cfg, ledger, issues, now, quarantined=quarantined)
    report["ledger_written"] = write_repo_file(client, repo, "data/ledger.json", ledger_json, "chore(data): 更新算力券账本 [skip ci]", dry_run=dry_run)
    report["snapshot_written"] = write_repo_file(client, repo, "data/snapshot.json", snapshot_json, "chore(data): 更新展厅快照 [skip ci]", dry_run=dry_run)

    # 4) 数据有变化 → 显式触发 Pages 重建。
    if (report["ledger_written"] or report["snapshot_written"]) and not dry_run:
        report["pages_dispatched"] = dispatch_pages(client, repo)
    return report


def event_trigger_comment_id(event: dict[str, Any] | None) -> int | None:
    """issue_comment created 的新评论 id；其它事件（edited/deleted/issues/cron）返回 None。"""
    if not event or event.get("__kind__") != "issue_comment":
        return None
    if str(event.get("action") or "created") != "created":
        return None
    cid = (event.get("comment") or {}).get("id")
    try:
        return int(cid) if cid is not None else None
    except (TypeError, ValueError):
        return None


def process_event(client: GitHub, repo: str, cfg: Config, event: dict[str, Any] | None, now: str, dry_run: bool = False) -> dict[str, Any]:
    """任何事件（issue_comment / issues / None=cron）的统一入口：全局回放 + 同步。

    - sender 是机器人（github-actions[bot]）→ 直接跳过（防自循环：机器人 PATCH 正文/加标签
      会产生新的 issues.edited / issues.labeled 事件）。
    - 👍 reaction 只发给 issue_comment created 的新评论（trigger_comment_id）；其它事件为 None。
    """
    ev = dict(event) if event is not None else None
    if ev is not None and not ev.get("__kind__"):
        ev["__kind__"] = "issue_comment" if "comment" in ev else ("issues" if "issue" in ev and "action" in ev else "cron")
    if ev is not None and is_bot_user(ev.get("sender")):
        return {"skipped": "sender 是机器人（防自循环），忽略"}
    state = collect_state(client, repo, cfg, now, event=ev)
    if "skipped" in state:
        return state
    report = sync_all(
        client, repo, cfg, state, now, dry_run=dry_run,
        trigger_comment_id=event_trigger_comment_id(ev),
        event_kind=event_kind(ev),
        actor=str(((ev or {}).get("sender") or {}).get("login", "")),
    )
    if ev is not None and ev.get("issue"):
        try:
            report["trigger_issue"] = int(ev["issue"]["number"])
        except (KeyError, TypeError, ValueError):
            pass
    return report


def process_comment_event(client: GitHub, repo: str, cfg: Config, event: dict[str, Any], now: str, dry_run: bool = False) -> dict[str, Any]:
    """issue_comment 事件（created / edited / deleted 都走这里）：全局回放 + 同步。"""
    ev = dict(event)
    ev.setdefault("__kind__", "issue_comment")
    return process_event(client, repo, cfg, ev, now, dry_run=dry_run)


# ---------------------------------------------------------------------------
# 本地 dry-run（fixture）
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 本地 dry-run（fixture）
# ---------------------------------------------------------------------------
def run_fixture(path: Path, cfg: Config, now_override: str | None = None, verbose: bool = True) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    now = now_override or raw.get("now") or datetime.now(BEIJING).isoformat()
    issues = []
    for raw_issue in raw.get("issues", []):
        issue = {
            "number": int(raw_issue["number"]),
            "title": str(raw_issue.get("title", "")),
            "html_url": str(raw_issue.get("html_url", "")),
            "user": str(raw_issue.get("user", "")),
            "body": str(raw_issue.get("body", "")),
            "labels": [l["name"] if isinstance(l, dict) else str(l) for l in raw_issue.get("labels", [])],
            "comments": [normalize_comment(c) for c in raw_issue.get("comments", []) if not is_bot_comment(c)],
        }
        issues.append(issue)
    ledger = V.Ledger.from_issues(cfg, issues, now)
    labels_before = {i["number"]: list(i["labels"]) for i in issues}
    expired = ledger.apply_expiry(now)
    report: dict[str, Any] = {"now": now, "expired": expired, "issues": []}
    for issue in sorted(issues, key=lambda i: i["number"]):
        state = ledger.proposals[issue["number"]]
        state.labels = list(issue["labels"])
        # 标签按同步后的样子再算一遍
        changes = ledger.label_changes(state, now)
        after = [l for l in state.labels if l not in changes["remove"]] + changes["add"]
        stats = ledger.render_stats_block(state, now)
        report["issues"].append({
            "number": state.number,
            "title": state.title,
            "votes_effective": state.total_all_seasons(),
            "votes_season": state.total_in_season(cfg.season_index(beijing_date(now))),
            "votes_all_time": state.total_all_seasons(),
            "voters": {k: dict(v) for k, v in state.voters.items()},
            "labels_before": labels_before[state.number],
            "labels_after": after,
            "label_changes": changes,
            "claim": None if not state.claim else {
                "director": state.claim.director, "deadline": state.claim.deadline,
                "confirmed": state.claim.confirmed, "extended": state.claim.extended, "status": state.claim.status,
                "last_progress_at": state.claim.last_progress_at, "last_delivery_at": state.claim.last_delivery_at,
                "confirmed_at": state.claim.confirmed_at,
            },
            "receipts": [{"comment_id": r.comment_id, "author": r.author, "kind": r.kind, "status": r.status, "counted": r.counted, "message": r.message} for r in state.receipts],
            "stats_block": stats,
        })
    issue_map = {i["number"]: i for i in issues}
    quarantined = compute_quarantine(ledger, issue_map)
    report["quarantined"] = {str(k): {"title_hit": True, "words_hidden": v["count"]} for k, v in quarantined.items()}
    report["ledger"] = _quarantined_ledger_dict(ledger, now, quarantined)
    report["snapshot"] = build_snapshot(cfg, ledger, issue_map, now, load_releases(cfg), quarantined=quarantined)
    if verbose:
        print(f"== dry-run @ {now} ==")
        for it in report["issues"]:
            print(f"\nIssue #{it['number']} {it['title']}")
            print(f"  有效券数 {it['votes_effective']}（其中本季新投 {it['votes_season']}；历史 {it['votes_all_time']}），投票人 {len(it['voters'])}")
            print(f"  标签: {it['labels_before']} -> {it['labels_after']}")
            print(f"  认领: {it['claim']}")
            for r in it["receipts"]:
                mark = {"ok": "[OK]", "rejected": "[NO]", "info": "[i]", "noop": "[=]"}.get(r["status"], " ")
                if r["kind"] == "none":
                    continue
                print(f"  {mark} [{r['kind']}] @{r['author']} #{r['comment_id']} +{r['counted']}: {r['message']}")
        if expired:
            print(f"\n到期释放: {expired}")
        if quarantined:
            print(f"\n红线隔离（不进展厅，挂「{V.LABEL_REDLINE_HOLD}」并提醒提案人）: {sorted(quarantined)}")
        print(f"\n生成快照：{len(report['snapshot']['proposals'])} 条提案")
    return report


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="open-director 算力券账本更新")
    ap.add_argument("--dry-run", action="store_true", help="只计算并打印，不联网、不写仓库")
    ap.add_argument("--fixture", help="本地 fixture JSON（含 issues/comments）")
    ap.add_argument("--now", help="注入当前时间（ISO 8601），便于测试到期释放")
    ap.add_argument("--config", help="config.json 路径")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)

    if args.fixture:
        report = run_fixture(Path(args.fixture), cfg, now_override=args.now, verbose=not args.quiet)
        return 0

    if args.dry_run:
        print("dry-run 需要配合 --fixture 使用", file=sys.stderr)
        return 2

    token = os.environ.get("GITHUB_TOKEN", "")
    repo = os.environ.get("GITHUB_REPOSITORY", cfg.repo)
    if not token:
        print("缺少 GITHUB_TOKEN", file=sys.stderr)
        return 2
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    now = args.now or datetime.now(BEIJING).isoformat()
    client = GitHub(token, repo)

    event: dict[str, Any] | None = None
    if event_name in ("issue_comment", "issues") and event_path:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        event["__kind__"] = event_name if event_name != "issues" else "issues"
        # 机器人自己改 Issue 正文/标签/评论会产生 issues.edited / issue_comment 事件：sender 是 bot 就跳过（防自循环）。
        sender = event.get("sender") or {}
        if is_bot_user(sender):
            print(json.dumps({"skipped": "sender 是机器人（防自循环），忽略"}, ensure_ascii=False))
            return 0

    # 所有事件共用同一条路径：全局回放 + 同步 + 写 data/ + 触发 Pages。
    report = process_event(client, repo, cfg, event, now, dry_run=False)
    if "skipped" in report:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    state = {"issues": {n: None for n in report.get("issues", [])}, "expired": report.get("expired", [])}
    print(json.dumps({
        "issues": sorted(state["issues"]),
        "expired": [e["director"] for e in state["expired"]],
        "quarantined": report["quarantined"],
        "ledger_written": report["ledger_written"],
        "snapshot_written": report["snapshot_written"],
        "pages_dispatched": report["pages_dispatched"],
        "actions": {str(k): len(v) for k, v in report["issues"].items()},
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
