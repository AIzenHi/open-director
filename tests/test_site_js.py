"""B4：展厅内联 JS 的真实交互测试（Node 22 + tests/js/filter_harness.js 最小 DOM mock，无第三方依赖）。

覆盖：
- 点「难度:低」只剩 003（旧 bug：画幅/难度共用一个容器，点难度会把 5 张全滤没）；
- 点「竖屏」再切难度：画幅选择不被清空、两个条件叠加；
- 状态筛选「冲刺开机 / 招募导演 / 已上映」与独立 oracle 一致；
- 排序、风格下拉、搜索、详情弹层开关。

Node 不在环境里时，用同源 Python 断言兜底（结构层面检查容器已拆分、每个 pill 都在自己的容器里），
并明确打印 skip 原因；CI 的 ubuntu runner 自带 Node，会真正执行 JS 行为测试。
"""
from __future__ import annotations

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
from _util import ROOT  # noqa: E402

HARNESS = ROOT / "tests" / "js" / "filter_harness.js"
BUILD = ROOT / "scripts" / "build_site.py"


def _build(out_dir: Path, snapshot: Path | None = None, now: str | None = None) -> Path:
    cmd = [sys.executable, str(BUILD), "--out", str(out_dir)]
    if snapshot is not None:
        cmd += ["--snapshot", str(snapshot)]
    if now:
        cmd += ["--now", now]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    return out_dir / "index.html"


def _run_harness(index_html: Path) -> dict:
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    r = subprocess.run(["node", str(HARNESS), str(index_html)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, env=env)
    out = (r.stdout or "").strip().splitlines()
    data = json.loads(out[-1]) if out else {}
    data["_returncode"] = r.returncode
    data["_stderr"] = (r.stderr or "")[-800:]
    return data


class TestSiteJsStructure(unittest.TestCase):
    """不依赖 Node 的结构断言：画幅与难度必须是两个各自独立的容器。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.html_text = _build(Path(cls.tmp.name) / "_site").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_orient_and_difficulty_are_separate_containers(self):
        self.assertIn('id="f-orient"', self.html_text)
        self.assertIn('id="f-diff"', self.html_text)
        self.assertNotIn('id="f-extra"', self.html_text)
        # 画幅容器里只有 3 个 pill（不限/竖屏/横屏），难度容器里只有 4 个（不限/低/中/高）
        def pills_in(container_id: str) -> list[str]:
            m = re.search(rf'<div class="filter-row" id="{container_id}">(.*?)</div>', self.html_text, re.S)
            self.assertIsNotNone(m, container_id)
            return re.findall(r'class="pill[^"]*" data-v="([^"]+)"', m.group(1))
        self.assertEqual(pills_in("f-orient"), ["all", "vertical", "horizontal"])
        self.assertEqual(pills_in("f-diff"), ["all", "低", "中", "高"])
        self.assertEqual(pills_in("f-status")[:2], ["all", "sprint"])
        self.assertIn("recruiting", pills_in("f-status"))
        self.assertIn("released", pills_in("f-status"))

    def test_js_binds_three_distinct_groups(self):
        self.assertIn("bindGroup('f-status', 'status')", self.html_text)
        self.assertIn("bindGroup('f-orient', 'orient')", self.html_text)
        self.assertIn("bindGroup('f-diff', 'diff')", self.html_text)
        self.assertNotIn("bindGroup('f-extra'", self.html_text)

    def test_cards_carry_filter_attributes(self):
        cards = re.findall(r'<article class="card"[^>]*>', self.html_text)
        self.assertEqual(len(cards), 5)
        for c in cards:
            for attr in ("data-status=", "data-rec=", "data-released=", "data-orient=", "data-diff=", "data-dur=", "data-votes=", "data-rank=", "data-search="):
                self.assertIn(attr, c)


@unittest.skipUnless(shutil.which("node"), "环境里没有 node，跳过 JS 交互行为测试（结构断言见 TestSiteJsStructure）")
class TestSiteJsBehaviour(unittest.TestCase):
    """Node 22 实跑页面内联脚本：这是 B4 的回归测试。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.index = _build(Path(cls.tmp.name) / "_site")
        cls.result = _run_harness(cls.index)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_harness_runs_and_all_checks_pass(self):
        r = self.result
        self.assertEqual(r.get("_returncode"), 0, r.get("_stderr") or json.dumps(r, ensure_ascii=False)[:800])
        self.assertTrue(r.get("ok"), [c for c in r.get("checks", []) if not c["ok"]])
        self.assertGreaterEqual(r.get("total", 0), 30)

    def _check(self, prefix: str) -> dict:
        hits = [c for c in self.result.get("checks", []) if c["name"].startswith(prefix)]
        self.assertTrue(hits, f"harness 缺少以「{prefix}」开头的断言；现有：{[c['name'] for c in self.result.get('checks', [])][:60]}")
        self.assertTrue(any(c["ok"] for c in hits), f"{prefix} 失败：{[c.get('detail') for c in hits if not c.get('ok')]}")
        return hits[0]

    def test_specific_b4_regressions(self):
        for prefix in (
            "难度:低 → 只剩 003",
            "点难度:低 后高亮只在 f-diff 上",
            "画幅筛选没被污染（f-orient 仍是 all）",
            "竖屏 + 难度中 → 只剩 001",
            "竖屏选择仍保持高亮",
            "难度:低（数据驱动）",
            "竖屏 + 难度中（数据驱动）",
            "冲刺开机不含已认领的 004（即便券超门槛）",
            "冲刺 + 难度中 = oracle",
            "冲刺 + 横屏 = oracle",
            "招募导演命中未认领的 001、不含已认领的 004",
            "已上映包含 004，且都是 data-released=1 的卡",
            "点 data-open → 详情弹层打开并有内容",
        ):
            self._check(prefix)

    def test_status_filters_match_independent_oracle(self):
        seen = 0
        for c in self.result.get("checks", []):
            if c["name"].startswith("状态筛选 "):
                seen += 1
                self.assertTrue(c["ok"], f"{c['name']} → {c.get('detail')}")
        self.assertGreaterEqual(seen, 12, "六种状态各两条（oracle 一致 + 数量正确）")

    def test_recruiting_semantics_is_unclaimed_side(self):
        # R2-N1 回归：未认领时「招募导演」应显示全部 5 张种子；不能是「有活跃认领的卡」
        hit = self._check("离线种子（全部未认领）→ 招募导演显示全部 5 张")
        self.assertTrue(hit["ok"])
        self.assertTrue(self._check("招募导演不包含已认领（claimed）的卡")["ok"])


@unittest.skipUnless(shutil.which("node"), "环境里没有 node")
class TestSiteJsBehaviourWithSnapshot(unittest.TestCase):
    """带真实快照（tests/fixtures/snapshot-demo.json：001 冲刺 54 票、003 已认领+认领中、005 休眠）再跑一遍。

    harness 的期望值全部由当前 HTML 的卡片 data-* 属性现算（oracle），所以带快照时也必须
    **全部断言通过**（returncode==0 且 ok is True），没有任何豁免名单。
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.index = _build(Path(cls.tmp.name) / "_site", snapshot=ROOT / "tests" / "fixtures" / "snapshot-demo.json",
                           now="2026-12-31T12:00:00+08:00")
        cls.html_text = cls.index.read_text(encoding="utf-8")
        cls.result = _run_harness(cls.index)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_snapshot_card_attributes(self):
        # 冲刺区有 001 大卡；003 已被认领且主理人确认 → 不在招募导演里（data-rec=0）；
        # 001 冲刺中且无人认领 → 仍在招募导演（data-rec=1）；002/004 未认领 → data-rec=1。
        self.assertEqual(self.html_text.count('class="sprint-card"'), 1)
        cards = {m.group(1): m.group(0) for m in re.finditer(r'<article class="card" data-id="([^"]+)"[^>]*>', self.html_text)}
        self.assertIn('data-status="sprint"', cards["001"])
        self.assertIn('data-rec="1"', cards["001"])
        self.assertIn('data-status="claimed"', cards["003"])
        self.assertIn('data-rec="0"', cards["003"])
        self.assertIn('data-rec="1"', cards["002"])
        self.assertIn('data-rec="1"', cards["004"])
        self.assertIn('data-status="dormant"', cards["005"])

    def test_filters_with_snapshot_data_all_pass(self):
        r = self.result
        self.assertEqual(r.get("_returncode"), 0, r.get("_stderr") or json.dumps([c for c in r.get("checks", []) if not c["ok"]], ensure_ascii=False)[:800])
        self.assertIs(r.get("ok"), True, [c for c in r.get("checks", []) if not c.get("ok")])
        self.assertGreaterEqual(r.get("total", 0), 60)
        self.assertEqual(r.get("failed"), 0)

    def test_no_allowlist_anywhere_in_this_file(self):
        # R2-N2：不许再有豁免名单（allowlist）；快照测试必须真断言
        src = Path(__file__).read_text(encoding="utf-8")
        # 拆分字面量，避免这条防回归断言自己命中自己
        self.assertNotIn("allowed_" + "prefixes", src)
        self.assertNotIn("un" + "expected", src)

    def _check(self, prefix: str) -> dict:
        hits = [c for c in self.result.get("checks", []) if c["name"].startswith(prefix)]
        self.assertTrue(hits, f"带快照 harness 缺少以「{prefix}」开头的断言")
        self.assertTrue(any(c["ok"] for c in hits), f"{prefix} 失败：{[c.get('detail') for c in hits if not c.get('ok')]}")
        return hits[0]

    def test_snapshot_b4_and_recruiting_regressions(self):
        for prefix in (
            "难度:低 → 只剩 003",
            "点难度:低 后高亮只在 f-diff 上",
            "竖屏 + 难度中 → 只剩 001",
            "难度:低（数据驱动）",
            "竖屏 + 难度中（数据驱动）",
            "招募导演初始结果 = oracle（rec=1 的卡）",
            "招募导演不包含已认领（claimed）的卡",
            "风格=奇幻/轻悬疑 → 只剩 003",
            "搜索「渡轮」→ 只剩 002",
        ):
            self._check(prefix)
        # 带快照时 003 已认领（rec=0）→ 招募导演只剩 001/002/004/005（由 HTML 卡片 data-rec 独立算出）
        rec_ids = set(self._rec_visible_from_oracle())
        self.assertEqual(rec_ids, {"001", "002", "004", "005"})
        self.assertNotIn("003", rec_ids)

    def _rec_visible_from_oracle(self) -> list[str]:
        # 独立从 HTML 卡片属性计算「招募导演」应有结果：data-rec=1
        return [m.group(1) for m in re.finditer(r'<article class="card" data-id="([^"]+)"[^>]*data-rec="1"', self.html_text)]


if __name__ == "__main__":
    unittest.main()
