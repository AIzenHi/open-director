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

    def test_community_issue_proposal_enters_cards_sprint_and_detail(self):
        # B5：snapshot 里没有本地 proposals/ 目录的 Issue 提案，也要进卡片、冲刺区和详情弹层
        import datetime as dt
        from scripts.config import BEIJING
        from scripts.build_site import build_data, render_html
        snap = {
            "schema": 1, "generated_at": "2026-12-31T12:00:00+08:00", "threshold": 50, "monthly_slots": 2,
            "season": {"label": "S13（2026-12-07 ~ 2027-01-03）", "days_until_end": 4},
            "config": {"daily_vouchers": 3, "default_vote": 1, "vote_max_per_comment": 3, "per_proposal_vote_cap": 20,
                       "threshold": 50, "monthly_slots": 2, "claim_lock_days": 7, "claim_extension_days": 7,
                       "season_weeks": 4, "season_days": 28},
            "proposals": [
                {"slug": "issue-99", "issue_number": 99, "issue_url": "https://github.com/AIzenHi/open-director/issues/99",
                 "title": "提案：社区新提案99", "excerpt": "一个关于社区提案的摘要，写的是雨夜里的旧书店。",
                 "votes": 60, "votes_all_time": 60, "votes_season": 12, "voters": 7,
                 "labels": ["提案", "状态:征集中", "认领招募"], "status": "状态:冲刺开机",
                 "claim": {"director": "neo", "deadline": "2027-01-05T10:00:00+08:00", "confirmed": False, "extended": False, "status": "active"},
                 "contributors": ["alice", {"github": "bob", "type": "分镜"}, "carol"]},
                {"slug": "issue-100", "issue_number": 100, "issue_url": "https://github.com/AIzenHi/open-director/issues/100",
                 "title": "提案：没人投的社区提案", "excerpt": "票很少的那种。", "votes": 1, "voters": 1,
                 "labels": ["提案", "状态:征集中"], "status": "状态:征集中", "claim": None},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            snap_path = Path(td) / "snap.json"
            snap_path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            data = build_data(CFG, ROOT / "proposals", snap_path, Path(td) / "none.json",
                              ROOT / "scripts" / "proposals_catalog.json", dt.datetime(2026, 12, 31, 12, 0, tzinfo=BEIJING))
            html_text = render_html(data, CFG)
        self.assertEqual((data["seed_count"], data["community_count"]), (5, 2))
        self.assertEqual(len(data["proposals"]), 7)
        # 冲刺区：60 券的社区提案进大卡（并显示认领导演 + 60/50）
        self.assertEqual(html_text.count('class="sprint-card"'), 1)
        self.assertIn('class="sprint-card" data-id="issue-99"', html_text)
        self.assertNotIn('class="sprint-card" data-id="issue-100"', html_text)
        self.assertIn("社区新提案99", html_text)
        self.assertIn("@neo", html_text)
        self.assertIn('<strong>60</strong> / 50 券', html_text)
        # 卡片：两条社区提案都在网格里，带 data-community=1 和跳转 Issue 的链接
        cards = re.findall(r'<article class="card"[^>]*>', html_text)
        self.assertEqual(len(cards), 7)
        c99 = next(c for c in cards if 'data-id="issue-99"' in c)
        self.assertIn('data-community="1"', c99)
        self.assertIn('data-status="sprint"', c99)
        # R2-N1：「招募导演」= 还缺导演的提案 → 已有活跃认领的 issue-99 不在招募池（data-rec=0）
        self.assertIn('data-rec="0"', c99)
        self.assertIn('data-votes="60"', c99)
        self.assertIn('data-id="issue-100"', html_text)
        # 详情：摘要正文、来源 Issue 号、共创者名单、跳转 Issue 的链接
        m = re.search(r'<script id="detail-data" type="application/json">(.*?)</script>', html_text, re.S)
        details = json.loads(m.group(1))
        self.assertIn("issue-99", details)
        d99 = details["issue-99"]
        self.assertIn("雨夜里的旧书店", d99)
        self.assertIn("社区 Issue 提案 #99", d99)
        self.assertIn("共创者名单", d99)
        self.assertIn("@alice", d99)
        self.assertIn("@bob", d99)
        self.assertIn("分镜", d99)
        self.assertIn("https://github.com/AIzenHi/open-director/issues/99", d99)
        self.assertIn("去提案 Issue 投票 / 认领", d99)
        # 没有贡献者的社区提案显示空态
        self.assertIn("还没有共创贡献者", details["issue-100"])
        # 种子提案的共创者名单空态也在
        self.assertIn("还没有共创贡献者", details["001"])

    def test_seed_detail_shows_contributors_when_present(self):
        raw = json.loads((FIXTURES / "snapshot-demo.json").read_text(encoding="utf-8"))
        p003 = next(p for p in raw["proposals"] if p["slug"] == "003-fixture")
        p003["contributors"] = ["dana", "eli"]
        with tempfile.TemporaryDirectory() as td:
            snap_path = Path(td) / "snap.json"
            snap_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            html_text = _build(Path(td) / "_site", snapshot=snap_path, now="2026-12-31T12:00:00+08:00")
        m = re.search(r'<script id="detail-data" type="application/json">(.*?)</script>', html_text, re.S)
        d003 = json.loads(m.group(1))["003"]
        self.assertIn("共创者名单", d003)
        self.assertIn("@dana", d003)
        self.assertIn("@eli", d003)
        self.assertNotIn("还没有共创贡献者", d003)

    def test_rules_copy_comes_from_snapshot_or_config_not_hardcoded(self):
        # N4：换一份 config.json（claim_lock_days=9 等），不传 snapshot 时展厅文案跟 config 走
        import json as _json
        from scripts.config import load_config
        alt = _json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        alt.update({"claim_lock_days": 9, "default_vote": 2, "vote_max_per_comment": 5, "daily_vouchers": 4})
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text(_json.dumps(alt, ensure_ascii=False), encoding="utf-8")
            out = Path(td) / "_site"
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_site.py"), "--out", str(out),
                                "--snapshot", str(Path(td) / "none.json"), "--config", str(cfg_path)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
            self.assertEqual(r.returncode, 0, r.stderr)
            html_text = (out / "index.html").read_text(encoding="utf-8")
            d = json.loads(re.search(r'<script id="detail-data" type="application/json">(.*?)</script>', html_text, re.S).group(1))
        # 详情里的锁定天数、单条上限、默认票数都读 config，不是写死的 7 / 3 / 1
        self.assertIn("锁定 9 天", d["001"])
        self.assertNotIn("锁定 7 天", d["001"])
        self.assertIn("投 1–5 张", d["001"])
        self.assertIn("默认 2 张", d["001"])
        # 底部规则卡片也跟 config 走
        self.assertIn("免费获得 <strong>4 张</strong>", html_text)
        self.assertIn("认领锁定期 <strong>9 天</strong>", html_text)
        self.assertIn("默认 2 张", html_text)
        self.assertIn("顺延一次", html_text)
        self.assertIn("+ 7 天", html_text)  # 顺延天数读 config（claim_extension_days=7）

    def test_snapshot_claim_fields_drive_detail_copy(self):
        # 有进度的认领 / 已确认的认领 / 过期释放的认领，详情文案各不相同（B3 展厅侧）
        from scripts.build_site import build_data, render_html
        import datetime as dt
        from scripts.config import BEIJING
        base = {"slug": "001-x", "issue_number": 1, "issue_url": "https://github.com/AIzenHi/open-director/issues/1",
                "title": "提案：测试", "excerpt": "", "votes": 10, "voters": 1, "labels": ["提案", "状态:征集中"],
                "status": "状态:征集中"}
        snap = {"generated_at": "2026-12-31T12:00:00+08:00", "threshold": 50, "monthly_slots": 2, "proposals": [
            dict(base, slug="001-x", claim={"director": "d1", "deadline": "2027-01-05T10:00:00+08:00", "confirmed": True,
                                            "extended": False, "status": "active", "last_progress_at": ""}),
            dict(base, slug="002-x", issue_number=2, claim={"director": "d2", "deadline": "2027-01-05T10:00:00+08:00", "confirmed": False,
                                                            "extended": False, "status": "active", "last_progress_at": "2026-12-30T10:00:00+08:00"}),
            dict(base, slug="003-x", issue_number=3, claim={"director": "d3", "deadline": "2026-12-28T10:00:00+08:00", "confirmed": False,
                                                            "extended": False, "status": "expired", "last_progress_at": ""}),
            dict(base, slug="004-x", issue_number=4, claim=None),
        ]}
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "s.json"
            sp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            data = build_data(CFG, ROOT / "proposals", sp, Path(td) / "none.json", ROOT / "scripts" / "proposals_catalog.json",
                              dt.datetime(2026, 12, 31, 12, 0, tzinfo=BEIJING))
            html_text = render_html(data, CFG)
        d = json.loads(re.search(r'<script id="detail-data" type="application/json">(.*?)</script>', html_text, re.S).group(1))
        self.assertIn("主理人已确认，制作中", d["001"])
        self.assertIn("已在锁定期内提交明确进度", d["002"])
        self.assertIn("已释放回池", d["003"])
        self.assertIn("还没有导演认领", d["004"])
        self.assertIn("锁定 7 天", d["004"])
        # R2-N1「招募导演」= 还缺导演的提案：有活跃认领的 001/002 → data-rec=0；
        # 认领过期释放的 003、从没人认领的 004 → data-rec=1（回到招募池）。
        cards = {m.group(1): m.group(0) for m in re.finditer(r'<article class="card" data-id="([^"]+)"[^>]*>', html_text)}
        self.assertIn('data-rec="0"', cards["001"])
        self.assertIn('data-rec="0"', cards["002"])
        self.assertIn('data-rec="1"', cards["003"])
        self.assertIn('data-rec="1"', cards["004"])
        # 过期释放的提示在详情里出现（R2-N3a：claim_status 透传给展厅）
        self.assertIn("已释放回池", d["003"])

    def test_claim_status_expired_shows_released_hint_from_real_snapshot(self):
        # R2-N3a：真实快照（机器人写出的 snapshot-demo：005 是「认领过期」、claim=None、claim_status=expired）
        # 详情里应显示「上一任已释放回池」，而不是「还没有导演认领」；冲刺卡同理。
        snap = json.loads((FIXTURES / "snapshot-demo.json").read_text(encoding="utf-8"))
        p005 = next(x for x in snap["proposals"] if x["slug"] == "005-fixture")
        self.assertIsNone(p005["claim"])
        self.assertEqual(p005["claim_status"], "expired")
        # 让 005 休眠但券到门槛、进冲刺区，验证冲刺卡文案；同时应带 data-rec=1（回到招募池）
        p005["votes"] = 60
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "snap.json"
            sp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            html_text = _build(Path(td) / "_site", snapshot=sp, now="2026-12-31T12:00:00+08:00")
        d = json.loads(re.search(r'<script id="detail-data" type="application/json">(.*?)</script>', html_text, re.S).group(1))
        self.assertIn("上一任导演到期未交样片或明确进度，已释放回池", d["005"])
        self.assertNotIn("还没有导演认领", d["005"])
        self.assertIn('class="sprint-card" data-id="005"', html_text)
        self.assertIn("上一任导演到期未交样片或进度，已释放回池——现在缺一位导演", html_text)
        m = re.search(r'<article class="card" data-id="005"[^>]*>', html_text)
        self.assertIn('data-rec="1"', m.group(0))  # 过期释放后回到招募导演池

    def test_recruiting_filter_semantics_unclaimed_side(self):
        # R2-N1：招募导演 = 还没人认领的提案；已认领/已上映/已过审不在里面
        from scripts.build_site import build_data, render_html
        import datetime as dt
        from scripts.config import BEIJING
        base = {"issue_url": "https://github.com/AIzenHi/open-director/issues/7", "title": "提案：T", "excerpt": "干净摘要。", "votes": 1, "voters": 1, "labels": ["提案"]}
        snap = {"generated_at": "2026-12-31T12:00:00+08:00", "threshold": 50, "monthly_slots": 2, "proposals": [
            # slug 不能以 3 位编号开头（否则会被当成种子提案目录前缀匹配掉）
            dict(base, slug="community-a", issue_number=1, status="状态:征集中", claim=None),  # 未认领 → 招募
            dict(base, slug="community-b", issue_number=2, status="状态:冲刺开机", claim=None),  # 冲刺、未认领 → 招募
            dict(base, slug="community-c", issue_number=3, status="状态:已认领", claim={"director": "d", "deadline": "2027-01-05T10:00:00+08:00", "confirmed": True, "status": "active"}),  # 已认领 → 不招募
            dict(base, slug="community-d", issue_number=4, status="状态:征集中", claim={"director": "e", "deadline": "2027-01-05T10:00:00+08:00", "confirmed": False, "status": "active"}),  # 锁定中 → 不招募（有人了）
            dict(base, slug="community-e", issue_number=5, status="状态:休眠", claim=None, claim_status="expired", labels=["提案", "状态:休眠", "导演认领中"]),  # 过期释放 → 招募
            dict(base, slug="community-f", issue_number=6, status="状态:已上映", claim=None),  # 已上映 → 不招募
            dict(base, slug="community-g", issue_number=7, status="状态:未过审", claim=None),  # 未过审 → 不招募
            dict(base, slug="community-h", issue_number=8, status="状态:试映中", claim=None),  # 试映中 → 不招募
        ]}
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "s.json"
            sp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            data = build_data(CFG, ROOT / "proposals", sp, Path(td) / "none.json", ROOT / "scripts" / "proposals_catalog.json",
                              dt.datetime(2026, 12, 31, 12, 0, tzinfo=BEIJING))
            html_text = render_html(data, CFG)
        rec = {p["id"] for p in data["proposals"] if p["is_recruiting"] and p["community"]}
        self.assertEqual(rec, {"issue-1", "issue-2", "issue-5"})
        for cid, rec_flag in [("issue-1", "1"), ("issue-2", "1"), ("issue-3", "0"), ("issue-4", "0"), ("issue-5", "1"), ("issue-6", "0"), ("issue-7", "0"), ("issue-8", "0")]:
            m = re.search(rf'<article class="card" data-id="{cid}"[^>]*>', html_text)
            self.assertIn(f'data-rec="{rec_flag}"', m.group(0), cid)

    def test_contributors_flow_from_data_files_to_site(self):
        # R2-N3c：data/contributors.json（按 slug / Issue 号）与 releases.json 同提案 contributors 合并进 snapshot 的 contributors，
        # 展厅详情「共创者名单」就能显示出来（不再是恒空态）。
        from scripts.update_ledger import build_snapshot
        from scripts import votes as V
        ledger = V.Ledger(CFG)
        ledger.ensure_proposal(12, title="提案：雨的第七种写法", url="https://github.com/AIzenHi/open-director/issues/12", labels=["提案", "状态:征集中"])
        issues = {12: {"number": 12, "title": "提案：雨的第七种写法", "html_url": "https://github.com/AIzenHi/open-director/issues/12",
                       "body": "<!-- slug: 001-雨的第七种写法 -->\n正文", "labels": ["提案", "状态:征集中"], "comments": [], "user": "AIzenHi"}}
        table = {"001-雨的第七种写法": ["alice", {"github": "bob", "type": "分镜"}], "#12": ["carol"]}
        releases = [{"title": "成片", "director": "d", "proposer": "p", "contributors": ["dave", "@alice"], "video_url": "https://example.com/v", "proposal": "001-雨的第七种写法"},
                    {"title": "别的片", "contributors": ["frank"], "video_url": "https://example.com/v2", "proposal": "002-other"}]
        snap = build_snapshot(CFG, ledger, issues, "2026-12-31T12:00:00+08:00", releases, contributors=table)
        contrib = snap["proposals"][0]["contributors"]
        gh = [c["github"] if isinstance(c, dict) else c for c in contrib]
        self.assertEqual(gh, ["alice", "bob", "carol", "dave"])  # 合并 + 去重（@alice 与 alice 算同一个）
        self.assertEqual(contrib[1], {"github": "bob", "type": "分镜"})
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "s.json"
            sp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            html_text = _build(Path(td) / "_site", snapshot=sp, now="2026-12-31T12:00:00+08:00")
        d = json.loads(re.search(r'<script id="detail-data" type="application/json">(.*?)</script>', html_text, re.S).group(1))
        detail = d["001"]
        for u in ("@alice", "@bob", "@carol", "@dave"):
            self.assertIn(u, detail)
        self.assertIn("分镜", detail)
        self.assertNotIn("还没有共创贡献者", detail)

    def test_build_site_uses_only_stdlib(self):
        src = (ROOT / "scripts" / "build_site.py").read_text(encoding="utf-8")
        imports = set(re.findall(r"^\s*(?:import|from)\s+([A-Za-z_][\w.]*)", src, re.M))
        allowed = {"__future__", "argparse", "html", "json", "re", "sys", "datetime", "pathlib", "typing", "scripts", "scripts.config", "scripts.votes", "scripts.check_public_redlines", "webbrowser"}
        self.assertTrue(imports, "没解析到 import？")
        self.assertTrue(imports <= allowed, f"出现了非标准库/意外 import：{imports - allowed}")


if __name__ == "__main__":
    unittest.main()
