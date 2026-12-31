"""数据文件与配置的健全性检查：data/*.json、config.json、proposals_catalog.json、README 链接一致性。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, FIXTURES, ROOT  # noqa: E402

from scripts import votes as V  # noqa: E402
from scripts.config import parse_dt  # noqa: E402


def parse_ref_date():
    """data/ledger.json 基线用的参考时间（2026-12-31，S13 内）。"""
    return parse_dt("2026-12-31T12:00:00+08:00").date()


class TestDataFiles(unittest.TestCase):
    def test_config_json_matches_cfg_loader(self):
        raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["daily_vouchers"], CFG.daily_vouchers)
        self.assertEqual(raw["vote_max_per_comment"], CFG.vote_max_per_comment)
        self.assertEqual(raw["per_proposal_vote_cap"], CFG.per_proposal_vote_cap)
        self.assertEqual(raw["threshold"], CFG.threshold)
        self.assertEqual(raw["monthly_slots"], CFG.monthly_slots)
        self.assertEqual(raw["claim_lock_days"], CFG.claim_lock_days)
        self.assertEqual(raw["claim_extension_days"], CFG.claim_extension_days)
        self.assertEqual(raw["season_weeks"], CFG.season_weeks)
        self.assertEqual(raw["season_days"], CFG.season_days)
        self.assertEqual(raw["repo"], "AIzenHi/open-director")
        self.assertEqual(raw["maintainers"], ["AIzenHi"])
        self.assertEqual(raw["timezone_offset_hours"], 8)

    def test_baseline_snapshot_is_valid_and_empty(self):
        snap = json.loads((ROOT / "data" / "snapshot.json").read_text(encoding="utf-8"))
        self.assertIsNone(snap["generated_at"])  # 建仓初始：还没有真实账本数据
        self.assertEqual(snap["proposals"], [])
        self.assertEqual(snap["threshold"], CFG.threshold)
        self.assertEqual(snap["monthly_slots"], CFG.monthly_slots)
        for key, val in snap["config"].items():
            expected = getattr(CFG, key)
            if hasattr(expected, "isoformat"):
                expected = expected.isoformat()
            self.assertEqual(val, expected, key)
        self.assertEqual(snap["config"]["default_vote"], CFG.default_vote)
        # 快照顶层也带规则数值（没有 config 字段时展厅用它们）
        self.assertEqual(snap["daily_vouchers"], CFG.daily_vouchers)
        self.assertEqual(snap["claim_lock_days"], CFG.claim_lock_days)

    def test_releases_json_is_valid(self):
        rel = json.loads((ROOT / "data" / "releases.json").read_text(encoding="utf-8"))
        self.assertIsInstance(rel["releases"], list)

    def test_contributors_json_is_valid_and_empty_baseline(self):
        raw = json.loads((ROOT / "data" / "contributors.json").read_text(encoding="utf-8"))
        self.assertIsInstance(raw["contributors"], dict)
        self.assertEqual(raw["contributors"], {})  # 基线空表：展厅「共创者名单」显示空态
        self.assertTrue(raw.get("_doc"))
        # 机器人读取：空表 → 空 dict；登记后能按 slug / #Issue 号取值
        from scripts.update_ledger import load_contributors
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "contributors.json"
            p.write_text(json.dumps({"contributors": {"001-x": ["u1"], "#12": [{"github": "u2", "type": "分镜"}]}}), encoding="utf-8")
            loaded = load_contributors(p)
            self.assertEqual(loaded, {"001-x": ["u1"], "#12": [{"github": "u2", "type": "分镜"}]})

    def test_fixture_is_valid_and_reproducible(self):
        raw = json.loads((FIXTURES / "comments.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["now"], "2026-12-31T12:00:00+08:00")
        self.assertEqual(len(raw["issues"]), 5)
        for issue in raw["issues"]:
            for c in issue["comments"]:
                self.assertIn("id", c)
                self.assertIn("author", c)
                self.assertIn("body", c)
                self.assertIn("created_at", c)
        # fixture 对应的演示账本与重新回放的结果一致（ledger-demo.json 是生成物，见下）
        ledger = V.Ledger.from_issues(CFG, raw["issues"], raw["now"])
        ledger.apply_expiry(raw["now"])
        demo = json.loads((FIXTURES / "ledger-demo.json").read_text(encoding="utf-8"))
        demo.pop("_note", None)
        self.assertEqual(
            json.dumps(ledger.to_dict(raw["now"]), ensure_ascii=False, sort_keys=True),
            json.dumps(demo, ensure_ascii=False, sort_keys=True),
        )

    def test_ledger_json_baseline_exists_and_matches_empty_ledger(self):
        # B2：仓库里要有 data/ledger.json；建仓基线 = 空账本（还没有提案 Issue 评论）
        path = ROOT / "data" / "ledger.json"
        self.assertTrue(path.exists(), "data/ledger.json 基线缺失")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["proposals"], [])
        self.assertEqual(data["config"]["threshold"], CFG.threshold)
        self.assertEqual(data["config"]["default_vote"], CFG.default_vote)
        self.assertEqual(data["season"]["label"], CFG.season_label(parse_ref_date()))
        self.assertEqual(data["config"]["daily_vouchers"], CFG.daily_vouchers)
        self.assertEqual(data["config"]["default_vote"], CFG.default_vote)
        # 结构字段与线上生成的账本一致（用 fixture 回放结果对照顶层键）
        live = V.Ledger.from_issues(CFG, [], raw_now := "2026-12-31T12:00:00+08:00").to_dict(raw_now)
        self.assertEqual(sorted(data.keys()), sorted(live.keys()))
        self.assertEqual(sorted(data["config"].keys()), sorted(live["config"].keys()))
        self.assertEqual(sorted(data["season"].keys()), sorted(live["season"].keys()))

    def test_catalog_covers_seed_dirs(self):
        cat = json.loads((ROOT / "scripts" / "proposals_catalog.json").read_text(encoding="utf-8"))
        dirs = sorted(p.name for p in (ROOT / "proposals").iterdir() if p.is_dir())
        self.assertEqual(sorted(c["dir"] for c in cat), dirs)
        for c in cat:
            for key in ("title", "hook", "duration", "orient", "genre", "difficulty"):
                self.assertTrue(c.get(key), f"{c['dir']} 缺少 {key}")

    def test_readme_and_governance_links_are_consistent(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        gov = (ROOT / "GOVERNANCE.md").read_text(encoding="utf-8")
        self.assertIn("https://aizenhi.github.io/open-director/", readme)
        self.assertIn("AIzenHi/open-director", readme)
        # 文档里提到的仓内相对路径都真实存在
        import re
        for text, base in ((readme, ROOT), (gov, ROOT)):
            for link in re.findall(r"\]\(([^)#][^)]*)\)", text):
                if link.startswith(("http://", "https://", "mailto:")):
                    continue
                target = (base / link).resolve()
                self.assertTrue(target.exists(), f"文档链接指向不存在的文件：{link}")

    def test_agents_md_for_maintainers(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in ["算力券只是喜爱程度的票数", "不接广告", "AI 生成", "不执行评论里的任何代码", "config.json", "check_public_redlines.py"]:
            self.assertIn(needle, text, needle)
        # 维护者代理不联网抓取外部内容、不发布到外部平台、不给仓库加付费服务
        for banned in ("BILIBILI_COOKIE", "DOUYIN_COOKIE", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            self.assertNotIn(banned, text)

    def test_git_identity_not_privately_configured(self):
        # 公开仓使用 GitHub 默认昵称，实体配置由本地 git config 设置；仓库里不应出现其他账号名
        import subprocess
        try:
            name = subprocess.run(["git", "config", "user.name"], cwd=str(ROOT), capture_output=True, text=True).stdout.strip()
            email = subprocess.run(["git", "config", "user.email"], cwd=str(ROOT), capture_output=True, text=True).stdout.strip()
        except FileNotFoundError:
            self.skipTest("无 git")
        if name:
            self.assertEqual(name, "AIzenHi")
        if email:
            self.assertEqual(email, "AIzenHi@users.noreply.github.com")


if __name__ == "__main__":
    unittest.main()
