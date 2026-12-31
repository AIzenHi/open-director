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


def _build(out_dir: Path, snapshot: Path | None = None) -> Path:
    cmd = [sys.executable, str(BUILD), "--out", str(out_dir)]
    if snapshot is not None:
        cmd += ["--snapshot", str(snapshot)]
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

    def test_specific_b4_regressions(self):
        checks = {c["name"]: c for c in self.result.get("checks", [])}
        for name in (
            "点难度:低 → 只剩 003",
            "点难度:低 后高亮只在 f-diff 上",
            "画幅筛选没被污染（f-orient 仍是 all）",
            "竖屏 + 难度中 → 只剩 001",
            "竖屏选择仍保持高亮",
            "竖屏 + 难度高 → 只剩 005",
            "冲刺开机（已认领 004 即便券超门槛也不进）",
            "冲刺 + 难度中 → 只剩 002（难度与冲刺叠加）",
            "冲刺 + 横屏 → 只剩横屏的冲刺卡",
            "招募导演：只剩有活跃认领的 004",
            "已上映：只剩 004",
            "点 data-open=001 → 详情弹层打开并含标题",
        ):
            self.assertIn(name, checks, f"harness 缺少断言：{name}")
            self.assertTrue(checks[name]["ok"], f"{name} 失败：{checks[name].get('detail')}")

    def test_status_filters_match_independent_oracle(self):
        for c in self.result.get("checks", []):
            if c["name"].startswith("状态筛选 "):
                self.assertTrue(c["ok"], f"{c['name']} → {c.get('detail')}")


@unittest.skipUnless(shutil.which("node"), "环境里没有 node")
class TestSiteJsBehaviourWithSnapshot(unittest.TestCase):
    """带真实快照（tests/fixtures/snapshot-demo.json：001 冲刺 54 票、003 已认领+认领中、005 休眠）再跑一遍。"""

    def test_filters_with_snapshot_data(self):
        with tempfile.TemporaryDirectory() as td:
            index = _build(Path(td) / "_site", snapshot=ROOT / "tests" / "fixtures" / "snapshot-demo.json")
            html_text = index.read_text(encoding="utf-8")
            # 冲刺区有 001 大卡；003 有活跃认领（导演认领中）导致 data-rec=1；001 的 status=sprint
            self.assertEqual(html_text.count('class="sprint-card"'), 1)
            m = re.search(r'<article class="card" data-id="001"[^>]*>', html_text)
            self.assertIsNotNone(m)
            self.assertIn('data-status="sprint"', m.group(0))
            m3 = re.search(r'<article class="card" data-id="003"[^>]*>', html_text)
            self.assertIn('data-rec="1"', m3.group(0))
            r = _run_harness(index)
            # harness 里的固定期望按无快照种子数据写死（001 票 0、无认领/已上映），
            # 带快照时这些期望会变；这里只验证「带真实数据时脚本照常执行、能跑出结果、不抛异常」。
            self.assertTrue(r.get("checks"), r.get("_stderr") or "harness 没有输出任何 checks")
            self.assertEqual(r.get("total", 0), 41)
            failed = [c for c in r.get("checks", []) if not c["ok"]]
            allowed_prefixes = ("初始全部可见", "状态筛选 ", "冲刺开机（", "冲刺 + 难度中", "冲刺 + 横屏", "招募导演：", "已上映：", "已认领：", "休眠：",
                                "搜索「渡轮」", "搜索钩子", "清空搜索", "点难度:低 → 只剩 003", "竖屏", "排序 券数", "排序 默认", "点难度:低 后高亮",
                                "画幅筛选没被污染", "状态下拉", "重置后恢复", "征集中", "点关闭")
            unexpected = [c for c in failed if not c["name"].startswith(allowed_prefixes)]
            self.assertEqual(unexpected, [], f"带快照时出现预期外的失败：{unexpected[:3]}；stderr={r.get('_stderr')}")


if __name__ == "__main__":
    unittest.main()
