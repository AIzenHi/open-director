"""种子提案 Issue 初始化脚本（scripts/init_issues.py）测试：解析、slug 注释、幂等判断、--dry-run。"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, ROOT  # noqa: E402

from scripts import init_issues as I  # noqa: E402

SCRIPT = ROOT / "scripts" / "init_issues.py"


class TestInitIssues(unittest.TestCase):
    def test_builds_five_specs_from_proposals(self):
        specs = I.build_issue_specs()
        self.assertEqual(len(specs), 5)
        slugs = [s["slug"] for s in specs]
        self.assertEqual(slugs, sorted(slugs))
        self.assertTrue(slugs[0].startswith("001-"))
        for s in specs:
            self.assertTrue(s["title"].startswith("提案："), s["title"])
            self.assertNotRegex(s["title"], r"^提案：\d{3}", "标题里不应带编号前缀")
            self.assertEqual(s["labels"][:2], ["提案", "状态:征集中"])
            self.assertIn(f"难度:{s['difficulty']}", s["labels"])
            self.assertIn(s["difficulty"], ("低", "中", "高"))
            # 正文带 slug 注释（展厅靠它挂票）+ 提案原文
            self.assertIn(f"<!-- slug: {s['slug']} -->", s["body"])
            self.assertIn("## 6 镜头分镜", s["body"])
            self.assertIn("一句话钩子", s["body"])

    def test_titles_and_difficulties(self):
        by_slug = {s["slug"][:3]: s for s in I.build_issue_specs()}
        self.assertEqual(by_slug["001"]["title"], "提案：雨的第七种写法")
        self.assertEqual(by_slug["002"]["title"], "提案：最后一班渡轮")
        self.assertEqual(by_slug["003"]["title"], "提案：失物招领处的哑巴钟")
        self.assertEqual(by_slug["004"]["title"], "提案：会唱歌的旧收音机")
        self.assertEqual(by_slug["005"]["title"], "提案：先别叫醒月亮")
        self.assertEqual({k: v["difficulty"] for k, v in by_slug.items()}, {"001": "中", "002": "中", "003": "低", "004": "中", "005": "高"})

    def test_idempotent_detection(self):
        specs = I.build_issue_specs()
        existing = [{"number": 12, "title": "别的标题", "body": "正文\n<!-- slug: 001-雨的第七种写法 -->\n"}]
        self.assertEqual(I.is_already_created(specs[0], existing), 12)
        self.assertIsNone(I.is_already_created(specs[1], existing))
        # 也按标题兜底
        existing2 = [{"number": 13, "title": specs[1]["title"], "body": "没有 slug 注释"}]
        self.assertEqual(I.is_already_created(specs[1], existing2), 13)

    def test_dry_run_cli_no_network(self):
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
        env["PYTHONUTF8"] = "1"
        r = subprocess.run([sys.executable, str(SCRIPT), "--dry-run"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        for t in ["提案：雨的第七种写法", "提案：最后一班渡轮", "提案：失物招领处的哑巴钟", "提案：会唱歌的旧收音机", "提案：先别叫醒月亮"]:
            self.assertIn(t, r.stdout)
        self.assertIn("共 5 个种子提案 Issue", r.stdout)
        self.assertNotIn("gh issue create --repo", r.stdout)

    def test_issue_body_would_map_back_to_snapshot(self):
        # 用 init_issues 生成的正文当 Issue 正文，build_snapshot 能抽出 slug 并映射回种子提案
        from scripts.update_ledger import extract_slug
        from scripts.update_ledger import build_snapshot
        from scripts import votes as V
        specs = I.build_issue_specs()
        self.assertEqual(extract_slug(specs[0]["body"]), "001-雨的第七种写法")
        ledger = V.Ledger(CFG)
        issues = {}
        for i, s in enumerate(specs, start=1):
            issues[i] = {"number": i, "title": s["title"], "html_url": f"https://github.com/{CFG.repo}/issues/{i}",
                         "user": "AIzenHi", "body": s["body"], "labels": list(s["labels"]), "comments": []}
            ledger.ensure_proposal(i, title=s["title"], url=issues[i]["html_url"], labels=s["labels"])
        snap = build_snapshot(CFG, ledger, issues, "2026-12-31T12:00:00+08:00", [])
        self.assertEqual([p["slug"] for p in snap["proposals"]], [s["slug"] for s in specs])
        self.assertTrue(all(p["votes"] == 0 for p in snap["proposals"]))


if __name__ == "__main__":
    unittest.main()
