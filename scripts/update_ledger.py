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
1. 拉取带 `提案` 标签的 Issue 及其全部评论（忽略机器人自己的评论）。
2. 用 scripts/votes.py 从评论重建账本（评论是唯一原始凭证，重跑幂等）。
3. 按需更新：Issue 正文的统计区（只动 VOTE_STATS 标记之间）、状态/认领标签、
   回执评论（带隐藏标记，同一评论只回一次）、触发评论的 👍 reaction。
4. 每日清理到期未交的认领，并写出 data/ledger.json 与 data/snapshot.json。

边界
----
- 只用标准库（urllib）；只认固定指令，绝不执行评论里的任何代码或 shell。
- 401/403/429/5xx 做指数退避重试；写操作前先读现状，尽量幂等。
- 提交信息带 [skip ci]，工作流也用 paths-ignore 排除 data/，避免自循环。
"""
from __future__ import annotations

import argparse
import base64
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
from scripts.config import BEIJING, Config, beijing_date, load_config, parse_dt  # noqa: E402

API_DEFAULT = "https://api.github.com"
PROPOSAL_LABEL = "提案"
RECEIPT_MARK = "<!-- receipt:{} -->"
EXPIRED_MARK = "<!-- claim-expired:{}:{} -->"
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
    text = re.sub(r"<!--.*?-->", " ", body or "", flags=re.S)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[#>*`_\-\[\]()!]+", " ", text)
    text = " ".join(text.split())
    return text[:limit]


def build_snapshot(cfg: Config, ledger: V.Ledger, issues: dict[int, dict[str, Any]], now: str, releases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    data = ledger.to_dict(now)
    day = beijing_date(now)
    season = cfg.season_index(day)
    props: list[dict[str, Any]] = []
    for p in data["proposals"]:
        number = p["number"]
        issue = issues.get(number, {})
        state = ledger.proposals[number]
        claim = state.claim if state.claim and state.claim_status(now) == "active" else None
        slug = extract_slug(issue.get("body", "")) or f"issue-{number}"
        props.append({
            "slug": slug,
            "issue_number": number,
            "issue_url": p["url"] or (f"{cfg.repo_url()}/issues/{number}" if number else ""),
            "title": p["title"],
            "excerpt": _excerpt(issue.get("body", "")),
            "votes": p["votes_season"],
            "votes_all_time": p["votes_all_time"],
            "voters": p["distinct_voters"],
            "labels": list(p["labels"]),
            # to_dict 的 labels 是同步前的旧标签；这里按账本算出同步后的状态（满额 → 冲刺开机）。
            "status": next((l for l in ledger.desired_labels(state, now) if l in V.STATUS_LABELS), V.STATUS_COLLECTING),
            "claim": None if not claim else {
                "director": claim.director,
                "deadline": claim.deadline,
                "confirmed": claim.confirmed,
                "extended": claim.extended,
            },
        })
    props.sort(key=lambda x: (0 if str(x["slug"]).startswith(("001", "002", "003", "004", "005")) else 1, x["slug"]))
    return {
        "schema": 1,
        "generated_at": parse_dt(now).isoformat(),
        "repo": cfg.repo,
        "threshold": cfg.threshold,
        "monthly_slots": cfg.monthly_slots,
        "season": data["season"],
        "config": data["config"],
        "proposals": props,
        "releases": releases or [],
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


def sync_issue_state(client: GitHub, repo: str, cfg: Config, ledger: V.Ledger, state: V.ProposalState, issue: dict[str, Any], comments: list[dict[str, Any]], now: str, dry_run: bool = False) -> list[str]:
    """把单个 Issue 的统计区、标签、回执同步到 GitHub。返回做了什么（便于 dry-run 打印）。"""
    actions: list[str] = []
    number = state.number
    body = str(issue.get("body") or "")
    block = ledger.render_stats_block(state, now)
    new_body = V.upsert_stats_block(body, block)
    if new_body != body:
        actions.append("更新正文统计区")
        if not dry_run:
            client.request("PATCH", f"/repos/{repo}/issues/{number}", {"body": new_body})

    changes = ledger.label_changes(state, now)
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
    for r in state.receipts:
        if r.status in ("ok", "rejected", "info") and r.kind not in ("none",):
            marker = reply_marker(r.comment_id)
            needs_reply = r.status == "rejected" or r.kind in ("claim", "unclaim", "confirm", "extend", "release") or r.status == "info"
            if needs_reply and not already_replied(bot_bodies, marker):
                actions.append(f"回执@{r.author}（{r.kind}/{r.status}）")
                if not dry_run:
                    post_reply(client, repo, number, marker, f"@{r.author} {r.message}")
            if r.status == "ok" and r.kind in ("vote", "unvote") and not dry_run:
                add_reaction(client, repo, r.comment_id, "+1")
    return actions


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def process_comment_event(client: GitHub, repo: str, cfg: Config, event: dict[str, Any], now: str, dry_run: bool = False) -> dict[str, Any]:
    issue_raw = event["issue"]
    number = int(issue_raw["number"])
    labels = [l["name"] if isinstance(l, dict) else str(l) for l in issue_raw.get("labels", [])]
    if PROPOSAL_LABEL not in labels:
        return {"skipped": f"issue #{number} 没有「{PROPOSAL_LABEL}」标签，不处理"}
    trigger = event.get("comment") or {}
    if trigger and is_bot_comment(trigger):
        return {"skipped": "机器人自己的评论，忽略"}
    comments = client.get_paginated(f"/repos/{repo}/issues/{number}/comments")
    issue = normalize_issue(issue_raw, comments)
    ledger = V.Ledger(cfg)
    state = ledger.ingest_issue(issue, now)
    ledger.apply_expiry(now, only=number)
    actions = sync_issue_state(client, repo, cfg, ledger, state, issue, comments, now, dry_run=dry_run)
    return {"issue": number, "votes": state.total_in_season(cfg.season_index(beijing_date(now))), "actions": actions}


def full_rebuild(client: GitHub, repo: str, cfg: Config, now: str) -> dict[str, Any]:
    """读全部带「提案」标签的 Issue 与评论，重建账本并清理到期认领（不写回，由调用方同步）。"""
    raw_issues = [r for r in client.get_paginated(f"/repos/{repo}/issues?state=open&labels={urllib.parse.quote(PROPOSAL_LABEL)}") if "pull_request" not in r]
    issues: dict[int, dict[str, Any]] = {}
    comments_by_issue: dict[int, list[dict[str, Any]]] = {}
    for raw in raw_issues:
        number = int(raw["number"])
        comments = client.get_paginated(f"/repos/{repo}/issues/{number}/comments")
        comments_by_issue[number] = comments
        issues[number] = normalize_issue(raw, comments)
    ledger = V.Ledger.from_issues(cfg, list(issues.values()), now)
    expired = ledger.apply_expiry(now)
    return {"issues": issues, "comments": comments_by_issue, "expired": expired, "ledger": ledger}


def write_repo_file(client: GitHub, repo: str, path: str, content: str, message: str, dry_run: bool = False) -> bool:
    """通过 Contents API 写文件；内容没变就不提交。返回是否写入。"""
    url = f"/repos/{repo}/contents/{urllib.parse.quote(path)}"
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
        if old == content:
            return False
    payload: dict[str, Any] = {"message": message, "content": base64.b64encode(content.encode("utf-8")).decode("ascii")}
    if current and isinstance(current, dict) and current.get("sha"):
        payload["sha"] = current["sha"]
    if dry_run:
        return True
    client.request("PUT", url, payload)
    return True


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
            "votes_season": state.total_in_season(cfg.season_index(beijing_date(now))),
            "votes_all_time": state.total_all_seasons(),
            "voters": {k: dict(v) for k, v in state.voters.items()},
            "labels_before": labels_before[state.number],
            "labels_after": after,
            "label_changes": changes,
            "claim": None if not state.claim else {
                "director": state.claim.director, "deadline": state.claim.deadline,
                "confirmed": state.claim.confirmed, "extended": state.claim.extended, "status": state.claim.status,
            },
            "receipts": [{"comment_id": r.comment_id, "author": r.author, "kind": r.kind, "status": r.status, "counted": r.counted, "message": r.message} for r in state.receipts],
            "stats_block": stats,
        })
    report["ledger"] = ledger.to_dict(now)
    report["snapshot"] = build_snapshot(cfg, ledger, {i["number"]: i for i in issues}, now, load_releases(cfg))
    if verbose:
        print(f"== dry-run @ {now} ==")
        for it in report["issues"]:
            print(f"\nIssue #{it['number']} {it['title']}")
            print(f"  本季券数 {it['votes_season']}（历史累计 {it['votes_all_time']}），投票人 {len(it['voters'])}")
            print(f"  标签: {it['labels_before']} -> {it['labels_after']}")
            print(f"  认领: {it['claim']}")
            for r in it["receipts"]:
                mark = {"ok": "[OK]", "rejected": "[NO]", "info": "[i]", "noop": "[=]"}.get(r["status"], " ")
                if r["kind"] == "none":
                    continue
                print(f"  {mark} [{r['kind']}] @{r['author']} #{r['comment_id']} +{r['counted']}: {r['message']}")
        if expired:
            print(f"\n到期释放: {expired}")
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

    if event_name == "issue_comment" and event_path:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        result = process_comment_event(client, repo, cfg, event, now)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    # schedule / workflow_dispatch / 其他：全量重建
    result = full_rebuild(client, repo, cfg, now)
    ledger: V.Ledger = result["ledger"]
    issues: dict[int, dict[str, Any]] = result["issues"]
    comments_by_issue: dict[int, list[dict[str, Any]]] = result["comments"]

    # 给到期释放的认领发一条说明（带标记，不重复发）。
    for entry in result["expired"]:
        number = entry["proposal"]
        state = ledger.proposals[number]
        claim_hist = [h for h in state.claim_history if h.get("action") == "expired" and h.get("director") == entry["director"]]
        at = claim_hist[-1]["at"] if claim_hist else entry["at"]
        marker = EXPIRED_MARK.format(entry["director"], at)
        bot = [c for c in comments_by_issue.get(number, []) if is_bot_comment(c)]
        if not already_replied(bot, marker):
            when = parse_dt(at).strftime("%Y-%m-%d %H:%M")
            post_reply(client, repo, number, marker,
                       f"@{entry['director']} 的认领已到期（{when} 北京时间前未交样片或进度），已自动释放回池。欢迎其他导演评论 `/claim 制作思路 + 预计交付日期` 重新认领。")

    for number, issue in sorted(issues.items()):
        state = ledger.proposals[number]
        state.labels = list(issue["labels"])
        sync_issue_state(client, repo, cfg, ledger, state, issue, comments_by_issue[number], now, dry_run=False)

    ledger_json = json.dumps(ledger.to_dict(now), ensure_ascii=False, indent=2) + "\n"
    snapshot = build_snapshot(cfg, ledger, issues, now, load_releases(cfg))
    snapshot_json = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    write_repo_file(client, repo, "data/ledger.json", ledger_json, "chore(data): 更新算力券账本 [skip ci]")
    write_repo_file(client, repo, "data/snapshot.json", snapshot_json, "chore(data): 更新展厅快照 [skip ci]")
    print(json.dumps({"issues": sorted(issues), "expired": result["expired"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
