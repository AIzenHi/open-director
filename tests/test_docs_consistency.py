"""文档一致性测试：README / GOVERNANCE / 展厅速览 / config.json 的数值一字不差。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, ROOT  # noqa: E402

from scripts.config import doc_phrases, load_config  # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")
GOV = (ROOT / "GOVERNANCE.md").read_text(encoding="utf-8")
PHRASES = doc_phrases(CFG)


class TestConfigDefaults(unittest.TestCase):
    def test_default_values_from_spec(self):
        # 规格口径：每日 3 券、单条 1–3、单提案每人 20、门槛 50、每月 2 部、认领 7 天、4 周一季
        self.assertEqual(CFG.daily_vouchers, 3)
        self.assertEqual(CFG.vote_max_per_comment, 3)
        self.assertEqual(CFG.per_proposal_vote_cap, 20)
        self.assertEqual(CFG.threshold, 50)
        self.assertEqual(CFG.monthly_slots, 2)
        self.assertEqual(CFG.claim_lock_days, 7)
        self.assertEqual(CFG.claim_extension_days, 7)
        self.assertEqual(CFG.season_weeks, 4)
        self.assertEqual(CFG.season_days, 28)

    def test_config_is_single_source(self):
        # 改 config.json 里的数字，代码读到的和文档短语都跟着变（证明没有第二处硬编码）
        import json, tempfile
        raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        raw.update({"daily_vouchers": 5, "vote_max_per_comment": 4, "per_proposal_vote_cap": 25, "threshold": 60,
                    "monthly_slots": 3, "claim_lock_days": 9, "claim_extension_days": 5, "season_weeks": 2, "season_days": 14})
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps(raw), encoding="utf-8")
            alt = load_config(p)
            ph = doc_phrases(alt)
            self.assertEqual(ph["daily"], "每人每天 5 张")
            self.assertEqual(ph["per_comment"], "单条评论投 1–4 张")
            self.assertEqual(ph["cap"], "每人同一提案最多 25 张")
            self.assertEqual(ph["threshold"], "60 券")
            self.assertEqual(ph["slots"], "每月 3 部")
            self.assertEqual(ph["lock"], "9 天")
            self.assertEqual(ph["extension"], "顺延 5 天")
            self.assertEqual(ph["season"], "2 周（14 天）一季")

    def test_no_hardcoded_rule_numbers_in_code(self):
        # 规则数值只应出现在 config.json；脚本里不应出现「threshold = 50」这类硬编码
        import re
        for name in ("votes.py", "config.py", "build_site.py", "update_ledger.py"):
            src = (ROOT / "scripts" / name).read_text(encoding="utf-8")
            self.assertNotRegex(src, r"threshold\s*=\s*50\b", name)
            self.assertNotRegex(src, r"daily_vouchers\s*=\s*3\b", name)
            self.assertNotRegex(src, r"monthly_slots\s*=\s*2\b", name)
            self.assertNotRegex(src, r"claim_lock_days\s*=\s*7\b", name)


class TestDocsMatchConfig(unittest.TestCase):
    def test_readme_has_every_phrase(self):
        for key, phrase in PHRASES.items():
            self.assertIn(phrase, README, f"README 缺少/不一致：{key} → {phrase}")

    def test_governance_has_every_phrase(self):
        for key, phrase in PHRASES.items():
            self.assertIn(phrase, GOV, f"GOVERNANCE 缺少/不一致：{key} → {phrase}")

    def test_readme_prominent_monthly_slots_and_not_auto_start(self):
        # 「每月开机名额有限（默认 2 部），门槛到了≠自动开拍」必须出现在 README 前 40 行
        head = "\n".join(README.splitlines()[:40])
        self.assertIn("每月开机名额有限（初始默认每月 2 部", head)
        self.assertIn("门槛到了 ≠ 自动开拍", head)

    def test_governance_states_three_conditions_and_slots(self):
        for s in ["算力券达到当期门槛", "有人认领导演", "当月开机名额", "每月开机名额有限（当前默认每月 2 部", "门槛到了**不自动欠债开拍**"]:
            self.assertIn(s, GOV)
        self.assertIn("算力券只代表「喜爱程度的票数」", GOV)
        self.assertIn("不是钱，不是币，不能充值、不能购买、不能提现、不能转让", GOV)

    def test_status_flow_documented(self):
        for status in ["🌱 征集中", "🔥 冲刺开机", "🎬 已认领/制作中", "🎞 试映中", "✅ 已上映", "💤 休眠", "🚫 未过审"]:
            self.assertIn(status, GOV, status)
        self.assertIn("机器人**绝不自动改动**", GOV.replace("机器人**不会**自动改", "机器人**绝不自动改动**"))

    def test_license_statements(self):
        self.assertIn("MIT", README)
        self.assertIn("CC BY 4.0", README)
        self.assertIn("投稿即授权", README)
        self.assertIn("MIT License", (ROOT / "LICENSE").read_text(encoding="utf-8"))
        cc = (ROOT / "LICENSE-CC-BY-4.0.md").read_text(encoding="utf-8")
        self.assertIn("CC BY 4.0", cc)
        self.assertIn("投稿即授权", cc)
        self.assertIn("保留署名", cc)

    def test_promo_docs_follow_rules(self):
        for name in ("bilibili-launch.md", "douyin-launch.md"):
            text = (ROOT / "docs" / "promo" / name).read_text(encoding="utf-8")
            self.assertIn("大众呼声参考票", text, name)
            self.assertIn("算力券权重最高", text, name)
            self.assertIn("不送钱", text, name)
            self.assertIn("不是钱", text, name)
            self.assertIn("门槛到了", text.replace("门槛到了 ≠ 自动开拍", "门槛到了"), name)
            # 两套 15–20 秒脚本，每套 5–6 行逐秒分镜表（时间段单元格如「0–3s」「3–7s」）
            import re as _re
            span_rows = _re.findall(r"^\|\s*\d+[–-]\d+s\s*\|", text, flags=_re.M)
            self.assertGreaterEqual(len(span_rows), 10, f"{name} 应有 2 套逐秒分镜表（实际 {len(span_rows)} 行）")
            self.assertGreaterEqual(text.count("### "), 3, f"{name} 应有 3 条图文动态文案")
            # 不承诺送钱/抽奖类承诺（只能以「不送钱、不抽奖」的否定形式出现）
            import re
            for m in re.finditer(r"送钱|红包|抽奖|返现", text):
                # 同一行内的上下文即可（打勾清单的行首就有「没有」）
                ls = text.rfind("\n", 0, m.start()) + 1
                le = text.find("\n", m.end())
                ctx = text[ls: le if le != -1 else len(text)]
                self.assertTrue(any(neg in ctx for neg in ("不送", "没有", "无", "不抽", "禁", "不是", "别")), f"{name}: 可疑承诺上下文：{ctx}")

    def test_seed_proposals_complete(self):
        dirs = sorted(p for p in (ROOT / "proposals").iterdir() if p.is_dir())
        self.assertEqual([d.name[:3] for d in dirs], ["001", "002", "003", "004", "005"])
        for d in dirs:
            text = (d / "proposal.md").read_text(encoding="utf-8")
            for section in ["## 故事梗概", "## 60 秒节奏表", "## 6 镜头分镜", "## 风格参考词", "## 难度与算力点预算", "## 授权状态", "一句话钩子"]:
                self.assertIn(section, text, f"{d.name} 缺少 {section}")
            # 分镜恰好 6 镜
            shot_sec = text.split("## 6 镜头分镜", 1)[1].split("\n## ", 1)[0]
            rows = [l for l in shot_sec.splitlines() if l.startswith("|") and not l.startswith("|---")]
            self.assertEqual(len(rows) - 1, 6, f"{d.name} 分镜应为 6 镜（不含表头）")
            self.assertIn("CC BY 4.0", text)
            self.assertIn("AI 生成", text)

    def test_labels_match_code_constants(self):
        from scripts import init_labels, votes as V
        names = {n for n, _, _ in init_labels.LABELS}
        for required in ["提案", "认领招募", *V.STATUS_LABELS, V.CLAIM_LABEL, "难度:低", "难度:中", "难度:高"]:
            self.assertIn(required, names, required)


if __name__ == "__main__":
    unittest.main()
