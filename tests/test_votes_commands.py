"""指令解析测试：/vote N、投票 N、投票、非法参数、文字注入。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG  # noqa: E402

from scripts.votes import DEFAULT_VOTE, parse_command  # noqa: E402


class TestVoteParsing(unittest.TestCase):
    def test_slash_vote_with_number(self):
        c = parse_command("/vote 2")
        self.assertEqual((c.kind, c.amount, c.error), ("vote", 2, ""))

    def test_chinese_vote_with_number(self):
        c = parse_command("投票 2")
        self.assertEqual((c.kind, c.amount, c.error), ("vote", 2, ""))

    def test_bare_chinese_vote_defaults_to_one(self):
        c = parse_command("投票")
        self.assertEqual((c.kind, c.amount), ("vote", DEFAULT_VOTE))
        self.assertEqual(DEFAULT_VOTE, 1)

    def test_bare_slash_vote_defaults_to_one(self):
        c = parse_command("/vote")
        self.assertEqual((c.kind, c.amount), ("vote", 1))

    def test_vote_with_trailing_words(self):
        c = parse_command("/vote 3 这个世界需要更多雨")
        self.assertEqual((c.kind, c.amount, c.text), ("vote", 3, "这个世界需要更多雨"))

    def test_glued_number_forms(self):
        self.assertEqual(parse_command("投票2").amount, 2)
        self.assertEqual(parse_command("/vote3").amount, 3)
        self.assertEqual(parse_command("投票2 冲").amount, 2)

    def test_invalid_numbers_are_rejected_not_recorded(self):
        for body, expect_amount in [
            ("/vote 0", 0), ("投票 0", 0),
            ("/vote -1", 0), ("/vote +2", 0),
            ("/vote 4", 4), ("/vote 99", 99),
            ("/vote 2.5", 0), ("/vote 2abc", 0), ("/vote abc", 0), ("/vote ２", 0),
        ]:
            c = parse_command(body)
            self.assertEqual(c.kind, "vote", body)
            # 语法层：要么带 error，要么数字超出 1..3；账本层会拒绝（见 test_votes_ledger）
            invalid = bool(c.error) or c.amount < 1 or c.amount > CFG.vote_max_per_comment
            self.assertTrue(invalid, f"{body!r} 应判非法，实际 {c}")

    def test_huge_number_rejected_fast(self):
        c = parse_command("/vote " + "9" * 50)
        self.assertEqual(c.kind, "vote")
        self.assertTrue(c.error)
        self.assertEqual(c.amount, 0)

    def test_text_injection_is_never_a_vote(self):
        for body in [
            "随便聊聊 /vote 3",           # 指令不在开头
            "投票吧，挺好的",              # 「投票吧」不是指令
            "我想投票 3 张",               # 不在开头
            "/vote; rm -rf /",             # 第一个词是 "/vote;" 不是 "/vote"
            "`/vote 3`",
            "/voter 3",
        ]:
            c = parse_command(body)
            self.assertIsNone(c.kind, f"{body!r} 不应被当成指令：{c}")

    def test_shell_like_argument_is_rejected_not_executed(self):
        c = parse_command("/vote $(whoami)")
        self.assertEqual((c.kind, c.amount), ("vote", 0))
        self.assertTrue(c.error)

    def test_shell_payload_after_valid_vote_is_only_text(self):
        c = parse_command("/vote 2 && rm -rf /")
        self.assertEqual((c.kind, c.amount), ("vote", 2))
        # 后面的内容只当普通文本保留，不会被求值/执行
        self.assertEqual(c.text, "&& rm -rf /")

    def test_first_non_empty_line_wins(self):
        c = parse_command("\n\n  /vote 2\n第二行随便写")
        self.assertEqual((c.kind, c.amount), ("vote", 2))

    def test_second_line_command_is_not_a_command(self):
        c = parse_command("先说一句\n/vote 3")
        self.assertIsNone(c.kind)

    def test_other_commands_parse(self):
        self.assertEqual(parse_command("/unvote").kind, "unvote")
        self.assertEqual(parse_command("撤回投票").kind, "unvote")
        self.assertEqual(parse_command("/claim 剪纸风，10 天交").kind, "claim")
        self.assertEqual(parse_command("认领导演：一周内交样片").kind, "claim")
        self.assertEqual(parse_command("认领导演:一周内交样片").text, "一周内交样片")
        self.assertEqual(parse_command("/unclaim").kind, "unclaim")
        self.assertEqual(parse_command("放弃认领").kind, "unclaim")
        self.assertEqual(parse_command("/extend").kind, "extend")
        self.assertEqual(parse_command("/release").kind, "release")
        c = parse_command("/confirm @sam 方案靠谱")
        self.assertEqual((c.kind, c.target, c.text), ("confirm", "sam", "方案靠谱"))
        self.assertEqual(parse_command("确认 @sam").target, "sam")

    def test_confirm_without_target_is_error(self):
        c = parse_command("/confirm")
        self.assertEqual(c.kind, "confirm")
        self.assertTrue(c.error)


if __name__ == "__main__":
    unittest.main()
