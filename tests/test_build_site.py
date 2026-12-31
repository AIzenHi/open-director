"""自动展厅构建测试：无 token 从 proposals/ 生成 _site/index.html，5 个种子提案全在，无空链接占位。"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, FIXTURES, ROOT  # noqa: E402

from scripts.build_site import build_data, render_html  # noqa: E402  (scripts/ 已由 _util 加进 sys.path)

SEED_TITLES = [
    "雨的第七种写法",
    "最后一班渡轮",
    "失物招领处的哑巴钟",
    "会唱歌的旧收音机",
    "先别叫醒月亮",
]


def _build(out: Path, snapshot: Path | None = None, now: str | None = None) -> str:
    cmd = [sys.executable, str(ROOT / "scripts" / "build_site.py"), "--out", str(out)]
    if snapshot is not None:
        cmd += ["--snapshot", str(snapshot)]
    if now:
        cmd += ["--now", now]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    return (out / "index.html").read_text(encoding="utf-8")


class TestSiteOffline(unittest.TestCase):
    def test_builds_without_token_or_snapshot(self):
        # 环境里故意不给任何 token；snapshot 用「不存在」的路径 → 纯 proposals 离线构建
        import os
        env_backup = {k: os.environ.pop(k, None) for k in ("GITHUB_TOKEN", "GH_TOKEN")}
        try:
            with tempfile.TemporaryDirectory() as td:
                html_text = _build(Path(td) / "_site", snapshot=Path(td) / "no_such_snapshot.json",
                                   now="2026-12-31T12:00:00+08:00")
        finally:
            for k, v in env_backup.items():
                if v is not None:
                    os.environ[k] = v
        self.assertGreater(len(html_text), 20_000)
        for title in SEED_TITLES:
            self.assertIn(title, html_text, f"展厅里缺少种子提案：{title}")
        self.assertIn("离线快照", html_text)  # 没有快照时提示券数以 Issue 为准
        self.assertIn("_site", str(ROOT / "_site"))  # 默认输出目录常量

    def test_default_cli_writes_index_and_nojekyll(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "_site"
            html_text = _build(out)
            self.assertTrue((out / "index.html").exists())
            self.assertTrue((out / ".nojekyll").exists())
            for title in SEED_TITLES:
                self.assertIn(title, html_text)

    def test_no_empty_or_placeholder_links(self):
        with tempfile.TemporaryDirectory() as td:
            html_text = _build(Path(td) / "_site")
        hrefs = re.findall(r'href="([^"]*)"', html_text)
        self.assertGreater(len(hrefs), 10)
        for h in hrefs:
            self.assertTrue(h.strip(), "出现空 href")
            self.assertNotIn("javascript:", h.lower(), f"不允许 javascript: 链接：{h}")
            self.assertNotIn("TODO", h.upper())
            self.assertNotIn("example.com", h)
            self.assertNotIn("your-", h.lower())
        # 每个 href 要么是页内锚点（目标存在），要么是 https 外链
        ids = set(re.findall(r'id="([^"]+)"', html_text))
        for h in hrefs:
            if h.startswith("#"):
                self.assertIn(h[1:], ids, f"页内锚点 #{h[1:]} 没有对应元素")
            else:
                self.assertTrue(h.startswith("https://"), f"意外的链接：{h}")

    def test_no_external_resources_or_cdn(self):
        with tempfile.TemporaryDirectory() as td:
            html_text = _build(Path(td) / "_site")
        self.assertNotRegex(html_text, r"<link[^>]+stylesheet")
        self.assertNotRegex(html_text, r"<script[^>]+src=")
        self.assertNotRegex(html_text, r"<img[^>]+src=")
        for bad in ("cdn.", "unpkg", "jsdelivr", "googleapis", "fonts.gstatic", "cdnjs"):
            self.assertNotIn(bad, html_text.lower())
        # 内联 CSS/JS 都在
        self.assertIn("<style>", html_text)
        self.assertIn("<script>", html_text)

    def test_mobile_ready_meta(self):
        with tempfile.TemporaryDirectory() as td:
            html_text = _build(Path(td) / "_site")
        self.assertIn('name="viewport"', html_text)
        self.assertIn("@media (max-width: 820px)", html_text)
        self.assertIn("prefers-reduced-motion", html_text)

    def test_seed_proposal_details_have_storyboard_and_rhythm(self):
        with tempfile.TemporaryDirectory() as td:
            html_text = _build(Path(td) / "_site")
        m = re.search(r'<script id="detail-data" type="application/json">(.*?)</script>', html_text, re.S)
        self.assertIsNotNone(m)
        details = json.loads(m.group(1))
        self.assertEqual(sorted(details), ["001", "002", "003", "004", "005"])
        for key, body in details.items():
            self.assertEqual(body.count('class="shot-card"'), 6, f"{key} 应有 6 镜头分镜")
            self.assertIn("节奏表", body, f"{key} 缺少 60 秒节奏表")
            self.assertIn("风格参考词", body, f"{key} 缺少风格参考词")
            # 没有快照映射时按钮文案为「去 Issue 区找它」；有映射时是「去提案页投票 / 认领」
            self.assertTrue("去提案页" in body or "去 Issue 区找它" in body, key)
        # 详情 JSON 里不能有未转义的 </script> 提前截断
        self.assertNotIn("</script>", m.group(1).replace("<\\/", ""))

    def test_snapshot_attaches_votes_and_sprint_card(self):
        with tempfile.TemporaryDirectory() as td:
            html_text = _build(Path(td) / "_site", snapshot=FIXTURES / "snapshot-demo.json", now="2026-12-31T12:00:00+08:00")
        self.assertEqual(html_text.count('class="sprint-card"'), 1)
        self.assertIn('<strong>54</strong> / 50 券', html_text)
        self.assertIn("门槛到了不等于自动开拍", html_text)
        # 001 映射到 001-fixture 快照：显示 54/50 且状态为冲刺开机
        m = re.search(r'<article class="card" data-id="001"[^>]*data-status="([a-z]+)"[^>]*data-votes="(\d+)"', html_text)
        self.assertIsNotNone(m, "找不到 001 卡片")
        self.assertEqual((m.group(1), m.group(2)), ("sprint", "54"))
        # 003 快照里是已认领（人工状态），不被改成冲刺开机
        m = re.search(r'<article class="card" data-id="003"[^>]*data-status="([a-z]+)"', html_text)
        self.assertEqual(m.group(1), "claimed")
        self.assertIn("导演认领中", html_text)
        self.assertIn("@sam-p14", html_text)

    def test_release_wall_requires_video_link(self):
        with tempfile.TemporaryDirectory() as td:
            rel = Path(td) / "releases.json"
            rel.write_text(json.dumps({"releases": [
                {"title": "有链接的片子", "director": "dir-a", "proposer": "prop-a", "contributors": ["c1", "c2"],
                 "video_url": "https://www.bilibili.com/video/BV1demo", "note": "AI 生成"},
                {"title": "没有链接的不上墙", "director": "dir-b", "video_url": ""},
                {"title": "非法链接不上墙", "director": "dir-c", "video_url": "javascript:alert(1)"},
            ]}, ensure_ascii=False), encoding="utf-8")
            out = Path(td) / "_site"
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_site.py"), "--out", str(out),
                                "--snapshot", str(Path(td) / "none.json"), "--releases", str(rel)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
            self.assertEqual(r.returncode, 0, r.stderr)
            html_text = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn("有链接的片子", html_text)
        self.assertIn("https://www.bilibili.com/video/BV1demo", html_text)
        self.assertIn("导演：<strong>@dir-a</strong>", html_text)
        self.assertIn("提案人：@prop-a", html_text)
        self.assertIn("c1、c2", html_text)
        self.assertNotIn("没有链接的不上墙", html_text)
        self.assertNotIn("非法链接不上墙", html_text)
        self.assertNotIn("javascript:alert", html_text)

    def test_html_escapes_user_content(self):
        with tempfile.TemporaryDirectory() as td:
            prop_dir = Path(td) / "proposals" / "099-xss"
            prop_dir.mkdir(parents=True)
            (prop_dir / "proposal.md").write_text(
                "# 099 <script>alert(1)</script>\n\n> 钩子 <img src=x onerror=alert(1)>\n\n"
                "| 项 | 内容 |\n|---|---|\n| 目标时长 | 30 秒 |\n| 画幅 | 竖屏 9:16 |\n| 风格类型 | 奇幻 |\n| 制作难度 | 低 |\n\n"
                "## 故事梗概\n\n[坏链接](javascript:alert(1)) 和 **粗体**\n", encoding="utf-8")
            data = build_data(CFG, Path(td) / "proposals", Path(td) / "none.json", Path(td) / "none.json",
                              Path(td) / "none.json", __import__("datetime").datetime(2026, 12, 31, 12, 0))
            html_text = render_html(data, CFG)
        self.assertNotIn("<script>alert(1)</script>", html_text)
        self.assertNotIn("<img src=x", html_text)
        self.assertNotIn("javascript:alert", html_text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_text)

    def test_build_site_uses_only_stdlib(self):
        src = (ROOT / "scripts" / "build_site.py").read_text(encoding="utf-8")
        imports = set(re.findall(r"^\s*(?:import|from)\s+([A-Za-z_][\w.]*)", src, re.M))
        allowed = {"__future__", "argparse", "html", "json", "re", "sys", "datetime", "pathlib", "typing", "scripts", "scripts.config", "scripts.votes", "webbrowser"}
        self.assertTrue(imports, "没解析到 import？")
        self.assertTrue(imports <= allowed, f"出现了非标准库/意外 import：{imports - allowed}")


if __name__ == "__main__":
    unittest.main()
