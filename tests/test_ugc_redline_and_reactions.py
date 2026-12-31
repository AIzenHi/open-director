"""R2-B1 / R2-B2 端到端回归：UGC 红线隔离 + reaction 收敛到触发评论（全部假 client，不联网）。

覆盖：
- R2-B1：社区提案标题/摘要含公开红线禁词 → 不写进 data/snapshot.json / data/ledger.json 公开文本、
  不进展厅卡片/冲刺区、挂「红线待改」并给提案人一次去重提醒（不回显禁词）；把机器人写出的
  data/ 与 build_site 产物放进临时仓库跑 check_public_redlines.py 必须 exit=0；改干净后
  （issues.edited 事件）自动摘标签并恢复进展厅。
- R2-B2：预置 200 条历史 ok 投票 + 1 条触发评论 → 一次评论事件里 POST /reactions ≤ 1 且只对
  触发评论；cron（collect_state + sync_all，trigger=None）reaction POST == 0；写盘与 dispatch 正常。
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, ROOT  # noqa: E402
from test_update_ledger_e2e import FakeGitHub, REPO, event_for, make_issue  # noqa: E402

from scripts import check_public_redlines as R  # noqa: E402
from scripts import update_ledger as U  # noqa: E402
from scripts import votes as V  # noqa: E402

NOW = "2026-12-31T12:00:00+08:00"
# 测试用的禁词样例（不直接写明文：从扫描器自己的常量里取，避免本文件被全仓扫描命中）
BAD_WORKPLACE = R.IDENTITY_WORDS[5]   # 某身份标签（常见日常用词）
BAD_ROLE = R.IDENTITY_WORDS[1]        # 某身份标签
# R3-B1：命中隐私正则的 GitHub 登录名样例（从扫描器自己的隐私正则里推导，测试文件不写明文）
def _derive_flagged_login() -> str:
    for _label, _pat in R.PRIVACY_PATTERNS:
        if not _label.endswith("账号"):
            continue
        m = re.search(r"[A-Za-z0-9]{6,}", _pat.replace("\\b", ""))
        if m and "admin" not in m.group(0).lower():  # 取非本机账号名的那条
            return m.group(0)
    raise AssertionError("没有可用的隐私账号样例")


FLAGGED_LOGIN = _derive_flagged_login()


def _expected_alias(login: str) -> str:
    return "user-" + hashlib.sha1(login.encode("utf-8")).hexdigest()[:8]


def _event(issue: dict, comment: dict | None, kind: str = "issue_comment", action: str = "created", sender: str = "bob") -> dict:
    if kind == "issue_comment":
        return {"action": action, "issue": json.loads(json.dumps(issue)), "comment": json.loads(json.dumps(comment)),
                "sender": {"login": sender, "type": "User"}}
    return {"action": action, "issue": json.loads(json.dumps(issue)), "sender": {"login": sender, "type": "User"}}


class RedlineFakeGitHub(FakeGitHub):
    """在 FakeGitHub 上补两个能力：PATCH 后模拟机器人自己触发的 issues.edited 事件记录、reactions 计数。"""

    def reaction_posts(self) -> list[str]:
        return [p for (m, p, _b) in self.calls if m == "POST" and p.endswith("/reactions")]

    def posted_bodies(self) -> list[str]:
        return [b["body"] for (m, p, b) in self.calls if m == "POST" and p.endswith("/comments") and isinstance(b, dict)]


def _community_issue(number: int = 50, title: str = "提案：雨夜早餐摊", body: str | None = None, labels=("提案", "状态:征集中")) -> dict:
    if body is None:
        body = ("<!-- slug: issue-50 -->\n### 一句话钩子\n"
                f"{BAD_WORKPLACE}门口的早餐摊，每天凌晨三点亮灯，照亮晚归的人。\n\n"
                "### 故事梗概\n一个关于早餐摊和夜归人的温柔故事，主角是退休的{BAD_ROLE}。\n")
    return make_issue(number, title, body, labels=list(labels))


def _clean_body() -> str:
    return ("<!-- slug: issue-50 -->\n### 一句话钩子\n雨夜早餐摊，每天凌晨三点亮灯，照亮晚归的人。\n\n"
            "### 故事梗概\n一个关于早餐摊和夜归人的温柔故事。\n")


def _write_workspace(tmp: Path, fake: RedlineFakeGitHub, env_extra: dict | None = None) -> Path:
    """把仓库复制到 tmp（不带 .git / _site），再写入 bot 产出的 data/ 与 build_site 产物。"""
    dst = tmp / "repo"
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("README.md", "GOVERNANCE.md", "AGENTS.md", "LICENSE", "LICENSE-CC-BY-4.0.md", "config.json"):
        shutil.copy2(ROOT / name, dst / name)
    for d in ("scripts", "tests", "proposals", "docs", ".github"):
        shutil.copytree(ROOT / d, dst / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (dst / "data").mkdir(exist_ok=True)
    for rel, (content, _sha) in fake.files.items():
        p = dst / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
    for name in ("releases.json", "contributors.json"):
        if not (dst / "data" / name).exists():
            shutil.copy2(ROOT / "data" / name, dst / "data" / name)
    return dst


class TestR2B1RedlineQuarantine(unittest.TestCase):
    def _setup(self):
        fake = RedlineFakeGitHub([_community_issue()])
        c = fake.add_comment(50, "bob", "/vote 2", "2026-12-31T09:00:00+08:00", 9001)
        report = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[50], c), "2026-12-31T09:00:05+08:00")
        return fake, c, report

    def test_quarantined_proposal_not_in_snapshot_or_ledger_public_text(self):
        fake, c, report = self._setup()
        self.assertEqual(report["quarantined"], [50])
        self.assertEqual(len(fake.files["data/snapshot.json"][0]) > 0, True)
        # 写出的两个数据文件里都不出现禁词（逐字子串）
        snap_text = fake.files["data/snapshot.json"][0]
        ledger_text = fake.files["data/ledger.json"][0]
        for bad in (BAD_WORKPLACE, BAD_ROLE):
            self.assertNotIn(bad, snap_text)
            self.assertNotIn(bad, ledger_text)
        self.assertEqual(R.scan_text(snap_text, "data/snapshot.json"), [])
        self.assertEqual(R.scan_text(ledger_text, "data/ledger.json"), [])
        snap = json.loads(snap_text)
        self.assertEqual(snap["proposals"], [])  # 被隔离 → 不进展厅数据
        ledger = json.loads(ledger_text)
        self.assertEqual(len(ledger["proposals"]), 1)
        self.assertIn("暂扣", ledger["proposals"][0]["title"])  # 标题是占位
        self.assertNotIn("早餐摊", ledger["proposals"][0]["title"])
        # Issue 仍正常记账（票数照记，统计区仍写回正文），只是不进公开数据
        self.assertIn("**2 / 50**", fake.issues[50]["body"])
        self.assertEqual(report["quarantined"], [50])

    def test_quarantine_tags_issue_and_notifies_author_once_without_echoing_word(self):
        fake, c, report = self._setup()
        labels = [l["name"] for l in fake.issues[50]["labels"]]
        self.assertIn(V.LABEL_REDLINE_HOLD, labels)
        self.assertIn("50", [str(x) for x in report["quarantined"]])
        bot = [x for x in fake.issues[50]["comments"] if x["user"]["type"] == "Bot"]
        self.assertEqual(len(bot), 1, "应只有一条红线提醒（投票本身是 ok，不回执）")
        msg = bot[0]["body"]
        self.assertIn("公开红线禁词", msg)
        self.assertIn("红线待改", msg)
        self.assertIn("不进展厅", msg)
        self.assertNotIn(BAD_WORKPLACE, msg)  # 提醒不回显禁词
        self.assertNotIn(BAD_ROLE, msg)
        self.assertIn("@AIzenHi", msg)  # 提醒发给提案人（Issue 作者），不是评论者
        # 再来一条评论（另一个人 /vote 1）→ 不重复发提醒（去重标记）
        c2 = fake.add_comment(50, "carol", "/vote 1", "2026-12-31T09:10:00+08:00", 9002)
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[50], c2), "2026-12-31T09:10:05+08:00")
        bot2 = [x for x in fake.issues[50]["comments"] if x["user"]["type"] == "Bot"]
        self.assertEqual(len(bot2), 1, "红线提醒只发一次（隐藏标记去重）")

    def test_workspace_scan_and_site_build_pass_with_dirty_ugc(self):
        fake, c, report = self._setup()
        self.assertTrue(report["snapshot_written"])
        with tempfile.TemporaryDirectory() as td:
            repo = _write_workspace(Path(td), fake)
            env = dict(os.environ, PYTHONUTF8="1")
            env.pop("GITHUB_TOKEN", None)
            env.pop("GH_TOKEN", None)
            b = subprocess.run([sys.executable, str(repo / "scripts" / "build_site.py"), "--out", str(repo / "_site")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(repo), env=env)
            self.assertEqual(b.returncode, 0, b.stderr)
            html_text = (repo / "_site" / "index.html").read_text(encoding="utf-8")
            # 被隔离的提案不进展厅：标题/摘要都不出现
            self.assertNotIn("雨夜早餐摊", html_text)
            self.assertNotIn("早餐摊", html_text)
            for bad in (BAD_WORKPLACE, BAD_ROLE):
                self.assertNotIn(bad, html_text)
            # 5 条种子仍在
            for title in ("雨的第七种写法", "最后一班渡轮", "失物招领处的哑巴钟", "会唱歌的旧收音机", "先别叫醒月亮"):
                self.assertIn(title, html_text)
            # 整仓红线扫描（含 data/ 与 _site/）：exit 0
            r = subprocess.run([sys.executable, str(repo / "scripts" / "check_public_redlines.py")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(repo), env=env)
            self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-1500:])
            self.assertIn("0 命中", r.stdout + r.stderr)

    def test_unvote_does_not_resurrect_dirty_excerpt(self):
        fake, c, report = self._setup()
        c2 = fake.add_comment(50, "bob", "/unvote", "2026-12-31T09:05:00+08:00", 9003)
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[50], c2), "2026-12-31T09:05:05+08:00")
        snap_text = fake.files["data/snapshot.json"][0]
        for bad in (BAD_WORKPLACE, BAD_ROLE):
            self.assertNotIn(bad, snap_text)
        self.assertEqual(json.loads(snap_text)["proposals"], [])

    def test_clean_after_edit_restores_proposal_and_removes_hold_label(self):
        # 模拟主理人/提案人把 Issue 正文改干净 → issues.edited 事件 → 自动摘标签并恢复进展厅
        fake, c, report = self._setup()
        self.assertIn(V.LABEL_REDLINE_HOLD, [l["name"] for l in fake.issues[50]["labels"]])
        fake.issues[50]["body"] = _clean_body()
        ev = _event(fake.issues[50], None, kind="issues", action="edited", sender="AIzenHi")
        r2 = U.process_event(fake, REPO, CFG, ev, "2026-12-31T10:00:00+08:00")
        self.assertEqual(r2["quarantined"], [])
        labels = [l["name"] for l in fake.issues[50]["labels"]]
        self.assertNotIn(V.LABEL_REDLINE_HOLD, labels)
        snap = json.loads(fake.files["data/snapshot.json"][0])
        titles = [p["title"] for p in snap["proposals"]]
        self.assertIn("提案：雨夜早餐摊", titles)
        p50 = next(p for p in snap["proposals"] if p["issue_number"] == 50)
        self.assertEqual(p50["votes"], 2)
        self.assertIn("早餐摊", p50["excerpt"])
        self.assertNotIn(BAD_WORKPLACE, json.dumps(snap, ensure_ascii=False))
        self.assertEqual(R.scan_text(fake.files["data/snapshot.json"][0], "data/snapshot.json"), [])
        self.assertEqual(R.scan_text(fake.files["data/ledger.json"][0], "data/ledger.json"), [])
        # 展厅里出现恢复后的社区提案，进卡片
        with tempfile.TemporaryDirectory() as td:
            repo = _write_workspace(Path(td), fake)
            env = dict(os.environ, PYTHONUTF8="1")
            b = subprocess.run([sys.executable, str(repo / "scripts" / "build_site.py"), "--out", str(repo / "_site")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(repo), env=env)
            self.assertEqual(b.returncode, 0, b.stderr)
            html_text = (repo / "_site" / "index.html").read_text(encoding="utf-8")
            self.assertIn('data-id="issue-50"', html_text)
            self.assertIn("雨夜早餐摊", html_text)
            scan = subprocess.run([sys.executable, str(repo / "scripts" / "check_public_redlines.py")],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(repo), env=env)
            self.assertEqual(scan.returncode, 0, (scan.stdout + scan.stderr)[-800:])

    def test_title_redline_alone_is_also_quarantined(self):
        # 正文干净但标题含禁词 → 同样隔离（标题会写进 snapshot）
        fake = RedlineFakeGitHub([_community_issue(51, title=f"提案：{BAD_ROLE}的雨夜", body=_clean_body())])
        c = fake.add_comment(51, "bob", "/vote 2", "2026-12-31T09:00:00+08:00", 9010)
        report = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[51], c), "2026-12-31T09:00:05+08:00")
        self.assertEqual(report["quarantined"], [51])
        for path in ("data/snapshot.json", "data/ledger.json"):
            self.assertNotIn(BAD_ROLE, fake.files[path][0])
        self.assertEqual(R.scan_text(fake.files["data/snapshot.json"][0], "data/snapshot.json"), [])

    def test_bot_sender_events_are_ignored_no_self_loop(self):
        # 机器人自己的 PATCH/加标签会回一个 issues.edited/labeled（sender=github-actions[bot]）→ 直接跳过，零请求
        fake = RedlineFakeGitHub([_community_issue()])
        before = len(fake.calls)
        bot_ev = {"action": "edited", "issue": fake.issues[50], "sender": {"login": "github-actions[bot]", "type": "Bot"}}
        r = U.process_event(fake, REPO, CFG, bot_ev, NOW)
        self.assertIn("skipped", r)
        self.assertEqual(len(fake.calls), before, "机器人事件应直接跳过，不发任何请求")
        r2 = U.process_comment_event(fake, REPO, CFG, {"issue": fake.issues[50], "comment": {"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": "x", "created_at": NOW},
                                                       "sender": {"login": "github-actions[bot]", "type": "Bot"}}, NOW)
        self.assertIn("skipped", r2)
        self.assertEqual(len(fake.calls), before)

    def test_issue_event_without_proposal_label_is_ignored(self):
        fake = RedlineFakeGitHub([make_issue(77, "规则建议：x", "正文", labels=["规则建议"])])
        r = U.process_event(fake, REPO, CFG, _event(fake.issues[77], None, kind="issues", action="edited", sender="AIzenHi"), NOW)
        self.assertIn("skipped", r)
        self.assertEqual(fake.puts(), [])

    def test_build_site_defense_in_depth_blocks_dirty_snapshot_entry(self):
        # 有人手工往 snapshot.json 里塞了带禁词的社区条目（绕过机器人）→ build_site 再扫一遍也不渲染
        with tempfile.TemporaryDirectory() as td:
            snap = {
                "generated_at": "2026-12-31T12:00:00+08:00", "threshold": 50, "monthly_slots": 2,
                "season": {"label": "S13", "days_until_end": 4},
                "proposals": [
                    {"slug": "issue-98", "issue_number": 98, "issue_url": "https://github.com/AIzenHi/open-director/issues/98",
                     "title": "提案：干净的社区提案", "excerpt": "一个干净的摘要，写雨夜书店。", "votes": 66, "voters": 9,
                     "labels": ["提案", "状态:冲刺开机"], "status": "状态:冲刺开机", "claim": None},
                    {"slug": "issue-99", "issue_number": 99, "issue_url": "https://github.com/AIzenHi/open-director/issues/99",
                     "title": f"提案：{BAD_WORKPLACE}的故事", "excerpt": f"摘要里也有{BAD_ROLE}。", "votes": 88, "voters": 9,
                     "labels": ["提案", "状态:冲刺开机"], "status": "状态:冲刺开机", "claim": None},
                ],
            }
            sp = Path(td) / "snap.json"
            sp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            out = Path(td) / "_site"
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_site.py"), "--out", str(out), "--snapshot", str(sp)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
            self.assertEqual(r.returncode, 0, r.stderr)
            html_text = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn("干净的社区提案", html_text)
        self.assertNotIn(f"{BAD_WORKPLACE}的故事", html_text)
        self.assertNotIn(BAD_WORKPLACE, html_text)
        self.assertNotIn(BAD_ROLE, html_text)
        self.assertEqual(R.scan_text(html_text, "_site/index.html"), [])
        self.assertIn("红线拦截 1 条", r.stdout)
        # 被拦截的 issue-99 不进冲刺区，干净且满额的 issue-98 进冲刺区
        self.assertIn('class="sprint-card" data-id="issue-98"', html_text)
        self.assertNotIn('class="sprint-card" data-id="issue-99"', html_text)

    def test_contributor_entries_with_redline_are_dropped(self):
        # 共创者 / 已上映清单里手工写入的禁词也会被过滤（不进 snapshot）
        fake = RedlineFakeGitHub([make_issue(1, "提案：干净提案", "<!-- slug: 001-x -->\n正文", labels=["提案", "状态:征集中"])])
        table = {"001-x": [f"{BAD_WORKPLACE}user", "clean-user"]}
        ledger = V.Ledger.from_issues(CFG, [{"number": 1, "title": "提案：干净提案", "html_url": "https://github.com/AIzenHi/open-director/issues/1", "labels": ["提案", "状态:征集中"], "comments": []}], NOW)
        snap = U.build_snapshot(CFG, ledger, {1: {"number": 1, "body": "<!-- slug: 001-x -->\n正文", "title": "提案：干净提案", "html_url": "https://github.com/AIzenHi/open-director/issues/1", "labels": ["提案", "状态:征集中"], "user": "x"}}, NOW, [], contributors=table)
        self.assertEqual(snap["proposals"][0]["contributors"], ["clean-user"])


class TestR2B2ReactionBudget(unittest.TestCase):
    """预置 200 条历史 ok 投票（5 提案 × 40 人）：评论事件 reaction ≤1（只对触发评论），cron 0 次。"""

    N_ISSUES = 5
    PER_ISSUE = 40
    BASE_CID = 100000

    def _seed(self) -> RedlineFakeGitHub:
        issues = [make_issue(i + 1, f"提案：历史投票提案{i + 1}", f"<!-- slug: 00{i + 1}-hist -->\n正文 {i + 1}") for i in range(self.N_ISSUES)]
        fake = RedlineFakeGitHub(issues)
        cid = self.BASE_CID
        # 200 条历史 ok 票：40 个不同用户，每人某天在 5 个提案里各投 1 张（每天 3 张余额，投 5 张不够 →
        # 每人只投 1 张/天：每天 8 人 × 1 张 = 8 条，分布在 S13 的 5 天（12-27..12-31）× 每天 8 人 = 40 人 → 200？）
        # 简化：5 天 × 每天 5 提案 × 8 位不同用户各投 1 张（不同用户，额度互不影响）= 200 条 ok。
        days = ["2026-12-27", "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"]
        for di, d in enumerate(days):
            for i in range(self.N_ISSUES):
                for k in range(self.PER_ISSUE // len(days)):
                    cid += 1
                    fake.add_comment(i + 1, f"hist{di}_{i}_{k}", "/vote 1", f"{d}T09:{k:02d}:00+08:00", cid)
        return fake

    def test_seed_sanity_200_ok_votes(self):
        fake = self._seed()
        total = sum(len(i["comments"]) for i in fake.issues.values())
        self.assertEqual(total, 200)
        state = U.collect_state(fake, REPO, CFG, "2026-12-31T08:00:00+08:00")
        ok_votes = [r for st in state["ledger"].proposals.values() for r in st.receipts if r.kind == "vote" and r.status == "ok"]
        self.assertEqual(len(ok_votes), 200)

    def test_comment_event_posts_at_most_one_reaction_and_only_for_trigger(self):
        fake = self._seed()
        # 先跑一次 cron 让 Issue 统计区/标签处于稳态（模拟线上已运行一段时间）
        cron = U.process_event(fake, REPO, CFG, None, "2026-12-31T08:00:00+08:00")
        self.assertEqual(len(fake.reaction_posts()), 0, "cron 预热不应发任何 reaction")
        self.assertTrue(cron["snapshot_written"])
        fake.calls.clear()

        # 触发评论：新用户 newbie 在 Issue #3 投 1 张
        c = fake.add_comment(3, "newbie", "/vote 1", "2026-12-31T09:00:00+08:00", 999001)
        report = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[3], c), "2026-12-31T09:00:05+08:00")
        reactions = fake.reaction_posts()
        self.assertEqual(len(reactions), 1, f"一次评论事件只应发 1 次 reaction（历史 200 票不重发），实际 {len(reactions)}：{reactions[:5]}")
        self.assertEqual(reactions[0], f"/repos/{REPO}/issues/comments/999001/reactions")
        self.assertTrue(report["ledger_written"] or report["snapshot_written"])
        self.assertTrue(report["pages_dispatched"])
        # 总请求数很小（<= 40：拉取 5 个 issue + 评论列表 + 几次写 + 1 reaction），不是 200+
        self.assertLess(len(fake.calls), 40, f"请求数异常：{len(fake.calls)}")
        # 票数已进快照
        snap = json.loads(fake.files["data/snapshot.json"][0])
        p3 = next(p for p in snap["proposals"] if p["issue_number"] == 3)
        self.assertEqual(p3["votes"], self.PER_ISSUE + 1)
        self.assertEqual(p3["voters"], self.PER_ISSUE + 1)  # 41 个不同投票人
        # 账本文件里有 newbie 这一票
        led = json.loads(fake.files["data/ledger.json"][0])
        p3l = next(x for x in led["proposals"] if x["number"] == 3)
        self.assertEqual(sum(p3l["voters"]["newbie"].values()), 1)  # 记了 1 张（赛季键名随日期，不断言具体数字）

    def test_cron_and_edit_and_issue_events_post_zero_reactions(self):
        fake = self._seed()
        U.process_event(fake, REPO, CFG, None, "2026-12-31T08:00:00+08:00")
        self.assertEqual(len(fake.reaction_posts()), 0)
        # 第二次 cron（内容没变）→ 不发 reaction、不写盘、不 dispatch
        r2 = U.process_event(fake, REPO, CFG, None, "2026-12-31T08:30:00+08:00")
        self.assertEqual(len(fake.reaction_posts()), 0)
        self.assertEqual((r2["ledger_written"], r2["snapshot_written"], r2["pages_dispatched"]), (False, False, False))
        # 主理人改 Issue 标题 → issues.edited：重算但不发 reaction
        fake.issues[1]["title"] = "提案：历史投票提案1（改）"
        fake.calls.clear()
        r3 = U.process_event(fake, REPO, CFG, _event(fake.issues[1], None, kind="issues", action="edited", sender="AIzenHi"), "2026-12-31T08:40:00+08:00")
        self.assertEqual(len(fake.reaction_posts()), 0)
        self.assertTrue(r3["snapshot_written"])
        self.assertTrue(r3["pages_dispatched"])
        # 编辑评论 / 删除评论事件：同样不发 reaction
        c = fake.add_comment(2, "editor", "/vote 1", "2026-12-31T09:00:00+08:00", 999002)
        fake.calls.clear()
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[2], c, action="edited", sender="editor"), "2026-12-31T09:00:05+08:00")
        self.assertEqual(len(fake.reaction_posts()), 0, "edited 事件不应发 reaction")
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[2], c, action="deleted", sender="editor"), "2026-12-31T09:00:06+08:00")
        self.assertEqual(len(fake.reaction_posts()), 0, "deleted 事件不应发 reaction")

    def test_trigger_comment_that_is_rejected_gets_no_reaction(self):
        fake = self._seed()
        U.process_event(fake, REPO, CFG, None, "2026-12-31T08:00:00+08:00")
        fake.calls.clear()
        c = fake.add_comment(1, "badguy", "/vote 9", "2026-12-31T09:00:00+08:00", 999003)
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[1], c), "2026-12-31T09:00:05+08:00")
        self.assertEqual(len(fake.reaction_posts()), 0, "被拒的投票不点 👍")

    def test_trigger_unvote_gets_one_reaction(self):
        fake = self._seed()
        U.process_event(fake, REPO, CFG, None, "2026-12-31T08:00:00+08:00")
        # hist0_0 在 2026-11-01 投的 1 张是上季（S12）票，本季撤不了 → 用今天的新票
        c1 = fake.add_comment(1, "voter", "/vote 2", "2026-12-31T09:00:00+08:00", 999010)
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[1], c1), "2026-12-31T09:00:01+08:00")
        fake.calls.clear()
        c2 = fake.add_comment(1, "voter", "/unvote", "2026-12-31T09:01:00+08:00", 999011)
        r = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[1], c2), "2026-12-31T09:01:01+08:00")
        posts = fake.reaction_posts()
        self.assertEqual(posts, [f"/repos/{REPO}/issues/comments/999011/reactions"])
        self.assertTrue(r["pages_dispatched"])

    def test_issue_edited_main_env_and_bot_sender_skip(self):
        # issues.edited（主理人改标题）走 main() 的 issues 分支：重算 + 写盘 + dispatch，不发 reaction；
        # 同样的事件若 sender 是 github-actions[bot] → 直接跳过（防自循环），零请求。
        fake = self._seed()
        U.process_event(fake, REPO, CFG, None, "2026-12-31T08:00:00+08:00")
        fake.issues[1]["title"] = "提案：历史投票提案1（主理人改名）"
        ev = _event(fake.issues[1], None, kind="issues", action="edited", sender="AIzenHi")
        orig_client = U.GitHub
        U.GitHub = lambda token, repo, **kw: fake  # type: ignore[assignment]
        self.addCleanup(lambda: setattr(U, "GitHub", orig_client))
        fake.calls.clear()
        with tempfile.TemporaryDirectory() as td:
            ev_path = Path(td) / "event.json"
            ev_path.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
            env = {"GITHUB_TOKEN": "fake", "GITHUB_REPOSITORY": REPO, "GITHUB_EVENT_NAME": "issues", "GITHUB_EVENT_PATH": str(ev_path)}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                with contextlib.redirect_stdout(io.StringIO()) as buf:
                    rc = U.main([])
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            self.assertEqual(rc, 0)
            summary = json.loads(buf.getvalue().strip().splitlines()[-1])
            self.assertTrue(summary["snapshot_written"])
            self.assertTrue(summary["pages_dispatched"])
            self.assertEqual(len(fake.reaction_posts()), 0, "issues.edited 不发 reaction")
            self.assertIn("主理人改名", fake.files["data/snapshot.json"][0])
            # 机器人自己触发的 issues.edited（sender=github-actions[bot]）：零请求
            ev["sender"] = {"login": "github-actions[bot]", "type": "Bot"}
            ev_path.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
            fake.calls.clear()
            os.environ.update(env)
            try:
                with contextlib.redirect_stdout(io.StringIO()) as buf2:
                    rc2 = U.main([])
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            self.assertEqual(rc2, 0)
            self.assertIn("skipped", buf2.getvalue())
            self.assertEqual(fake.calls, [], "机器人 sender 的 issues 事件应零请求跳过")

    def test_issue_comment_main_env_triggers_single_reaction(self):
        # 走 main() env 分支的 issue_comment 事件：同样只对触发评论发 reaction
        fake = self._seed()
        U.process_event(fake, REPO, CFG, None, "2026-12-31T08:00:00+08:00")
        c = fake.add_comment(4, "mainuser", "/vote 2", "2026-12-31T09:00:00+08:00", 999020)
        ev = _event(fake.issues[4], c)
        orig_client = U.GitHub
        U.GitHub = lambda token, repo, **kw: fake  # type: ignore[assignment]
        self.addCleanup(lambda: setattr(U, "GitHub", orig_client))
        fake.calls.clear()
        with tempfile.TemporaryDirectory() as td:
            ev_path = Path(td) / "event.json"
            ev_path.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
            env = {"GITHUB_TOKEN": "fake", "GITHUB_REPOSITORY": REPO, "GITHUB_EVENT_NAME": "issue_comment", "GITHUB_EVENT_PATH": str(ev_path)}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                with contextlib.redirect_stdout(io.StringIO()) as buf:
                    rc = U.main([])
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        self.assertEqual(rc, 0)
        posts = fake.reaction_posts()
        self.assertEqual(posts, [f"/repos/{REPO}/issues/comments/999020/reactions"])
        summary = json.loads(buf.getvalue().strip().splitlines()[-1])
        self.assertTrue(summary["snapshot_written"])
        self.assertTrue(summary["pages_dispatched"])


class TestR3B1FlaggedLoginAliasing(unittest.TestCase):
    """R3-B1：GitHub 登录名命中隐私正则时，写出的 ledger.json / snapshot.json 统一脱敏，
    不触发写盘前复检的 RuntimeError；原始账本（从评论重建）仍正确计票。"""

    def _setup(self):
        # 让一个 login 命中隐私串的用户同时当：投票人、/claim 导演，并留下 claim_history 记录
        fake = RedlineFakeGitHub([make_issue(3, "提案：雨夜书店", "<!-- slug: 003-书店 -->\n### 故事梗概\n干净的正文。")])
        hits = R.scan_text(FLAGGED_LOGIN, "probe.md")
        self.assertEqual(len(hits), 1, "样例登录名必须命中隐私正则")
        self.assertIn("隐私", str(hits[0]["word"]))
        c1 = fake.add_comment(3, FLAGGED_LOGIN, "/vote 2", "2026-12-31T09:00:00+08:00", 9101)
        r1 = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[3], c1, sender=FLAGGED_LOGIN), "2026-12-31T09:00:05+08:00")
        c2 = fake.add_comment(3, FLAGGED_LOGIN, "/claim 我来拍，10 天交样片", "2026-12-31T09:10:00+08:00", 9102)
        r2 = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[3], c2, sender=FLAGGED_LOGIN), "2026-12-31T09:10:05+08:00")
        c3 = fake.add_comment(3, FLAGGED_LOGIN, "进度：分镜完成 3/6", "2026-12-31T09:20:00+08:00", 9103)
        r3 = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[3], c3, sender=FLAGGED_LOGIN), "2026-12-31T09:20:05+08:00")
        return fake, (r1, r2, r3)

    def test_flagged_login_event_completes_and_writes_clean_files(self):
        fake, reports = self._setup()
        for r in reports:
            self.assertNotIn("skipped", r)
            self.assertIn(r["ledger_written"] or r["snapshot_written"], (True, False))
        # 最后一次事件一定写盘成功（R3-B1 之前这里会抛 RuntimeError: 拒绝写入 data/ledger.json）
        self.assertTrue(reports[2]["ledger_written"] or reports[2]["snapshot_written"])
        ledger_text = fake.files["data/ledger.json"][0]
        snap_text = fake.files["data/snapshot.json"][0]
        # 两份 JSON 与红线扫描器 0 命中
        self.assertEqual(R.scan_text(ledger_text, "data/ledger.json"), [])
        self.assertEqual(R.scan_text(snap_text, "data/snapshot.json"), [])
        # 写进仓库的文件（data/*）里绝不出现原串；GitHub 上的回执/提醒评论只是 @ 提及用户本人
        # （用户名本来就公开显示在其评论上，且回执不进仓库、不参与红线扫描），不在脱敏范围。
        for path, (content, _sha) in fake.files.items():
            self.assertNotIn(FLAGGED_LOGIN, content, f"{path} 泄露了隐私登录名")
        # 提醒/回执评论里若非 @ 提及（正文其它处）也不应夹带——@ 提及形式只出现在行首 @login
        for body in fake.posted_bodies():
            stripped = body.replace("@" + FLAGGED_LOGIN, "")
            self.assertNotIn(FLAGGED_LOGIN, stripped, "回执评论正文（@ 提及之外）泄露了隐私登录名")
        # 写出的 ledger.json：voters key / claim.director / claim_history[*].director 全是稳定别名
        alias = _expected_alias(FLAGGED_LOGIN)
        self.assertTrue(alias.startswith("user-") and FLAGGED_LOGIN not in alias)
        ledger = json.loads(ledger_text)
        p3 = next(x for x in ledger["proposals"] if x["number"] == 3)
        self.assertEqual(p3["voters"], {alias: {k: 2 for k in p3["voters"][alias]}})
        self.assertEqual(sum(p3["voters"][alias].values()), 2)
        self.assertNotIn(FLAGGED_LOGIN, p3["voters"])
        self.assertEqual(p3["claim"]["director"], alias)
        self.assertTrue(p3["claim_history"])
        for h in p3["claim_history"]:
            self.assertEqual(h["director"], alias, h)
        self.assertNotIn(FLAGGED_LOGIN, json.dumps(ledger, ensure_ascii=False))
        # 写出的 snapshot.json：claim.director 也是别名
        snap = json.loads(snap_text)
        p3s = next(x for x in snap["proposals"] if x["issue_number"] == 3)
        self.assertEqual(p3s["claim"]["director"], alias)
        self.assertEqual(p3s["votes"], 2)
        self.assertNotIn(FLAGGED_LOGIN, json.dumps(snap, ensure_ascii=False))
        # 内存里的原始账本（从评论重建）仍用真实 login 正确计票（别名只影响落盘）
        state = U.collect_state(fake, REPO, CFG, NOW)
        raw = state["ledger"].proposals[3]
        self.assertEqual(raw.voters.get(FLAGGED_LOGIN), {str(CFG.season_index(__import__("datetime").date(2026, 12, 31))): 2})
        self.assertEqual(raw.claim.director, FLAGGED_LOGIN)

    def test_workspace_scan_and_site_build_clean_with_flagged_login(self):
        fake, reports = self._setup()
        with tempfile.TemporaryDirectory() as td:
            repo = _write_workspace(Path(td), fake)
            env = dict(os.environ, PYTHONUTF8="1")
            env.pop("GITHUB_TOKEN", None)
            env.pop("GH_TOKEN", None)
            b = subprocess.run([sys.executable, str(repo / "scripts" / "build_site.py"), "--out", str(repo / "_site")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(repo), env=env)
            self.assertEqual(b.returncode, 0, b.stderr)
            html_text = (repo / "_site" / "index.html").read_text(encoding="utf-8")
            self.assertNotIn(FLAGGED_LOGIN, html_text)
            alias = _expected_alias(FLAGGED_LOGIN)
            self.assertIn("@" + alias, html_text)  # 展厅显示的是别名
            r = subprocess.run([sys.executable, str(repo / "scripts" / "check_public_redlines.py")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(repo), env=env)
            self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-1500:])
            self.assertIn("0 命中", r.stdout + r.stderr)

    def test_cron_after_flagged_login_does_not_throw(self):
        # 历史里已经有隐私登录名评论后，cron 全量同步（trigger=None）也必须正常完成、不抛错
        fake, _ = self._setup()
        fake.calls.clear()
        rep = U.process_event(fake, REPO, CFG, None, "2026-12-31T12:00:00+08:00")
        self.assertNotIn("skipped", rep)
        self.assertEqual(R.scan_text(fake.files["data/ledger.json"][0], "data/ledger.json"), [])
        self.assertEqual(R.scan_text(fake.files["data/snapshot.json"][0], "data/snapshot.json"), [])

    def test_alias_is_stable_and_collisions_merge(self):
        # 同一命中隐私的 login 别名稳定（幂等）；别名与原名同时出现时按别名合并计数
        from scripts.update_ledger import _alias_ledger_users, _alias_login
        alias = _alias_login(FLAGGED_LOGIN)
        self.assertEqual(alias, _alias_login(FLAGGED_LOGIN))
        self.assertEqual(_alias_login("normal-user"), "normal-user")
        data = {"proposals": [{
            "voters": {FLAGGED_LOGIN: {"12": 2}, alias: {"12": 1}, "bob": {"12": 3}},
            "claim": {"director": FLAGGED_LOGIN},
            "claim_history": [{"director": FLAGGED_LOGIN, "action": "claim", "at": "x"}, {"director": "bob", "action": "expired", "at": "y"}],
        }]}
        out = _alias_ledger_users(data)
        self.assertEqual(out["proposals"][0]["voters"], {alias: {"12": 3}, "bob": {"12": 3}})
        self.assertEqual(out["proposals"][0]["claim"]["director"], alias)
        self.assertEqual([h["director"] for h in out["proposals"][0]["claim_history"]], [alias, "bob"])

    def test_privacy_free_login_is_not_aliased(self):
        fake = RedlineFakeGitHub([make_issue(4, "提案：正常用户测试", "<!-- slug: 004-x -->\n正文")])
        c = fake.add_comment(4, "alice", "/vote 2", "2026-12-31T09:00:00+08:00", 9201)
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[4], c, sender="alice"), "2026-12-31T09:00:05+08:00")
        ledger = json.loads(fake.files["data/ledger.json"][0])
        p4 = next(x for x in ledger["proposals"] if x["number"] == 4)
        self.assertIn("alice", p4["voters"])
        self.assertEqual(sum(p4["voters"]["alice"].values()), 2)


class TestR3N1DeletedCommentImmediate(unittest.TestCase):
    """R3-N1：issue_comment deleted 事件不能把被删评论从 event payload 补回输入 → 删除后票数立即归零。"""

    def test_deleted_vote_comment_removes_votes_immediately(self):
        fake = RedlineFakeGitHub([make_issue(5, "提案：删除投票测试", "<!-- slug: 005-删 -->\n正文")])
        c = fake.add_comment(5, "alice", "/vote 3", "2026-12-31T09:00:00+08:00", 9301)
        r1 = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[5], c, sender="alice"), "2026-12-31T09:00:05+08:00")
        self.assertIn("**3 / 50**", fake.issues[5]["body"])
        snap1 = json.loads(fake.files["data/snapshot.json"][0])
        self.assertEqual(next(p for p in snap1["proposals"] if p["issue_number"] == 5)["votes"], 3)
        # 模拟 GitHub 删除该评论：API 列表里已没有它，再发 deleted 事件（payload 里还带着被删评论）
        fake.issues[5]["comments"] = [x for x in fake.issues[5]["comments"] if x["id"] != 9301]
        reactions_before = len(fake.reaction_posts())
        r2 = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[5], c, action="deleted", sender="alice"), "2026-12-31T09:05:00+08:00")
        self.assertNotIn("skipped", r2)
        self.assertIn("**0 / 50**", fake.issues[5]["body"])  # 统计区立即回 0
        self.assertTrue(r2["snapshot_written"])
        snap2 = json.loads(fake.files["data/snapshot.json"][0])
        self.assertEqual(next(p for p in snap2["proposals"] if p["issue_number"] == 5)["votes"], 0)
        ledger = json.loads(fake.files["data/ledger.json"][0])
        self.assertEqual(next(p for p in ledger["proposals"] if p["number"] == 5)["votes_all_time"], 0)
        self.assertEqual(len(fake.reaction_posts()), reactions_before, "deleted 事件不应发 reaction")
        # 之后再跑 cron 也不会把票找回来
        U.process_event(fake, REPO, CFG, None, "2026-12-31T10:00:00+08:00")
        snap3 = json.loads(fake.files["data/snapshot.json"][0])
        self.assertEqual(next(p for p in snap3["proposals"] if p["issue_number"] == 5)["votes"], 0)

    def test_deleted_claim_comment_frees_claim_immediately(self):
        fake = RedlineFakeGitHub([make_issue(6, "提案：删除认领测试", "<!-- slug: 006-x -->\n正文")])
        c = fake.add_comment(6, "director-x", "/claim 我来拍，7 天交", "2026-12-31T09:00:00+08:00", 9401)
        U.process_comment_event(fake, REPO, CFG, _event(fake.issues[6], c, sender="director-x"), "2026-12-31T09:00:05+08:00")
        self.assertIn("导演认领中", [l["name"] for l in fake.issues[6]["labels"]])
        fake.issues[6]["comments"] = [x for x in fake.issues[6]["comments"] if x["id"] != 9401]
        r2 = U.process_comment_event(fake, REPO, CFG, _event(fake.issues[6], c, action="deleted", sender="director-x"), "2026-12-31T09:05:00+08:00")
        self.assertTrue(r2["snapshot_written"])
        self.assertNotIn("导演认领中", [l["name"] for l in fake.issues[6]["labels"]])
        snap = json.loads(fake.files["data/snapshot.json"][0])
        self.assertIsNone(next(p for p in snap["proposals"] if p["issue_number"] == 6)["claim"])


if __name__ == "__main__":
    unittest.main()
