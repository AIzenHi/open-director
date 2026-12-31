"""公开红线扫描测试：命中禁词/隐私串非零退出；白名单只在规则条款段；自测喂禁词能抓。

注意：本文件是扫描器的自测，必须携带禁词样例；扫描器把本文件列入 ALLOW_FILES。
"""
from __future__ import annotations

import os
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import ROOT  # noqa: E402

from scripts import check_public_redlines as R  # noqa: E402

SCANNER = ROOT / "scripts" / "check_public_redlines.py"


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    return subprocess.run([sys.executable, str(SCANNER), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=str(cwd or ROOT), env=env)


class TestScannerCatches(unittest.TestCase):
    def test_identity_word_in_plain_text_is_caught(self):
        hits = R.scan_text("我认识的一个人是公务员。", "README.md")
        self.assertTrue(any(h["word"] == "公务员" for h in hits), hits)

    def test_every_identity_word_is_caught(self):
        # 每个禁词单独喂一次都必须被扫到
        for w in R.IDENTITY_WORDS:
            hits = R.scan_text(f"这一句里有{w}两个字", "docs/promo/x.md")
            self.assertTrue(any(h["word"] == w for h in hits), f"禁词「{w}」没有被扫到")

    def test_privacy_strings_are_caught(self):
        for sample in [
            r"C:\Users\Administrator\Desktop\x",
            r"c:/users/administrator/x",
            r"\\Users\\Administrator",
            "登录账号 Administrator",
            "aizenking 的邮箱",
        ]:
            hits = R.scan_text(sample, "scripts/foo.py")
            self.assertTrue(hits, f"隐私串没有被扫到：{sample}")

    def test_clean_text_passes(self):
        self.assertEqual(R.scan_text("下一条片子拍什么，大家投票说了算。", "README.md"), [])

    def test_safe_phrase_recognize_director_allowed(self):
        # 「认领导演」是法定指令词，不算身份标签
        self.assertEqual(R.scan_text("评论 /claim 认领导演，锁定 7 天。", "README.md"), [])


class TestWhitelistScope(unittest.TestCase):
    def test_allow_block_only_in_governance(self):
        text = f"规则说明\n{R.ALLOW_START}\n禁止：体制内、公务员\n{R.ALLOW_END}\n正常内容"
        self.assertEqual(R.scan_text(text, "GOVERNANCE.md", allow_blocks=True), [])
        # 其他文件写同样的标记无效
        hits = R.scan_text(text, "README.md", allow_blocks=True)
        self.assertEqual(len(hits), 2)
        # 即使 GOVERNANCE.md，区块之外照抓
        outside = f"这是正文，提到公务员。\n{R.ALLOW_START}\n禁止：体制内\n{R.ALLOW_END}\n又提到机关。"
        hits = R.scan_text(outside, "GOVERNANCE.md", allow_blocks=True)
        self.assertEqual(sorted(h["word"] for h in hits), ["公务员", "机关"])


class TestCliExitCodes(unittest.TestCase):
    def test_feeding_forbidden_word_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "README.md").write_text("这是一句干净的介绍。\n", encoding="utf-8")
            r = _run(["--root", str(root)])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # 往一个普通文件里塞一句禁词 → 必须非零退出
            (root / "docs").mkdir()
            (root / "docs" / "bad.md").write_text("我当年在体制内工作，后来考编上岸。\n", encoding="utf-8")
            r = _run(["--root", str(root)])
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("体制内", r.stdout + r.stderr)
            self.assertIn("不通过", r.stdout + r.stderr)

    def test_privacy_leak_in_generated_html_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "_site").mkdir()
            (root / "_site" / "index.html").write_text("<html><body>来源：C:\\Users\\Administrator\\notes</body></html>", encoding="utf-8")
            r = _run(["--root", str(root)])
            self.assertNotEqual(r.returncode, 0)
            r2 = _run(["--root", str(root), "--no-site"])
            self.assertEqual(r2.returncode, 0)  # --no-site 时不扫 _site/

    def test_json_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "x.txt").write_text("公务员\n", encoding="utf-8")
            r = _run(["--root", str(root), "--json"])
            self.assertNotEqual(r.returncode, 0)
            data = json.loads(r.stdout)
            self.assertEqual(data["hit_count"], 1)
            self.assertEqual(data["hits"][0]["path"], "x.txt")


class TestRealRepo(unittest.TestCase):
    def test_promo_docs_have_real_urls_and_no_placeholders(self):
        # N1：B 站/抖音物料里必须写出真实仓库/展厅/议题地址，不再只说「见置顶」
        for name in ("bilibili-launch.md", "douyin-launch.md"):
            text = (ROOT / "docs" / "promo" / name).read_text(encoding="utf-8")
            self.assertIn("https://github.com/AIzenHi/open-director", text, name)
            self.assertIn("https://aizenhi.github.io/open-director/", text, name)
            self.assertIn("https://github.com/AIzenHi/open-director/issues", text, name)
            self.assertNotIn("链接见评论区置顶。", text, name)
            self.assertNotIn("链接见置顶", text.replace("评论区置顶", ""), name)
            self.assertNotIn("链接放评论区", text, name)
            self.assertGreaterEqual(text.count("https://aizenhi.github.io/open-director/"), 3, name)

    def test_repo_itself_is_clean(self):
        r = _run(["--root", str(ROOT)])
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[:2000])
        self.assertIn("0 命中", r.stdout + r.stderr)

    def test_repo_clean_including_freshly_built_site(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "_site"
            env = dict(os.environ, PYTHONUTF8="1")
            b = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_site.py"), "--out", str(out)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT), env=env)
            self.assertEqual(b.returncode, 0, b.stderr)
            hits = R.scan_text((out / "index.html").read_text(encoding="utf-8"), "_site/index.html")
            self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
