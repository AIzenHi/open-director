"""B1 / B2：评论事件走全局账本 + 幂等落盘 data/ + 显式触发 Pages（全部用假 client，不联网）。"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, FIXTURES, ROOT  # noqa: E402

from scripts import update_ledger as U  # noqa: E402
from scripts import votes as V  # noqa: E402

NOW = "2026-12-31T12:00:00+08:00"
REPO = "AIzenHi/open-director"


class FakeGitHub:
    """内存版 GitHub：issue 评论可变、contents 版本化；记录每次调用。"""

    def __init__(self, issues: list[dict] | None = None):
        self.issues: dict[int, dict] = {}
        for it in issues or []:
            it = json.loads(json.dumps(it))
            it.setdefault("comments", [])
            it.setdefault("labels", [])
            self.issues[int(it["number"])] = it
        self.files: dict[str, tuple[str, str]] = {}  # path -> (content, sha)
        self.calls: list[tuple[str, str, dict | None]] = []
        self._sha = 0
        self.fail_put_once_with: int | None = None  # 模拟 Contents PUT 第一次 409

    # ---- 测试用：模拟有人在 Issue 下发评论 ----
    def add_comment(self, number: int, author: str, body: str, at: str, cid: int) -> dict:
        c = {"id": cid, "user": {"login": author, "type": "User"}, "body": body, "created_at": at,
             "html_url": f"https://github.com/{REPO}/issues/{number}#issuecomment-{cid}"}
        self.issues[number]["comments"].append(c)
        return c

    def seed_file(self, path: str, content: str) -> None:
        self._sha += 1
        self.files[path] = (content, f"sha{self._sha}")

    # ---- GitHub 客户端接口 ----
    def get_paginated(self, path: str, per_page: int = 100) -> list:
        self.calls.append(("GET_PAGINATED", path, None))
        if "/issues?" in path or path.endswith("/issues"):
            return [json.loads(json.dumps(i)) for i in self.issues.values()]
        if path.endswith("/comments"):
            n = int(path.split("/issues/")[1].split("/")[0])
            return [json.loads(json.dumps(c)) for c in self.issues[n].get("comments", [])]
        return []

    def request(self, method: str, path: str, body=None):
        self.calls.append((method, path, json.loads(json.dumps(body)) if body is not None else None))
        if "/contents/" in path:
            rel = path.split("/contents/", 1)[1]
            rel = U.urllib.parse.unquote(rel)
            if method == "GET":
                if rel not in self.files:
                    raise U.ApiError(404, "Not Found", path)
                content, sha = self.files[rel]
                return {"content": base64.b64encode(content.encode("utf-8")).decode("ascii"), "sha": sha}
            if method == "PUT":
                if self.fail_put_once_with is not None:
                    code = self.fail_put_once_with
                    self.fail_put_once_with = None
                    # 模拟并发：别人抢先写了一次，文件 sha 变了，所以这次 PUT 因 sha 不匹配失败
                    self._sha += 1
                    self.files[rel] = (self.files[rel][0] + "\n<!-- concurrent write -->\n", f"sha{self._sha}")
                    raise U.ApiError(code, "sha mismatch", path)
                self._sha += 1
                content = base64.b64decode(body["content"]).decode("utf-8")
                self.files[rel] = (content, f"sha{self._sha}")
                return {"content": {"path": rel}, "commit": {"sha": f"commit{self._sha}"}}
        if method == "POST" and path.endswith("/dispatches"):
            return None
        if method == "POST" and path.endswith("/comments"):
            n = int(path.split("/issues/")[1].split("/")[0])
            c = {"id": 900000 + len(self.issues[n]["comments"]), "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "body": body["body"], "created_at": NOW}
            self.issues[n]["comments"].append(c)
            return c
        if method == "POST" and path.endswith("/labels"):
            n = int(path.split("/issues/")[1].split("/")[0])
            have = [l["name"] for l in self.issues[n]["labels"]]
            for lb in body["labels"]:
                if lb not in have:
                    self.issues[n]["labels"].append({"name": lb})
            return []
        if method == "DELETE" and "/labels/" in path:
            n = int(path.split("/issues/")[1].split("/")[0])
            label = U.urllib.parse.unquote(path.split("/labels/")[1])
            self.issues[n]["labels"] = [l for l in self.issues[n]["labels"] if l["name"] != label]
            return []
        if method == "PATCH" and path.endswith(f"/issues/{path.rsplit('/', 1)[1]}"):
            n = int(path.rsplit("/", 1)[1])
            self.issues[n]["body"] = body["body"]
            return self.issues[n]
        if method == "POST" and path.endswith("/reactions"):
            return {"ok": True}
        return {}

    # ---- 查询辅助 ----
    def puts(self) -> list[tuple[str, dict]]:
        return [(p, b) for (m, p, b) in self.calls if m == "PUT" and "/contents/" in p]

    def dispatches(self) -> list[dict]:
        return [b for (m, p, b) in self.calls if m == "POST" and p.endswith("/dispatches")]

    def comments_text(self, n: int) -> str:
        return "\n".join(c["body"] for c in self.issues[n]["comments"])


def make_issue(number: int, title: str, body: str = "<!-- slug: 001-x -->\n正文", labels=None) -> dict:
    return {"number": number, "title": title, "html_url": f"https://github.com/{REPO}/issues/{number}",
            "user": {"login": "AIzenHi"}, "body": body, "labels": [{"name": n} for n in (labels or ["提案", "状态:征集中"])],
            "comments": []}


def event_for(issue: dict, comment: dict) -> dict:
    return {"action": "created", "issue": json.loads(json.dumps(issue)), "comment": json.loads(json.dumps(comment))}


class TestCrossProposalDailyBalance(unittest.TestCase):
    """B1：同一个人同一天在 A、B 两个提案各评论 /vote 3 —— 合计只能 3 张，且与全量重建一致。"""

    def _run_two_events(self, fake: FakeGitHub):
        c1 = fake.add_comment(1, "alice", "/vote 3", "2026-12-31T09:00:00+08:00", 101)
        r1 = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c1), "2026-12-31T09:00:05+08:00")
        c2 = fake.add_comment(2, "alice", "/vote 3", "2026-12-31T10:00:00+08:00", 102)
        r2 = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[2], c2), "2026-12-31T10:00:05+08:00")
        return r1, r2

    def test_second_event_sees_first_proposal_spending(self):
        fake = FakeGitHub([make_issue(1, "提案：A 提案"), make_issue(2, "提案：B 提案")])
        r1, r2 = self._run_two_events(fake)
        self.assertEqual(r1["trigger_issue"], 1)
        # #1 记 3 张
        self.assertIn("**3 / 50**", fake.issues[1]["body"])
        # #2 同一人当天余额已用完 → 0 张，Issue 正文里不出现 3
        self.assertIn("**0 / 50**", fake.issues[2]["body"])
        ledger = json.loads(fake.files["data/ledger.json"][0])
        p1 = next(p for p in ledger["proposals"] if p["number"] == 1)
        p2 = next(p for p in ledger["proposals"] if p["number"] == 2)
        self.assertEqual(p1["votes_all_time"], 3)
        self.assertEqual(p2["votes_all_time"], 0)
        self.assertEqual(sum(p["votes_all_time"] for p in ledger["proposals"]), 3)  # 跨提案合计 = 每日 3 张
        # #2 下收到一条「没记上」回执
        self.assertIn("没记上", fake.comments_text(2))

    def test_two_events_agree_with_full_rebuild(self):
        fake = FakeGitHub([make_issue(1, "提案：A 提案"), make_issue(2, "提案：B 提案")])
        self._run_two_events(fake)
        event_ledger = json.loads(fake.files["data/ledger.json"][0])
        event_snap = json.loads(fake.files["data/snapshot.json"][0])
        rebuild = U.full_rebuild(fake, REPO, CFG, "2026-12-31T23:00:00+08:00")
        rebuilt = rebuild["ledger"].to_dict("2026-12-31T23:00:00+08:00")
        by_num = lambda d: {p["number"]: (p["votes_all_time"], p["votes_season"], p["voters"]) for p in d["proposals"]}
        self.assertEqual(by_num(event_ledger), by_num(rebuilt))
        self.assertEqual(by_num(event_ledger), {1: (3, 3, {"alice": {"12": 3}}), 2: (0, 0, {})})
        # 展厅快照里的票数也一致
        snap_votes = {p["issue_number"]: p["votes"] for p in event_snap["proposals"]}
        self.assertEqual(snap_votes, {1: 3, 2: 0})
        # 每日 cron 全量重建后再跑一遍事件路径，幂等不翻倍
        U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[2], fake.issues[2]["comments"][0]), "2026-12-31T23:05:00+08:00")
        ledger2 = json.loads(fake.files["data/ledger.json"][0])
        self.assertEqual(by_num(ledger2), {1: (3, 3, {"alice": {"12": 3}}), 2: (0, 0, {})})

    def test_remaining_balance_can_go_to_second_proposal(self):
        # 先投 2 张给 A，再投 2 张给 B → B 只记 1 张（当天总额 3）
        fake = FakeGitHub([make_issue(1, "提案：A"), make_issue(2, "提案：B")])
        c1 = fake.add_comment(1, "bob", "/vote 2", "2026-12-31T09:00:00+08:00", 201)
        U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c1), "2026-12-31T09:00:01+08:00")
        c2 = fake.add_comment(2, "bob", "/vote 2", "2026-12-31T09:30:00+08:00", 202)
        U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[2], c2), "2026-12-31T09:30:01+08:00")
        ledger = json.loads(fake.files["data/ledger.json"][0])
        by = {p["number"]: p["votes_all_time"] for p in ledger["proposals"]}
        self.assertEqual(by, {1: 2, 2: 1})
        self.assertIn("**1 / 50**", fake.issues[2]["body"])  # Issue 正文里的统计区显示 1

    def test_cron_path_after_events_reverts_nothing(self):
        # 事件路径写下的数据与之后 cron 全量同步写下的数据逐字节一致（不会回滚）
        fake = FakeGitHub([make_issue(1, "提案：A 提案", "<!-- slug: 001-雨 -->\n正文"), make_issue(2, "提案：B 提案", "<!-- slug: 002-船 -->\n正文")])
        self._run_two_events(fake)
        event_ledger, event_snap = fake.files["data/ledger.json"][0], fake.files["data/snapshot.json"][0]
        # 换一个时刻（内容不变）做全量同步
        report = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], fake.issues[1]["comments"][0]), "2026-12-31T23:59:00+08:00")
        self.assertEqual(fake.files["data/ledger.json"][0], event_ledger)
        self.assertEqual(fake.files["data/snapshot.json"][0], event_snap)
        self.assertEqual((report["ledger_written"], report["snapshot_written"]), (False, False))  # 内容没变不提交


class TestWriteAndDispatch(unittest.TestCase):
    """B2：评论事件后 data/ledger.json + data/snapshot.json 幂等写入，内容变才触发 Pages。"""

    def test_comment_event_writes_ledger_and_snapshot_then_dispatches_pages(self):
        fake = FakeGitHub([make_issue(1, "提案：A 提案")])
        fake.seed_file("data/ledger.json", (ROOT / "data" / "ledger.json").read_text(encoding="utf-8"))
        fake.seed_file("data/snapshot.json", (ROOT / "data" / "snapshot.json").read_text(encoding="utf-8"))
        c1 = fake.add_comment(1, "carol", "/vote 2", "2026-12-31T09:00:00+08:00", 301)
        report = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c1), "2026-12-31T09:00:01+08:00")
        self.assertTrue(report["ledger_written"])
        self.assertTrue(report["snapshot_written"])
        self.assertTrue(report["pages_dispatched"])
        paths = [p for p, _ in fake.puts()]
        self.assertEqual(len(paths), 2)
        self.assertTrue(any(p.endswith("/contents/data/ledger.json") for p in paths))
        self.assertTrue(any(p.endswith("/contents/data/snapshot.json") for p in paths))
        # 提交信息带 [skip ci]
        for _, body in fake.puts():
            self.assertIn("[skip ci]", body["message"])
            self.assertEqual(body["message"].count("[skip ci]"), 1)
        # 写入的 ledger.json 结构完整、带真实数据
        ledger = json.loads(fake.files["data/ledger.json"][0])
        self.assertEqual(ledger["proposals"][0]["votes_all_time"], 2)
        self.assertEqual(ledger["proposals"][0]["voters"], {"carol": {"12": 2}})
        snap = json.loads(fake.files["data/snapshot.json"][0])
        self.assertEqual(snap["proposals"][0]["votes"], 2)
        self.assertEqual(snap["proposals"][0]["issue_number"], 1)
        # Pages 被 workflow_dispatch 触发一次，ref=main
        self.assertEqual(fake.dispatches(), [{"ref": "main"}])
        self.assertTrue(any(m == "POST" and p.endswith("/actions/workflows/pages.yml/dispatches") for m, p, _ in fake.calls))

    def test_replay_same_event_is_idempotent_no_put_no_dispatch(self):
        fake = FakeGitHub([make_issue(1, "提案：A 提案")])
        c1 = fake.add_comment(1, "carol", "/vote 2", "2026-12-31T09:00:00+08:00", 311)
        first = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c1), "2026-12-31T09:00:01+08:00")
        self.assertTrue(first["ledger_written"])
        puts_after_first = len(fake.puts())
        dispatches_after_first = len(fake.dispatches())
        second = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c1), "2026-12-31T09:05:00+08:00")
        self.assertEqual((second["ledger_written"], second["snapshot_written"], second["pages_dispatched"]), (False, False, False))
        self.assertEqual(len(fake.puts()), puts_after_first)
        self.assertEqual(len(fake.dispatches()), dispatches_after_first)
        self.assertNotIn("更新算力券账本", json.dumps([b for _, b in fake.puts()][puts_after_first:], ensure_ascii=False))

    def test_non_command_comment_writes_nothing_and_dispatches_nothing(self):
        fake = FakeGitHub([make_issue(1, "提案：A 提案")])
        c1 = fake.add_comment(1, "dave", "这个点子不错！", "2026-12-31T09:00:00+08:00", 321)
        report = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c1), "2026-12-31T09:00:01+08:00")
        # 普通留言不记账；首次同步会初始化数据文件一次，之后不再变
        self.assertEqual(len(fake.dispatches()), 1 if (report["ledger_written"] or report["snapshot_written"]) else 0)
        c2 = fake.add_comment(1, "dave", "再看看", "2026-12-31T09:01:00+08:00", 322)
        report2 = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c2), "2026-12-31T09:01:01+08:00")
        self.assertEqual((report2["ledger_written"], report2["snapshot_written"], report2["pages_dispatched"]), (False, False, False))

    def test_bot_comment_and_unlabeled_issue_are_ignored(self):
        fake = FakeGitHub([make_issue(1, "提案：A 提案"), make_issue(7, "规则建议", labels=["规则建议"])])
        bot_c = {"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": "回执", "created_at": NOW}
        r = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], bot_c), NOW)
        self.assertIn("skipped", r)
        c = fake.add_comment(7, "alice", "/vote 2", NOW, 33)
        r2 = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[7], c), NOW)
        self.assertIn("skipped", r2)
        self.assertEqual(fake.puts(), [])
        self.assertEqual(fake.dispatches(), [])

    def test_contents_put_sha_conflict_retries_with_fresh_sha(self):
        # 并发写：第一次 PUT 409（sha 冲突）→ 重新 GET 拿新 sha → 第二次成功
        fake = FakeGitHub()
        fake.seed_file("data/ledger.json", "old\n")
        fake.fail_put_once_with = 409
        msg = "chore(data): 更新 [skip ci]"
        ok = U.write_repo_file(fake, REPO, "data/ledger.json", "new\n", msg)
        self.assertTrue(ok)
        self.assertEqual(fake.files["data/ledger.json"][0], "new\n")
        put_calls = [b for (m, p, b) in fake.calls if m == "PUT" and "/contents/" in p]
        self.assertEqual(len(put_calls), 2)
        self.assertNotEqual(put_calls[0]["sha"], put_calls[1]["sha"])  # 第二次用了重新读取到的新 sha

    def test_dispatch_failure_is_non_fatal(self):
        class Boom(FakeGitHub):
            def request(self, method, path, body=None):
                if method == "POST" and path.endswith("/dispatches"):
                    raise U.ApiError(422, "unprocessable", path)
                return super().request(method, path, body)
        fake = Boom([make_issue(1, "提案：A 提案")])
        c = fake.add_comment(1, "erin", "/vote 1", "2026-12-31T09:00:00+08:00", 401)
        report = U.process_comment_event(fake, REPO, CFG, event_for(fake.issues[1], c), "2026-12-31T09:00:01+08:00")
        self.assertTrue(report["ledger_written"])
        self.assertFalse(report["pages_dispatched"])  # 失败只告警，不影响记账

    def test_schedule_event_path_via_main_env(self):
        # 走 main() 的 env 分支（schedule / workflow_dispatch）：不传 event，也走全量同步 + 写 data/
        fake = FakeGitHub([make_issue(1, "提案：A 提案")])
        c = fake.add_comment(1, "frank", "/vote 3", "2026-12-31T09:00:00+08:00", 501)
        orig_client = U.GitHub
        U.GitHub = lambda token, repo, **kw: fake  # type: ignore[assignment]
        self.addCleanup(lambda: setattr(U, "GitHub", orig_client))
        import os
        env = {"GITHUB_TOKEN": "fake", "GITHUB_REPOSITORY": REPO, "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_EVENT_PATH": ""}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out_buf:
                rc = U.main([])
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(rc, 0)
        summary = json.loads(out_buf.getvalue().strip().splitlines()[-1])
        self.assertEqual(summary["issues"], [1])
        self.assertTrue(summary["ledger_written"])
        self.assertTrue(summary["pages_dispatched"])
        ledger = json.loads(fake.files["data/ledger.json"][0])
        self.assertEqual(ledger["proposals"][0]["votes_all_time"], 3)
        self.assertEqual(len(fake.dispatches()), 1)

    def test_issue_comment_event_path_via_main_env(self):
        # 走 main() 的 issue_comment 分支（读 GITHUB_EVENT_PATH），验证事件路径同样写 data/ 并 dispatch
        fake = FakeGitHub([make_issue(1, "提案：A 提案")])
        c = fake.add_comment(1, "grace", "/vote 2", "2026-12-31T09:00:00+08:00", 601)
        ev = event_for(fake.issues[1], c)
        import tempfile, os
        orig_client = U.GitHub
        U.GitHub = lambda token, repo, **kw: fake  # type: ignore[assignment]
        self.addCleanup(lambda: setattr(U, "GitHub", orig_client))
        with tempfile.TemporaryDirectory() as td:
            ev_path = Path(td) / "event.json"
            ev_path.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
            env = {"GITHUB_TOKEN": "fake", "GITHUB_REPOSITORY": REPO, "GITHUB_EVENT_NAME": "issue_comment", "GITHUB_EVENT_PATH": str(ev_path)}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                with contextlib.redirect_stdout(io.StringIO()) as out_buf:
                    rc = U.main([])
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        self.assertEqual(rc, 0)
        summary = json.loads(out_buf.getvalue().strip().splitlines()[-1])
        self.assertEqual(summary["issues"], [1])
        self.assertTrue(summary["snapshot_written"])
        ledger = json.loads(fake.files["data/ledger.json"][0])
        self.assertEqual(ledger["proposals"][0]["votes_all_time"], 2)
        self.assertTrue(fake.dispatches())
        self.assertIn("**2 / 50**", fake.issues[1]["body"])


class TestKeyedLedgerInSnapshot(unittest.TestCase):
    def test_snapshot_carries_effective_votes_and_claim_detail(self):
        raw = json.loads((FIXTURES / "comments.json").read_text(encoding="utf-8"))
        ledger = V.Ledger.from_issues(CFG, raw["issues"], raw["now"])
        ledger.apply_expiry(raw["now"])
        issues = {int(i["number"]): {"number": i["number"], "title": i["title"], "html_url": i["html_url"],
                                     "user": i.get("user", ""), "body": i.get("body", ""), "labels": i["labels"],
                                     "comments": i["comments"]} for i in raw["issues"]}
        snap = U.build_snapshot(CFG, ledger, issues, raw["now"], [])
        p14 = next(p for p in snap["proposals"] if p["issue_number"] == 14)
        self.assertEqual(p14["claim"]["director"], "sam-p14")
        self.assertTrue(p14["claim"]["confirmed"])
        self.assertTrue(p14["claim"]["confirmed_at"])
        self.assertIn("status", p14["claim"])
        p15 = next(p for p in snap["proposals"] if p["issue_number"] == 15)
        self.assertEqual(p15["votes"], 50)
        self.assertEqual(p15["status"], V.STATUS_CLAIMED)  # 人工状态不自动改


if __name__ == "__main__":
    unittest.main()
