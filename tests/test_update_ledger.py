"""运行入口测试：fixture 模拟流程、GitHub API 重试/幂等（monkeypatch 标准库 urllib，不联网
——urlopen 被替换成假响应，不会有任何真实请求）。"""
from __future__ import annotations

import base64
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, FIXTURES, ROOT  # noqa: E402

from scripts import update_ledger as U  # noqa: E402


class TestFixtureFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = FIXTURES / "comments.json"
        cls.now = json.loads(cls.fx.read_text(encoding="utf-8"))["now"]
        cls.report = U.run_fixture(cls.fx, CFG, now_override=cls.now, verbose=False)
        cls.by_num = {it["number"]: it for it in cls.report["issues"]}

    def test_fixture_has_seven_comment_scenarios(self):
        # #12: 满 50 券 → 冲刺开机；非法参数与注入不记账
        it = self.by_num[12]
        self.assertEqual(it["votes_season"], 54)
        self.assertEqual(it["label_changes"], {"add": ["状态:冲刺开机"], "remove": ["状态:征集中"]})
        self.assertIn("状态:冲刺开机", it["labels_after"])
        rejected = [r for r in it["receipts"] if r["status"] == "rejected"]
        self.assertEqual(len(rejected), 5)
        # 「投票吧，感觉不错」「/vote 2 && rm -rf /」等普通留言/注入评论不产生任何记账回执
        recorded_ids = {r["comment_id"] for r in it["receipts"]}
        # 1024=「投票吧，感觉不错」、1025=纯文字注入 都不是指令；1026=「/vote 2 && rm -rf /」被拒绝
        for cid in (1024, 1025):
            self.assertNotIn(cid, recorded_ids)
        # 1026 =「/vote 2 && rm -rf /」：按固定指令只读开头的「/vote 2」，后面的 shell 字样只当普通文字丢弃
        self.assertIn(1026, recorded_ids)
        self.assertEqual(it["voters"]["eve-p12"], {"12": 2})
        self.assertEqual(sum(r["counted"] for r in it["receipts"]), it["votes_all_time"])
        self.assertNotIn("pwned", it["stats_block"])  # 注入文本不会出现在自动写回的统计区
        self.assertNotIn("rm -rf", it["stats_block"])

    def test_duplicate_comment_not_double_counted(self):
        it = self.by_num[12]
        ids = [r["comment_id"] for r in it["receipts"]]
        self.assertEqual(ids.count(1001), 1)  # fixture 里 #1001 出现两次，只处理一次
        self.assertEqual(it["votes_all_time"], 54)

    def test_cap_and_expiry_and_takeover(self):
        it = self.by_num[13]
        voters = it["voters"]
        # alice 先投满 20 张 → 撤回本季全部 20 张 → 再投 2 张（撤回后累计清零，重新计）
        self.assertEqual(voters["alice-p13"], {"12": 2})
        self.assertEqual(sum(voters["bob-p13"].values()), 20)  # 7 天 × 3 = 21 张只入 20
        self.assertEqual(it["votes_season"], 22)  # 20 + 20 - 撤回 20 + 再投 2
        # will 7 天到期 → zoe 接管
        self.assertEqual(it["claim"]["director"], "zoe-p13")
        self.assertEqual(it["claim"]["status"], "active")
        self.assertIn("导演认领中", it["labels_after"])
        msgs = {r["comment_id"]: r for r in it["receipts"]}
        self.assertEqual(msgs[1042]["counted"], 2)   # alice 第 7 条 /vote 3 只记 2
        self.assertEqual(msgs[1042]["status"], "ok")
        self.assertEqual(msgs[1043]["counted"], 2)   # bob 同上
        self.assertEqual(msgs[1046]["status"], "ok")  # alice 撤回 20 张
        self.assertEqual(msgs[1047]["counted"], 2)   # 撤回后再投 2 张
        self.assertEqual(msgs[1045]["status"], "rejected")  # xena 在 will 锁定期内认领被拒
        self.assertEqual(msgs[1046]["status"], "ok")  # alice 撤回
        self.assertEqual(msgs[1048]["status"], "ok")  # zoe 接管成功

    def test_confirm_moves_to_claimed(self):
        it = self.by_num[14]
        self.assertIn("状态:已认领", it["labels_after"])
        self.assertEqual(it["claim"]["director"], "sam-p14")
        self.assertTrue(it["claim"]["confirmed"])
        self.assertNotIn("状态:冲刺开机", it["labels_after"])
        # R2-N3b：确认后不再与「导演认领中」并存
        self.assertNotIn("导演认领中", it["labels_after"])
        self.assertEqual(it["labels_after"], ["提案", "状态:已认领"])

    def test_claimed_issue_with_50_votes_not_auto_changed(self):
        it = self.by_num[15]
        self.assertEqual(it["votes_season"], 50)
        self.assertEqual(it["labels_before"], ["提案", "状态:已认领"])
        self.assertEqual(it["labels_after"], ["提案", "状态:已认领"])
        self.assertEqual(it["label_changes"], {"add": [], "remove": []})

    def test_dormant_claim_expired_and_released(self):
        it = self.by_num[16]
        self.assertEqual(it["claim"]["status"], "expired")
        self.assertEqual(it["labels_after"], ["提案", "状态:休眠"])  # 休眠保持；认领标签不挂
        self.assertEqual([e["director"] for e in self.report["expired"]], ["tina-p16"])

    def test_snapshot_shape(self):
        snap = self.report["snapshot"]
        self.assertEqual(snap["threshold"], CFG.threshold)
        self.assertEqual(snap["monthly_slots"], CFG.monthly_slots)
        self.assertEqual(len(snap["proposals"]), 5)
        p12 = next(p for p in snap["proposals"] if p["issue_number"] == 12)
        self.assertEqual(p12["votes"], 54)
        self.assertEqual(p12["status"], "状态:冲刺开机")
        self.assertEqual(p12["slug"], "001-fixture")

    def test_dry_run_cli_does_not_network(self):
        import subprocess
        import os
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
        env["PYTHONUTF8"] = "1"
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "update_ledger.py"), "--dry-run", "--fixture", str(self.fx)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Issue #12", r.stdout)
        self.assertIn("状态:冲刺开机", r.stdout)
        self.assertIn("到期释放", r.stdout)


class _FakeResp:
    def __init__(self, payload, headers=None):
        self._raw = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.headers = headers or {}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestGitHubClientNoNetwork(unittest.TestCase):
    """用假 urlopen 替换 urllib.request.urlopen：验证 403 重试、退避与请求构造；零真实网络。"""

    def _client(self, responses):
        self.sleeps = []
        client = U.GitHub("fake-token", "AIzenHi/open-director", sleep=self.sleeps.append)
        calls = []
        seq = list(responses)

        def fake_urlopen(req, timeout=30):
            calls.append(req)
            item = seq.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        client._opener = fake_urlopen  # 测试注入点
        return client, calls

    def _with_fake(self, responses):
        orig = U.urllib.request.urlopen
        client, calls = self._client(responses)
        fake = client._opener
        U.urllib.request.urlopen = fake  # type: ignore[assignment]
        self.addCleanup(lambda: setattr(U.urllib.request, "urlopen", orig))
        return client, calls

    def test_retries_403_rate_limit_then_succeeds(self):
        # 每次重试都要给一个新的 HTTPError（响应体只能读一次）
        def rate_limited():
            return urllib.error.HTTPError("https://api.github.com/x", 403, "rate limit exceeded", {},
                                          io.BytesIO(b'{"message":"API rate limit exceeded"}'))
        client, calls = self._with_fake([rate_limited(), rate_limited(), _FakeResp({"ok": True})])
        out = client.request("GET", "/repos/AIzenHi/open-director/issues/12")
        self.assertEqual(out, {"ok": True})
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].get_header("Authorization"), "Bearer fake-token")
        self.assertEqual(calls[0].get_method(), "GET")

    def test_non_rate_limit_403_fails_fast_without_many_retries(self):
        def forbidden():
            return urllib.error.HTTPError("https://api.github.com/x", 403, "Forbidden", {},
                                          io.BytesIO(b'{"message":"Resource not accessible by integration"}'))
        client, calls = self._with_fake([forbidden() for _ in range(5)])
        with self.assertRaises(U.ApiError) as ctx:
            client.request("POST", "/repos/AIzenHi/open-director/issues/12/labels", {"labels": ["x"]})
        self.assertEqual(ctx.exception.status, 403)
        self.assertLessEqual(len(calls), 2)  # 非限流 403 只重试一次就放弃

    def test_retries_5xx_and_429(self):
        e429 = urllib.error.HTTPError("https://api.github.com/x", 429, "Too Many Requests", {"Retry-After": "0"}, io.BytesIO(b""))
        e502 = urllib.error.HTTPError("https://api.github.com/x", 502, "Bad Gateway", {}, io.BytesIO(b""))
        client, calls = self._with_fake([e429, e502, _FakeResp([{"id": 1}])])
        self.assertEqual(client.request("GET", "/x"), [{"id": 1}])
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.sleeps[0], 0.0)       # 429 带 Retry-After: 0 → 按头等待
        self.assertEqual(self.sleeps[1], 3)         # 502 第二次尝试 → 2**1+1

    def test_post_body_is_json_utf8(self):
        client, calls = self._with_fake([_FakeResp({"id": 5})])
        client.request("POST", "/repos/AIzenHi/open-director/issues/12/comments", {"body": "已记 2 张"})
        sent = json.loads(calls[0].data.decode("utf-8"))
        self.assertEqual(sent, {"body": "已记 2 张"})
        self.assertIn("application/json", calls[0].get_header("Content-type"))


class TestIdempotentWrites(unittest.TestCase):
    class _FakeGH:
        def __init__(self, existing_body=None, existing_sha=None):
            self.existing_body = existing_body
            self.existing_sha = existing_sha
            self.writes = []

        def request(self, method, path, body=None):
            if method == "GET":
                if self.existing_body is None:
                    raise U.ApiError(404, "not found", path)
                return {"content": base64.b64encode(self.existing_body.encode("utf-8")).decode("ascii"), "sha": self.existing_sha or "sha1"}
            self.writes.append((method, path, body))
            return {"content": {}, "commit": {}}

    def test_write_repo_file_skips_when_unchanged(self):
        gh = self._FakeGH(existing_body="same\n")
        changed = U.write_repo_file(gh, "AIzenHi/open-director", "data/ledger.json", "same\n", "msg [skip ci]")
        self.assertFalse(changed)
        self.assertEqual(gh.writes, [])

    def test_write_repo_file_includes_sha_when_updating(self):
        gh = self._FakeGH(existing_body="old\n", existing_sha="abc123")
        changed = U.write_repo_file(gh, "AIzenHi/open-director", "data/ledger.json", "new\n", "chore(data): update [skip ci]")
        self.assertTrue(changed)
        self.assertEqual(len(gh.writes), 1)
        method, path, body = gh.writes[0]
        self.assertEqual(method, "PUT")
        self.assertEqual(body["sha"], "abc123")
        self.assertEqual(base64.b64decode(body["content"]).decode("utf-8"), "new\n")
        self.assertIn("[skip ci]", body["message"])

    def test_reply_marker_dedupes(self):
        marker = U.reply_marker(4242)
        bot_comments = [{"body": f"已处理\n\n{marker}\n<!-- ... -->", "user": {"login": "github-actions[bot]", "type": "Bot"}}]
        self.assertTrue(U.already_replied(bot_comments, marker))
        self.assertFalse(U.already_replied([], marker))
        self.assertTrue(U.is_bot_comment(bot_comments[0]))
        self.assertFalse(U.is_bot_comment({"author": "alice", "body": "x", "created_at": "2026-12-31T09:00:00+08:00", "id": 1}))

    def test_normalize_github_objects(self):
        issue = {"number": 7, "title": "提案：测试", "html_url": "https://github.com/AIzenHi/open-director/issues/7",
                 "user": {"login": "alice"}, "body": "<!-- slug: 001-x -->\n正文", "labels": [{"name": "提案"}], "comments": 2}
        comments = [
            {"id": 1, "user": {"login": "alice"}, "body": "/vote 2", "created_at": "2026-12-31T09:00:00+08:00", "html_url": "https://github.com/#1"},
            {"id": 2, "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": "回执", "created_at": "2026-12-31T09:00:01+08:00"},
        ]
        n = U.normalize_issue(issue, comments)
        self.assertEqual(n["labels"], ["提案"])
        self.assertEqual(len(n["comments"]), 1)  # 机器人评论被过滤
        self.assertEqual(n["comments"][0]["author"], "alice")
        self.assertEqual(U.extract_slug(issue["body"]), "001-x")

    def test_excerpt_strips_html_comments_and_markdown(self):
        out = U._excerpt("<!-- slug: 001-x -->\n# 标题\n**粗体** [链接](https://x) `code`\n更多")
        self.assertNotIn("<!--", out)
        self.assertNotIn("slug", out)
        self.assertIn("标题", out)


if __name__ == "__main__":
    unittest.main()
