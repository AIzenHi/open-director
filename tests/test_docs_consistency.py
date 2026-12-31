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
        self.assertEqual(CFG.default_vote, 1)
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
        raw.update({"daily_vouchers": 5, "default_vote": 2, "vote_max_per_comment": 4, "per_proposal_vote_cap": 25, "threshold": 60,
                    "monthly_slots": 3, "claim_lock_days": 9, "claim_extension_days": 5, "season_weeks": 2, "season_days": 14})
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps(raw), encoding="utf-8")
            alt = load_config(p)
            ph = doc_phrases(alt)
            self.assertEqual(ph["daily"], "每人每天 5 张")
            self.assertEqual(ph["default_vote"], "默认投 2 张")
            self.assertEqual(ph["per_comment"], "单条评论投 1–4 张")
            self.assertEqual(ph["cap"], "每人同一提案最多 25 张")
            self.assertEqual(ph["threshold"], "60 券")
            self.assertEqual(ph["slots"], "每月 3 部")
            self.assertEqual(ph["lock"], "9 天")
            self.assertEqual(ph["extension"], "顺延 5 天")
            self.assertEqual(ph["season"], "2 周（14 天）一季")
            # 账本本身也用这份 config：默认票数跟着变
            from scripts.votes import Ledger, parse_command
            from scripts.config import parse_dt
            ledger = Ledger(alt)
            ledger.ensure_proposal(1, title="t", labels=["提案", "状态:征集中"])
            from scripts.votes import Comment as _C
            c = _C(id=1, author="u", body="投票", created_at="2026-12-31T09:00:00+08:00")
            r = ledger.process_comment(1, c, "2026-12-31T09:10:00+08:00")
            self.assertEqual(r.counted, 2)  # 不写数字时投 default_vote=2 张
            self.assertEqual(parse_command("投票", alt.default_vote).amount, 2)

    def test_no_hardcoded_rule_numbers_in_code(self):
        # 规则数值只应出现在 config.json；脚本里不应出现「threshold = 50」这类硬编码
        import re
        for name in ("votes.py", "config.py", "build_site.py", "update_ledger.py", "init_labels.py", "init_issues.py"):
            src = (ROOT / "scripts" / name).read_text(encoding="utf-8")
            self.assertNotRegex(src, r"threshold\s*=\s*50\b", name)
            self.assertNotRegex(src, r"daily_vouchers\s*=\s*3\b", name)
            self.assertNotRegex(src, r"monthly_slots\s*=\s*2\b", name)
            self.assertNotRegex(src, r"claim_lock_days\s*=\s*7\b", name)
            self.assertNotRegex(src, r"claim_extension_days\s*=\s*7\b", name)
            self.assertNotRegex(src, r"DEFAULT_VOTE\s*=", name)  # 默认票数从 config.json 的 default_vote 读
            # 展厅/机器人文案里不写死规则数字（只允许出现在注释与 data-* 解析里）
        site_src = (ROOT / "scripts" / "build_site.py").read_text(encoding="utf-8")
        code_only = "\n".join(l for l in site_src.splitlines() if not l.lstrip().startswith("#"))
        for bad in ("锁定 7 天", "锁定 {7}", "默认投 1 张", "默认 1 张", "再 7 天", "免费获得 3 张", "投 1–3 张", "最多 20 张", "门槛 50"):
            self.assertNotIn(bad, code_only, f"build_site.py 里写死了规则文案：{bad}")
        votes_src = (ROOT / "scripts" / "votes.py").read_text(encoding="utf-8")
        # 回执/统计区文案里不能出现写死的天数/张数（用 cfg 拼）
        for bad in ("锁定 7 天", "再 7 天", "默认投 1 张", "每人每天 3 张"):
            self.assertNotIn(bad, votes_src, f"votes.py 里写死了规则文案：{bad}")

    def test_build_site_rule_texts_use_cfg(self):
        # 展厅详情/底部规则里的每个规则数字都来自 rules（快照或 config），用一组改动过的 config 验证
        import json as _json, subprocess, tempfile
        alt = _json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        alt.update({"claim_lock_days": 11, "claim_extension_days": 3, "vote_max_per_comment": 6, "default_vote": 2,
                    "daily_vouchers": 4, "per_proposal_vote_cap": 33, "season_weeks": 6, "season_days": 42, "monthly_slots": 3, "threshold": 77})
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "config.json"
            cp.write_text(_json.dumps(alt, ensure_ascii=False), encoding="utf-8")
            out = Path(td) / "_site"
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_site.py"), "--out", str(out),
                                "--snapshot", str(Path(td) / "none.json"), "--config", str(cp)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
            self.assertEqual(r.returncode, 0, r.stderr)
            h = (out / "index.html").read_text(encoding="utf-8")
        for want in ("锁定 11 天", "再 3 天", "投 1–6 张", "默认 2 张", "免费获得 <strong>4 张</strong>", "最多 <strong>33 张</strong>",
                     "每 6 周（42 天）一季", "每月最多 3 部", "门槛（77 券）", "77 券", "+ 3 天"):
            self.assertIn(want, h, want)
        # 旧的写死数字不应再出现在规则文案里
        self.assertNotIn("锁定 7 天", h)
        self.assertNotIn("每月最多 2 部", h)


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
        # R2-N2：直接断言目标串（不再用自我替换式断言）
        self.assertIn("机器人**绝不自动改动**", GOV)
        for label in ("`状态:征集中`", "`状态:冲刺开机`", "`状态:已认领`", "`状态:试映中`", "`状态:已上映`", "`状态:休眠`", "`状态:未过审`"):
            self.assertIn(label, GOV, f"GOVERNANCE 状态表/正文缺少真实标签名 {label}")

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

    def test_n2_cross_season_wording_is_consistent(self):
        # N2：门槛看有效券数（全周期累计、撤回才扣减），换季不掉冲刺；「本季新投」只作展示
        for needle in [
            "有效券数",
            "已投出的券永不清零",
            "换季不掉冲刺",
            "本季新投",
            "**保留券数进入下期**",
        ]:
            self.assertIn(needle, GOV, f"GOVERNANCE 缺少 N2 口径：{needle}")
        for needle in [
            "保留券数进入下期",
            "已投出的券永不因换季清零",
            "有效券数",
            "换季只清个人手里**未投出**的余额",
        ]:
            self.assertIn(needle, README, f"README 缺少 N2 口径：{needle}")
        # 旧的自相矛盾说法已删掉
        self.assertNotIn("提案的「当前券数」按本季计", GOV)
        self.assertNotIn("重新计提案的本季券数", GOV)
        self.assertNotIn("保留热度进入下期", README)
        self.assertNotIn("保留热度进入下期", GOV)

    def test_command_alias_table_matches_code(self):
        # N4/N5：指令别名全表写进 README 与 GOVERNANCE，且与 scripts/votes.py 的 COMMAND_ALIASES 一致
        from scripts.votes import COMMAND_ALIASES
        for kind, words in COMMAND_ALIASES:
            for w in words:
                self.assertIn(w, README, f"README 指令速查缺少别名 {w}（{kind}）")
                self.assertIn(w, GOV, f"GOVERNANCE 指令表缺少别名 {w}（{kind}）")
        # 「确认」「顺延」单独出现不是指令，文档要写清
        self.assertIn("单独的「确认」不算指令", GOV)
        self.assertIn("「确认」「顺延」这类日常词", README)
        # 顺延基准写清
        self.assertIn("max(批准时间, 原截止时间) + 7 天", GOV)
        self.assertIn("新截止 = max(批准时间, 原截止) + 7 天", README)

    def test_b3_progress_and_confirm_rules_documented(self):
        for needle in ["什么算「明确进度」", "不自动释放的情况", "既没有确认、也没有任何有效进度",
                       "锁定期内交过有效进度（含样片链接）的认领", "主理人已 `/confirm @导演` 的认领"]:
            self.assertIn(needle, GOV, f"GOVERNANCE 缺少 B3 口径：{needle}")
        for needle in ["到期**未交样片或明确进度**才自动释放", "有进度的认领不会再被自动释放", "确认后同样不再受锁定期约束"]:
            self.assertIn(needle, README, f"README 缺少 B3 口径：{needle}")

    def test_b2_ledger_and_pages_flow_documented(self):
        for needle in ["落盘与展厅刷新", "workflow_dispatch", "内容没变不提交", "actions: write"]:
            self.assertIn(needle, GOV, f"GOVERNANCE 缺少 B2 口径：{needle}")
        for needle in ["workflow_dispatch", "内容有变才提交", "init_issues.py", "全局回放"]:
            self.assertIn(needle, README, f"README 缺少 B2/初始化说明：{needle}")
        self.assertTrue((ROOT / "data" / "ledger.json").exists())

    def test_r2_b1_redline_isolation_documented(self):
        # R2-B1：UGC 红线隔离与「红线待改」标签写进 GOVERNANCE / README / AGENTS
        for needle in ["红线待改", "UGC 红线隔离", "整条隔离", "不进 `data/snapshot.json`", "复检", "拒绝写入"]:
            self.assertIn(needle, GOV, f"GOVERNANCE 缺少 R2-B1 说明：{needle}")
        for needle in ["红线待改", "UGC 红线隔离", "整条不写进 `data/snapshot.json`", "纵深兜底", "红线隔离演练"]:
            self.assertIn(needle, README, f"README 缺少 R2-B1 说明：{needle}")
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in ["红线待改", "compute_quarantine", "trigger_comment_id"]:
            self.assertIn(needle, agents, f"AGENTS 缺少：{needle}")

    def test_r2_b2_reaction_budget_documented(self):
        for needle in ["只给本次触发的那条有效投票/撤回评论", "不重发历史 reaction"]:
            self.assertIn(needle, GOV, f"GOVERNANCE 缺少 R2-B2 说明：{needle}")
        self.assertIn("👍 只点给触发评论", README)

    def test_r2_n3_n4_n5_n6_docs(self):
        # N3b「导演认领中」确认后摘掉
        self.assertIn("主理人 `/confirm` 确认后自动摘掉", GOV)
        self.assertIn("`导演认领中`：锁定期内有活跃认领、且**还没被主理人 `/confirm`** 时由机器人挂上", GOV)
        # N4a 撤回与上限口径统一：删掉「撤回会清零你在该提案的累计」，写明只扣减本季
        self.assertNotIn("撤回会清零你在该提案的累计", GOV)
        self.assertIn("撤回本季券后，你在该提案的累计按撤回后剩余的券数计算", GOV)
        # N4c README Mermaid 不再有 ledger.json → build_site 的假连线
        self.assertNotIn("L --> B[scripts/build_site.py]", README)
        # N5 新事件写进 GOVERNANCE/README；自循环说明
        self.assertIn("`issue_comment` 监听 created / edited / deleted", GOV)
        self.assertIn("`issues` 监听 edited / labeled / unlabeled / opened / reopened", GOV)
        self.assertIn("github-actions[bot]", GOV)
        self.assertIn("issue_comment`（created / edited / deleted）与 `issues`（edited / labeled / unlabeled / opened / reopened）", README)
        # N6 竞争认领操作路径写清
        self.assertIn("先到先得可以被主理人公开裁决推翻", GOV)
        # N7 上线前检查清单（Pages source / main 可直推 / 闭环演练）
        for needle in ["上线前检查清单", "Source 选 **GitHub Actions**", "不要给 `main` 开「必须走 PR / 必须通过状态检查」的规则", "红线隔离演练"]:
            self.assertIn(needle, README)
        # 共创者数据来源
        self.assertIn("data/contributors.json", README)
        self.assertIn("data/contributors.json", GOV)

    def test_shot_durations_sum_to_target(self):
        # R2-N4d：六镜头分镜时长相加 = 目标时长（001-003 60 秒，004-005 30 秒）
        import re as _re
        expect = {"001": 60, "002": 60, "003": 60, "004": 30, "005": 30}
        for d in sorted(p for p in (ROOT / "proposals").iterdir() if p.is_dir()):
            text = (d / "proposal.md").read_text(encoding="utf-8")
            shot_sec = text.split("## 6 镜头分镜", 1)[1].split("\n## ", 1)[0]
            rows = [l for l in shot_sec.splitlines() if _re.match(r"^\|\s*[1-6]\s*\|", l)]
            self.assertEqual(len(rows), 6, d.name)
            total = 0
            for r in rows:
                cells = [c.strip() for c in r.strip().strip("|").split("|")]
                m = _re.search(r"(\d+)\s*s", cells[1])
                self.assertIsNotNone(m, f"{d.name} 第 {cells[0]} 镜缺时长：{cells[1]}")
                total += int(m.group(1))
            self.assertEqual(total, expect[d.name[:3]], f"{d.name} 分镜时长合计 {total}s ≠ {expect[d.name[:3]]}s")

    def test_n6_no_known_typos(self):
        p004 = (ROOT / "proposals" / "004-会唱歌的旧收音机" / "proposal.md").read_text(encoding="utf-8")
        self.assertNotIn("旋律旋律", p004)
        self.assertIn("旋律响起", p004)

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
