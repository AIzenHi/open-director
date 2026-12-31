"""算力券与认领账本测试：幂等、每日 3 券、跨提案分配、单提案 20 券上限、撤回、标签、认领 7 天释放。"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, NOW, day, mk_comment, new_ledger  # noqa: E402

from scripts.votes import (  # noqa: E402
    CLAIM_LABEL, STATUS_CLAIMED, STATUS_COLLECTING, STATUS_DORMANT, STATUS_REJECTED, STATUS_RELEASED,
    STATUS_SCREENING, STATUS_SPRINT, Ledger, upsert_stats_block,
)
from scripts.config import parse_dt  # noqa: E402


def vote(ledger: Ledger, number: int, author: str, body: str, at: str, cid: int | None = None):
    return ledger.process_comment(number, mk_comment(author, body, at, cid), NOW)


class TestVoucherDaily(unittest.TestCase):
    def test_daily_three_vouchers(self):
        ledger, n = new_ledger()
        r1 = vote(ledger, n, "alice", "/vote 3", day(29))
        r2 = vote(ledger, n, "alice", "/vote 1", day(29, 10))
        self.assertEqual(r1.counted, 3)
        self.assertEqual(r2.status, "rejected")  # 当天 3 张已用完
        self.assertEqual(ledger.balance("alice", day(29, 11)), 0)
        # 第二天又发 3 张
        r3 = vote(ledger, n, "alice", "/vote 2", day(30))
        self.assertEqual(r3.counted, 2)
        self.assertEqual(ledger.balance("alice", day(30, 12)), 1)

    def test_default_vote_is_one(self):
        ledger, n = new_ledger()
        r = vote(ledger, n, "bob", "投票", day(29))
        self.assertEqual((r.status, r.counted), ("ok", 1))

    def test_invalid_amounts_not_recorded(self):
        ledger, n = new_ledger()
        for i, body in enumerate(["/vote 0", "/vote -1", "/vote 4", "/vote 2.5", "/vote abc", "/vote 2abc"]):
            r = vote(ledger, n, "carol", body, day(29, 9, i))
            self.assertEqual(r.status, "rejected", body)
            self.assertEqual(r.counted, 0, body)
        self.assertEqual(ledger.proposals[n].total_all_seasons(), 0)
        self.assertEqual(ledger.balance("carol", day(29)), 3)

    def test_balance_shared_across_proposals(self):
        ledger, n1 = new_ledger()
        ledger.ensure_proposal(n1 + 1, title="另一条", labels=["提案", "状态:征集中"])
        r1 = vote(ledger, n1, "dave", "/vote 2", day(29, 9))
        r2 = vote(ledger, n1 + 1, "dave", "/vote 2", day(29, 10))  # 只剩 1 张
        r3 = vote(ledger, n1 + 1, "dave", "/vote 1", day(29, 11))  # 余额 0
        self.assertEqual(r1.counted, 2)
        self.assertEqual(r2.counted, 1)  # 只记 1 张（跨提案共用余额）
        self.assertEqual(r3.status, "rejected")
        self.assertEqual(ledger.proposals[n1].total_all_seasons() + ledger.proposals[n1 + 1].total_all_seasons(), 3)

    def test_newcomer_does_not_get_backfilled_season_vouchers(self):
        # 赛季中途才第一次出现的人，只从出现那天起发券，不会一次性拿到整季的券
        ledger, n = new_ledger()
        r = vote(ledger, n, "latecomer", "/vote 3", day(31))
        self.assertEqual(r.counted, 3)
        r2 = vote(ledger, n, "latecomer", "/vote 3", day(31, 10))
        self.assertEqual(r2.status, "rejected")

    def test_per_proposal_cap_20(self):
        ledger, n = new_ledger()
        counted = []
        for d in range(25, 32):  # 7 天 × 3 = 21，第 7 次只应记 2
            r = vote(ledger, n, "alice", "/vote 3", day(d, 8))
            counted.append(r.counted)
        self.assertEqual(counted, [3, 3, 3, 3, 3, 3, 2])
        self.assertEqual(ledger.proposals[n].user_total("alice"), CFG.per_proposal_vote_cap)
        self.assertEqual(ledger.proposals[n].user_total("alice"), 20)
        # 第 8 天再投：已满 20 → 拒绝
        r = vote(ledger, n, "alice", "/vote 1", day(31, 9))
        self.assertEqual(r.status, "rejected")

    def test_unvote_returns_vouchers_and_resets_cap(self):
        ledger, n = new_ledger()
        for d in range(25, 32):
            vote(ledger, n, "alice", "/vote 3", day(d, 8))
        self.assertEqual(ledger.balance("alice", day(31, 8)), 1)  # 7 天共发 21 张，已投 20 张
        r = vote(ledger, n, "alice", "/unvote", day(31, 8, 30))
        self.assertEqual(r.status, "ok")
        self.assertEqual(ledger.proposals[n].user_total("alice"), 0)
        self.assertEqual(ledger.balance("alice", day(31, 8, 30)), 21)  # 7 天 × 3 全部回来
        r2 = vote(ledger, n, "alice", "/vote 2", day(31, 8, 40))
        self.assertEqual(r2.counted, 2)
        self.assertEqual(ledger.proposals[n].user_total("alice"), 2)

    def test_unvote_without_votes_is_rejected(self):
        ledger, n = new_ledger()
        r = vote(ledger, n, "nobody", "撤回投票", day(29))
        self.assertEqual(r.status, "rejected")

    def test_unvote_only_withdraws_current_season(self):
        ledger, n = new_ledger()
        r_old = vote(ledger, n, "oldfan", "/vote 3", "2026-12-05T09:00:00+08:00")  # 上一季（S12）
        self.assertEqual(r_old.counted, 3)
        r_recent = vote(ledger, n, "oldfan", "/vote 2", day(29))
        self.assertEqual(r_recent.counted, 2)
        self.assertEqual(ledger.proposals[n].total_all_seasons(), 5)
        # 本季撤回：只撤本季的 2 张，上一季 3 张已结算不退
        r = vote(ledger, n, "oldfan", "/unvote", day(29, 11))
        self.assertEqual(r.status, "ok")
        self.assertEqual(ledger.proposals[n].total_in_season(CFG.season_index(parse_dt(day(29)).date())), 0)
        self.assertEqual(ledger.proposals[n].total_all_seasons(), 3)

    def test_threshold_and_sprint_survive_season_rollover(self):
        # N2：已投出的券跨季保留，换季第一天不会把已达门槛的提案打回征集中
        ledger, n = new_ledger()
        fill_to_50(self, ledger, n, prefix="s")
        state = ledger.proposals[n]
        state.labels = ["提案", STATUS_SPRINT]
        self.assertEqual(ledger.desired_labels(state, day(31, 23)), [STATUS_SPRINT])
        # 2027-01-04 是 S14 第一天：本季新投 = 0，但有效券数仍 51 → 仍是冲刺开机
        s14 = "2027-01-04T09:00:00+08:00"
        self.assertEqual(state.total_in_season(CFG.season_index(parse_dt(s14).date())), 0)
        self.assertGreaterEqual(state.total_all_seasons(), CFG.threshold)
        self.assertEqual(ledger.desired_labels(state, s14), [STATUS_SPRINT])
        self.assertEqual(ledger.label_changes(state, s14), {"add": [], "remove": []})

    def test_season_rollover_clears_unspent_balance_not_cast_votes(self):
        ledger, n = new_ledger()
        vote(ledger, n, "eve", "/vote 2", day(31, 9))  # S13 最后一天投 2 张
        # S14 第一天（2027-01-04）：未投的 1 张清零，新发 3 张
        r = vote(ledger, n, "eve", "/vote 3", "2027-01-04T09:00:00+08:00")
        self.assertEqual(r.counted, 3)
        # 上一季投出的 2 张不清零，仍在历史累计里
        self.assertEqual(ledger.proposals[n].total_all_seasons(), 5)
        self.assertEqual(ledger.proposals[n].total_in_season(CFG.season_index(parse_dt("2027-01-04").date())), 3)

    def test_reaction_is_not_a_command(self):
        ledger, n = new_ledger()
        r = ledger.process_comment(n, mk_comment("frank", "👍👍👍", day(29)), NOW)
        self.assertEqual(r.kind, "none")
        self.assertEqual(ledger.proposals[n].total_all_seasons(), 0)

    def test_comment_text_never_executed(self):
        # 只验证解析结果：注入文本不会变成指令、也不会被记账
        ledger, n = new_ledger()
        for body in ["$(rm -rf /)", "`cat /etc/passwd`", "'; DROP TABLE users; --", "{{7*7}}", "/vote 2; echo pwned"]:
            r = vote(ledger, n, "mallory", body, day(29, 9))
            self.assertIn(r.kind, ("none", "vote"))
        # 「/vote 2; echo pwned」第一个参数是 "2;"，不是纯数字 → 判非法；全部评论都不入账
        self.assertEqual(ledger.proposals[n].total_all_seasons(), 0)


class TestIdempotency(unittest.TestCase):
    def test_same_comment_replayed_does_not_double(self):
        ledger, n = new_ledger()
        c = mk_comment("alice", "/vote 2", day(29, 9), cid=777)
        r1 = ledger.process_comment(n, c, NOW)
        r2 = ledger.process_comment(n, c, NOW)
        r3 = ledger.process_comment(n, c, NOW)
        self.assertEqual(r1.counted, 2)
        self.assertEqual((r2.status, r2.counted), ("noop", 0))
        self.assertEqual((r3.status, r3.counted), ("noop", 0))
        self.assertEqual(ledger.proposals[n].total_all_seasons(), 2)

    def test_full_rebuild_is_deterministic(self):
        import json
        from _util import FIXTURES
        raw = json.loads((FIXTURES / "comments.json").read_text(encoding="utf-8"))
        issues = [
            {"number": i["number"], "title": i["title"], "html_url": i["html_url"], "labels": i["labels"],
             "comments": i["comments"]}
            for i in raw["issues"]
        ]
        a = Ledger.from_issues(CFG, issues, raw["now"]).to_dict(raw["now"])
        b = Ledger.from_issues(CFG, issues, raw["now"]).to_dict(raw["now"])
        self.assertEqual(json.dumps(a, ensure_ascii=False, sort_keys=True), json.dumps(b, ensure_ascii=False, sort_keys=True))
        # 同一条评论在输入里出现两次（fixture 的 #12 末尾故意放了一份重复），只算一次
        p12 = next(p for p in a["proposals"] if p["number"] == 12)
        self.assertEqual(p12["votes_season"], 54)


def fill_to_50(tc: unittest.TestCase, ledger: Ledger, n: int, prefix: str = "u") -> None:
    """用 17 个不同用户把提案顶到 50+ 券（每人 3 张 = 51 张）。"""
    for i in range(17):
        r = vote(ledger, n, f"{prefix}{i}", "/vote 3", day(28, 9, i))
        tc.assertEqual(r.counted, 3, f"user {i}: {r.message}")


class TestStatusLabels(unittest.TestCase):
    def test_50_vouchers_triggers_sprint_label(self):
        ledger, n = new_ledger()
        for i in range(16):
            vote(ledger, n, f"u{i}", "/vote 3", day(28, 9, i))  # 48 张
        state = ledger.proposals[n]
        self.assertEqual(state.total_in_season(CFG.season_index(parse_dt(NOW).date())), 48)
        self.assertEqual(ledger.label_changes(state, NOW)["add"], [])
        vote(ledger, n, "u16", "/vote 2", day(28, 9, 30))  # 50 张
        self.assertEqual(state.total_in_season(CFG.season_index(parse_dt(NOW).date())), 50)
        ch = ledger.label_changes(state, NOW)
        self.assertIn(STATUS_SPRINT, ch["add"])
        self.assertIn(STATUS_COLLECTING, ch["remove"])
        self.assertEqual(ledger.desired_labels(state, NOW), [STATUS_SPRINT])

    def test_sprint_drops_back_when_votes_withdrawn(self):
        ledger, n = new_ledger()
        fill_to_50(self, ledger, n)
        state = ledger.proposals[n]
        state.labels = ["提案", STATUS_SPRINT]
        self.assertEqual(ledger.desired_labels(state, NOW), [STATUS_SPRINT])
        vote(ledger, n, "u0", "/unvote", day(28, 10))  # 51-3 = 48
        self.assertEqual(ledger.desired_labels(state, NOW), [STATUS_COLLECTING])
        ch = ledger.label_changes(state, NOW)
        self.assertEqual((ch["add"], ch["remove"]), ([STATUS_COLLECTING], [STATUS_SPRINT]))

    def test_never_auto_changes_claimed(self):
        ledger, n = new_ledger(labels=["提案", STATUS_CLAIMED])
        fill_to_50(self, ledger, n)
        state = ledger.proposals[n]
        self.assertEqual(state.total_in_season(CFG.season_index(parse_dt(NOW).date())) >= CFG.threshold, True)
        ch = ledger.label_changes(state, NOW)
        self.assertEqual(ch, {"add": [], "remove": []})
        self.assertEqual(ledger.desired_labels(state, NOW), [STATUS_CLAIMED])

    def test_never_auto_changes_screening_released_rejected(self):
        for manual in (STATUS_SCREENING, STATUS_RELEASED, STATUS_REJECTED):
            ledger, n = new_ledger(labels=["提案", manual])
            fill_to_50(self, ledger, n, prefix=manual)
            self.assertEqual(ledger.label_changes(ledger.proposals[n], NOW), {"add": [], "remove": []}, manual)

    def test_unrelated_labels_untouched(self):
        ledger, n = new_ledger(labels=["提案", "难度:高", "认领招募", STATUS_COLLECTING])
        fill_to_50(self, ledger, n)
        ch = ledger.label_changes(ledger.proposals[n], NOW)
        self.assertEqual(ch, {"add": [STATUS_SPRINT], "remove": [STATUS_COLLECTING]})

    def test_dormant_stays_dormant_below_threshold_and_wakes_on_threshold(self):
        ledger, n = new_ledger(labels=["提案", STATUS_DORMANT])
        vote(ledger, n, "x", "/vote 1", day(28))
        self.assertEqual(ledger.desired_labels(ledger.proposals[n], NOW), [STATUS_DORMANT])
        fill_to_50(self, ledger, n, prefix="w")
        self.assertEqual(ledger.desired_labels(ledger.proposals[n], NOW), [STATUS_SPRINT])

    def test_stats_block_preserves_user_text(self):
        ledger, n = new_ledger()
        vote(ledger, n, "alice", "/vote 2", day(29))
        state = ledger.proposals[n]
        body = "这是提案人写的正文。\n\n## 我的补充\n不要覆盖我。"
        block = ledger.render_stats_block(state, NOW)
        out = upsert_stats_block(body, block)
        self.assertTrue(out.startswith(body))
        self.assertIn("<!-- VOTE_STATS_START -->", out)
        self.assertIn("2 / 50", out)
        # 二次写入是替换而不是追加
        vote(ledger, n, "bob", "/vote 3", day(29, 10))
        block2 = ledger.render_stats_block(state, NOW)
        out2 = upsert_stats_block(out, block2)
        self.assertEqual(out2.count("<!-- VOTE_STATS_START -->"), 1)
        self.assertIn("5 / 50", out2)
        self.assertIn("不要覆盖我。", out2)


class TestClaimLock(unittest.TestCase):
    def test_claim_sets_7_day_lock_and_label(self):
        ledger, n = new_ledger()
        r = vote(ledger, n, "director1", "/claim 剪纸风，预计 10 天交付样片", day(28, 15))
        self.assertEqual(r.status, "ok")
        claim = ledger.proposals[n].claim
        self.assertEqual(claim.director, "director1")
        self.assertEqual(parse_dt(claim.deadline), parse_dt(day(28, 15)) + timedelta(days=7))
        self.assertIn(CLAIM_LABEL, ledger.desired_labels(ledger.proposals[n], day(28, 16)))
        # 锁定期内（第 7 天前）仍有效
        self.assertEqual(ledger.desired_labels(ledger.proposals[n], day(30)), [STATUS_COLLECTING, CLAIM_LABEL])

    def test_second_director_blocked_while_lock_active(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 先到先得，7 天交", day(28, 15))
        r = vote(ledger, n, "director2", "/claim 我也想拍", day(29, 9))
        self.assertEqual(r.status, "rejected")
        self.assertEqual(ledger.proposals[n].claim.director, "director1")

    def test_claim_expires_automatically_after_7_days(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 我 7 天交", day(20, 10))
        # 12-27 10:00 到期；到期前一刻仍有效
        self.assertEqual(ledger.apply_expiry("2026-12-27T09:59:00+08:00"), [])
        self.assertEqual(ledger.desired_labels(ledger.proposals[n], "2026-12-27T09:59:00+08:00"), [STATUS_COLLECTING, CLAIM_LABEL])
        # 到期后：自动释放
        released = ledger.apply_expiry("2026-12-27T10:00:01+08:00")
        self.assertEqual(len(released), 1)
        self.assertEqual(released[0]["director"], "director1")
        after = datetime.fromisoformat("2026-12-27T10:00:01+08:00")
        self.assertEqual(ledger.proposals[n].claim_status(after), "expired")
        self.assertEqual(ledger.desired_labels(ledger.proposals[n], "2026-12-27T10:00:01+08:00"), [STATUS_COLLECTING])
        # 幂等：再跑一次不会重复释放
        self.assertEqual(ledger.apply_expiry("2026-12-27T10:05:00+08:00"), [])

    def test_expired_claim_is_released_on_next_comment(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 7 天交样片", day(20, 10))  # 到期 12-27 10:00
        # 到期后另一位导演来认领：旧的先释放再登记
        r = vote(ledger, n, "director2", "/claim 我来，10 天内交", day(28, 9))
        self.assertEqual(r.status, "ok")
        self.assertEqual(ledger.proposals[n].claim.director, "director2")
        actions = [h["action"] for h in ledger.proposals[n].claim_history]
        self.assertEqual(actions, ["claim", "expired", "claim"])

    def test_progress_comment_protects_claim_from_expiry(self):
        # B3：锁定期内交过「明确进度」的认领，过了截止时间也不被自动释放
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 7 天交", day(20, 10))
        vote(ledger, n, "director1", "进度：分镜画完一半了", day(25, 10))
        claim = ledger.proposals[n].claim
        self.assertEqual(claim.last_progress_at, day(25, 10))
        self.assertEqual(claim.last_delivery_at, "")  # 「进度」不算交样片
        self.assertEqual(claim.deadline, day(27, 10))  # 截止时间不变
        self.assertEqual(ledger.apply_expiry(day(28)), [])  # 不释放
        self.assertEqual(claim.status, "active")
        self.assertEqual(ledger.proposals[n].claim_status(day(28)), "active")
        self.assertIn(CLAIM_LABEL, ledger.desired_labels(ledger.proposals[n], day(28)))
        # 过很久也不再自动释放（由主理人 /release 管理）
        self.assertEqual(ledger.apply_expiry(day(31)), [])
        self.assertEqual(claim.status, "active")

    def test_chatter_without_progress_keyword_does_not_protect(self):
        # 只发一句「早」不算明确进度：到期照样释放
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 7 天交", day(20, 10))
        vote(ledger, n, "director1", "早", day(25, 10))
        self.assertEqual(ledger.proposals[n].claim.last_progress_at, "")
        released = ledger.apply_expiry(day(28))
        self.assertEqual(len(released), 1)
        self.assertEqual(ledger.proposals[n].claim.status, "expired")

    def test_delivery_comment_records_last_delivery(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 7 天交", day(20, 10))
        vote(ledger, n, "director1", "样片链接：https://example.com/demo.mp4 请主理人过目", day(24, 10))
        claim = ledger.proposals[n].claim
        self.assertEqual(claim.last_progress_at, day(24, 10))
        self.assertEqual(claim.last_delivery_at, day(24, 10))
        self.assertEqual(ledger.apply_expiry(day(28)), [])

    def test_other_people_comments_do_not_count_as_director_progress(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 7 天交", day(20, 10))
        vote(ledger, n, "randomvoter", "进度不错，加油", day(25, 10))
        self.assertEqual(ledger.proposals[n].claim.last_progress_at, "")
        self.assertEqual(len(ledger.apply_expiry(day(28))), 1)

    def test_progress_outside_lock_window_does_not_count(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 7 天交", day(20, 10))  # 截止 12-27 10:00
        # 截止之后才发的进度评论不能算进锁定期进度，也不能「复活」已经过期的认领
        vote(ledger, n, "director1", "进度：补上样片链接 https://example.com/x", day(27, 12))
        self.assertEqual(ledger.proposals[n].claim.last_progress_at, "")
        self.assertEqual(ledger.proposals[n].claim_status(day(27, 12)), "expired")
        self.assertEqual(len(ledger.apply_expiry(day(27, 12))), 1)
        self.assertEqual(ledger.proposals[n].claim.status, "expired")

    def test_confirmed_claim_is_not_auto_released(self):
        # B3：主理人 /confirm 后的认领不再受 7 天锁定期自动释放约束
        ledger, n = new_ledger()
        vote(ledger, n, "sam", "/claim 霓虹赛博风，10 天交", day(20, 15))
        self.assertEqual(vote(ledger, n, "AIzenHi", "/confirm @sam 方案靠谱", day(21, 10)).status, "ok")
        claim = ledger.proposals[n].claim
        self.assertTrue(claim.confirmed)
        self.assertEqual(claim.confirmed_at, day(21, 10))
        self.assertEqual(ledger.apply_expiry(day(28)), [])  # 过了原截止也不释放
        self.assertEqual(claim.status, "active")
        self.assertEqual(ledger.proposals[n].claim_status(day(31)), "active")
        labels = ledger.desired_labels(ledger.proposals[n], day(31))
        self.assertIn(STATUS_CLAIMED, labels)
        self.assertNotIn(CLAIM_LABEL, labels)  # 确认后不再挂「导演认领中」
        # 只有主理人 /release 能结束
        self.assertEqual(vote(ledger, n, "AIzenHi", "/release 项目取消", day(31)).status, "ok")
        self.assertNotIn(CLAIM_LABEL, ledger.desired_labels(ledger.proposals[n], day(31)))

    def test_expired_claim_cannot_be_confirmed_late(self):
        ledger, n = new_ledger()
        vote(ledger, n, "sam", "/claim 我来", day(20, 10))  # 截止 12-27 10:00，无进度
        r = vote(ledger, n, "AIzenHi", "/confirm @sam", day(28, 10))
        self.assertEqual(r.status, "rejected")
        self.assertEqual(ledger.proposals[n].claim.status, "expired")

    def test_unclaim_and_takeover(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 我来", day(28, 9))
        r = vote(ledger, n, "director2", "/unclaim", day(28, 10))
        self.assertEqual(r.status, "rejected")  # 不是自己的认领
        r = vote(ledger, n, "director1", "/unclaim", day(28, 10))
        self.assertEqual(r.status, "ok")
        self.assertEqual(ledger.desired_labels(ledger.proposals[n], day(28, 11)), [STATUS_COLLECTING])
        r = vote(ledger, n, "director2", "/claim 那我上，一周交", day(28, 11))
        self.assertEqual(r.status, "ok")

    def test_one_extension_only(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 我 7 天交", day(20, 10))  # 原截止 12-27 10:00
        # 非主理人不能顺延
        r = vote(ledger, n, "director1", "/extend", day(25, 10))
        self.assertEqual(r.status, "rejected")
        # 主理人提前批准（第 5 天）：从原截止时间起再加 7 天 → 2027-01-03 10:00（提前批准不缩水）
        r = vote(ledger, n, "AIzenHi", "/extend 再给一周", day(25, 10))
        self.assertEqual(r.status, "ok")
        self.assertEqual(parse_dt(ledger.proposals[n].claim.deadline), parse_dt(day(27, 10)) + timedelta(days=7))
        self.assertTrue(ledger.proposals[n].claim.extended)
        # 第二次顺延被拒
        r = vote(ledger, n, "AIzenHi", "/extend", day(29, 10))
        self.assertEqual(r.status, "rejected")

    def test_extend_after_deadline_uses_approval_time_as_base(self):
        # 截止已过但因为有进度没被释放：主理人在截止后批准，基准取「批准时间」
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 我 7 天交", day(20, 10))  # 原截止 12-27 10:00
        vote(ledger, n, "director1", "进度：分镜完成 5/6", day(26, 10))
        r = vote(ledger, n, "AIzenHi", "/extend", day(28, 10))
        self.assertEqual(r.status, "ok")
        self.assertEqual(parse_dt(ledger.proposals[n].claim.deadline), parse_dt(day(28, 10)) + timedelta(days=7))

    def test_extend_rejected_for_already_expired_claim(self):
        ledger, n = new_ledger()
        vote(ledger, n, "director1", "/claim 我 7 天交", day(20, 10))
        r = vote(ledger, n, "AIzenHi", "/extend", day(28, 10))  # 无进度已过期
        self.assertEqual(r.status, "rejected")
        self.assertEqual(ledger.proposals[n].claim.status, "expired")

    def test_confirm_by_maintainer_moves_to_claimed(self):
        ledger, n = new_ledger()
        vote(ledger, n, "sam", "/claim 霓虹赛博风，10 天交", day(28, 15))
        r = vote(ledger, n, "somebody", "/confirm @sam", day(28, 16))
        self.assertEqual(r.status, "rejected")  # 非主理人
        r = vote(ledger, n, "AIzenHi", "/confirm @sam 方案靠谱", day(28, 16))
        self.assertEqual(r.status, "ok")
        labels = ledger.desired_labels(ledger.proposals[n], day(28, 17))
        self.assertIn(STATUS_CLAIMED, labels)
        # R2-N3b：确认后摘掉「导演认领中」，只留状态标签
        self.assertNotIn(CLAIM_LABEL, labels)
        self.assertEqual(labels, [STATUS_CLAIMED])
        # 确认前（锁定期内）是挂着的
        ledger2, n2 = new_ledger()
        vote(ledger2, n2, "sam", "/claim 我来", day(28, 15))
        self.assertEqual(ledger2.desired_labels(ledger2.proposals[n2], day(28, 15)), [STATUS_COLLECTING, CLAIM_LABEL])
        self.assertIn(CLAIM_LABEL, ledger2.label_changes(ledger2.proposals[n2], day(28, 15))["add"])

    def test_claim_rejected_on_released_or_rejected_issue(self):
        for manual in (STATUS_RELEASED, STATUS_REJECTED, STATUS_SCREENING):
            ledger, n = new_ledger(labels=["提案", manual])
            r = vote(ledger, n, "sam", "/claim 我想拍", day(28))
            self.assertEqual(r.status, "rejected", manual)

    def test_maintainer_release(self):
        ledger, n = new_ledger()
        vote(ledger, n, "sam", "/claim 我来", day(28, 9))
        self.assertEqual(vote(ledger, n, "sam", "/release", day(28, 10)).status, "rejected")
        self.assertEqual(vote(ledger, n, "AIzenHi", "/release", day(28, 10)).status, "ok")
        self.assertEqual(ledger.desired_labels(ledger.proposals[n], day(28, 11)), [STATUS_COLLECTING])


if __name__ == "__main__":
    unittest.main()
