"""GitHub 原生骨架与工作流安全约束的静态检查（不联网、不调用外部 API）。"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CFG, ROOT  # noqa: E402

GH = ROOT / ".github"


def read(rel: str) -> str:
    return (GH / rel).read_text(encoding="utf-8")


class TestWorkflows(unittest.TestCase):
    def test_workflow_files_exist(self):
        for name in ("vote-ledger.yml", "pages.yml", "ci.yml"):
            self.assertTrue((GH / "workflows" / name).exists(), name)

    def test_vote_ledger_triggers_concurrency_and_minimal_permissions(self):
        t = read("workflows/vote-ledger.yml")
        self.assertIn("issue_comment:", t)
        self.assertIn("schedule:", t)
        self.assertIn("cron:", t)
        self.assertIn("workflow_dispatch:", t)
        self.assertIn("concurrency:", t)
        self.assertIn("group: vote-ledger", t)
        # 最小权限：只给 issues/content 写 + actions:write（仅用于 workflow_dispatch 触发 pages.yml），
        # 不给 packages / deployments / checks / security-events 等。
        perm_block = t.split("permissions:", 1)[1].split("concurrency:", 1)[0]
        granted = dict(re.findall(r"^\s{2}(\w[\w-]*):\s*(\w+)", perm_block, re.M))
        self.assertEqual(granted, {"contents": "write", "issues": "write", "pull-requests": "read", "actions": "write"})
        # actions:write 的唯一用途：POST /actions/workflows/pages.yml/dispatches（在脚本里，不在 workflow 的 run 里）
        self.assertIn("actions/workflows/pages.yml/dispatches", (ROOT / "scripts" / "update_ledger.py").read_text(encoding="utf-8"))
        # pages.yml 必须能被 workflow_dispatch 触发（GITHUB_TOKEN 提交带 [skip ci]，push 不会触发它）
        pages = read("workflows/pages.yml")
        self.assertIn("workflow_dispatch:", pages)
        self.assertIn("workflow_dispatch", t)  # vote-ledger 自己也能手动触发全量重建
        self.assertIn("secrets.GITHUB_TOKEN", t)
        # 不检出外部 action 的写权限之外的东西；不用 pull_request_target 之类危险触发器
        self.assertNotIn("pull_request_target", t)
        self.assertIn("python scripts/update_ledger.py", t)

    def test_pages_workflow_uses_official_actions(self):
        t = read("workflows/pages.yml")
        self.assertIn("branches: [main]", t)
        self.assertIn("schedule:", t)
        self.assertIn("workflow_dispatch:", t)
        self.assertIn("actions/configure-pages@", t)
        self.assertIn("actions/upload-pages-artifact@", t)
        self.assertIn("actions/deploy-pages@", t)
        perm = t.split("permissions:", 1)[1].split("concurrency:", 1)[0]
        self.assertIn("pages: write", perm)
        self.assertIn("id-token: write", perm)
        self.assertIn("contents: read", perm)
        self.assertIn("python scripts/check_public_redlines.py", t)
        # paths-ignore 至少排除 data/** 防循环
        self.assertIn('"data/**"', t)

    def test_ci_workflow_runs_tests_and_redlines(self):
        t = read("workflows/ci.yml")
        self.assertIn("pull_request:", t)
        self.assertIn("push:", t)
        self.assertIn("python -m unittest discover -s tests -v", t)
        self.assertIn("python scripts/check_public_redlines.py", t)
        self.assertIn("py_compile", t)
        perm = t.split("permissions:", 1)[1].split("jobs:", 1)[0]
        self.assertIn("contents: read", perm)
        self.assertNotIn("write", perm)

    def test_workflows_do_not_eval_comment_content(self):
        # 安全底线：工作流里不出现把 github.event.comment.body 插进 run 脚本的写法
        for name in ("vote-ledger.yml", "pages.yml", "ci.yml"):
            t = read(f"workflows/{name}")
            self.assertNotRegex(t, r"\$\{\{\s*github\.event\.comment\.body", name)
            self.assertNotRegex(t, r"\$\{\{\s*github\.event\.issue\.body", name)
            self.assertNotIn("eval ", t)

    def test_commit_messages_use_skip_ci(self):
        src = (ROOT / "scripts" / "update_ledger.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(src.count("[skip ci]"), 2)
        self.assertNotIn("os.system", src)
        self.assertNotIn("subprocess", src)
        self.assertNotIn("eval(", src)
        self.assertNotIn("exec(", src)

    def test_workflow_does_not_interpolate_events_into_run(self):
        t = read("workflows/vote-ledger.yml")
        self.assertNotRegex(t, r"\$\{\{\s*github\.event\.")
        self.assertIn("run: python scripts/update_ledger.py", t)

    def test_pages_dispatch_wired_after_data_change(self):
        src = (ROOT / "scripts" / "update_ledger.py").read_text(encoding="utf-8")
        self.assertIn("def dispatch_pages(", src)
        self.assertIn("if (report[\"ledger_written\"] or report[\"snapshot_written\"]) and not dry_run:", src)
        # 数据没变就不触发 Pages；评论事件与 cron 都经过 sync_all
        self.assertIn("def sync_all(", src)
        self.assertIn("def process_event(", src)
        self.assertIn("report = sync_all(", src)
        # main() 与 process_comment_event 都走统一入口 process_event（含 trigger_comment_id）
        self.assertIn("trigger_comment_id=event_trigger_comment_id(ev)", src)
        self.assertIn("report = process_event(client, repo, cfg, event, now, dry_run=False)", src)

    def test_vote_ledger_listens_comment_edit_delete_and_issue_events(self):
        # R2-N5：评论编辑/删除、Issue 编辑/标签变更都要能即时触发重算
        t = read("workflows/vote-ledger.yml")
        ics = re.search(r"issue_comment:\s*\n(?:\s+#.*\n)*\s+types:\s*\[([^\]]+)\]", t)
        self.assertIsNotNone(ics, "issue_comment 缺 types")
        types = [x.strip() for x in ics.group(1).split(",")]
        for want in ("created", "edited", "deleted"):
            self.assertIn(want, types)
        iss = re.search(r"\n  issues:\s*\n(?:\s+#.*\n)*\s+types:\s*\[([^\]]+)\]", t)
        self.assertIsNotNone(iss, "缺少 issues 触发器")
        itypes = [x.strip() for x in iss.group(1).split(",")]
        for want in ("edited", "labeled", "unlabeled"):
            self.assertIn(want, itypes)

    def test_self_loop_guards_in_script(self):
        src = (ROOT / "scripts" / "update_ledger.py").read_text(encoding="utf-8")
        # 机器人自己的事件（sender 是 bot）在脚本里跳过；issues 事件只处理白名单 action
        self.assertIn("def is_bot_user(", src)
        self.assertIn("sender 是机器人（防自循环）", src)
        self.assertIn("\"edited\", \"labeled\", \"unlabeled\", \"opened\", \"reopened\"", src)
        # 写 data/ 前红线复检 + 隔离
        self.assertIn("def compute_quarantine(", src)
        self.assertIn("def redline_scan(", src) if "def redline_scan(" in src else self.assertIn("redline_scan(", src)
        self.assertIn("拒绝写入", src)
        self.assertIn("LABEL_REDLINE_HOLD", src)

    def test_retry_and_idempotency_helpers_present(self):
        src = (ROOT / "scripts" / "update_ledger.py").read_text(encoding="utf-8")
        self.assertIn("RETRY_STATUS = (403, 429, 500, 502, 503, 504)", src)
        self.assertIn("def already_replied(", src)
        self.assertIn("def reply_marker(", src)
        self.assertIn("def write_repo_file(", src)  # 内容没变就不提交
        self.assertIn("max_attempts", src)

    def test_syntax_of_yaml_files(self):
        try:
            import yaml  # type: ignore
        except ImportError:
            self.skipTest("环境没有 PyYAML；结构检查由 tests/test_workflows_text.py 的正则断言覆盖")
        files = list(GH.rglob("*.yml"))
        self.assertGreaterEqual(len(files), 5)
        for f in files:
            with self.subTest(f=str(f)):
                data = yaml.safe_load(f.read_text(encoding="utf-8"))
                self.assertIsInstance(data, dict)
        # 两个 Issue 模板的字段检查
        for tpl in ("ISSUE_TEMPLATE/proposal.yml", "ISSUE_TEMPLATE/bug_or_rule.yml"):
            data = yaml.safe_load(read(tpl))
            for key in ("name", "description", "body"):
                self.assertIn(key, data, tpl)
            self.assertIsInstance(data["body"], list)
            for item in data["body"]:
                self.assertIn(item.get("type"), ("markdown", "input", "textarea", "dropdown", "checkboxes"), tpl)

    def test_proposal_template_has_required_fields(self):
        t = read("ISSUE_TEMPLATE/proposal.yml")
        for field_id in ("hook", "synopsis", "duration", "orientation", "genre", "shots", "character_consistency", "difficulty", "copyright"):
            self.assertIn(f"id: {field_id}", t, field_id)
        self.assertIn('labels: ["提案", "状态:征集中"]', t)
        self.assertIn('"15s"', t)
        self.assertIn('"30s"', t)
        self.assertIn('"60s"', t)
        self.assertIn("required: true", t)
        self.assertIn("投稿即授予本项目非独占的改编与拍摄权", t)

    def test_pr_template_and_issue_templates_have_no_placeholders_left(self):
        for rel in ("PULL_REQUEST_TEMPLATE.md", "ISSUE_TEMPLATE/proposal.yml", "ISSUE_TEMPLATE/bug_or_rule.yml"):
            t = read(rel)
            self.assertNotIn("TODO:", t, rel)  # HTML 注释占位符不允许残留
            self.assertNotIn("REPLACE_ME", t, rel)
        pr = read("PULL_REQUEST_TEMPLATE.md")
        for kind in ("分镜", "台词", "设定", "首帧图", "配乐", "代码"):
            self.assertIn(kind, pr, kind)
        self.assertIn("贡献类型", pr)

    def test_issue_template_links_point_to_real_repo(self):
        for rel in ("ISSUE_TEMPLATE/proposal.yml",):
            t = read(rel)
            for url in re.findall(r"https://github\.com/[^\s)\]]+", t):
                self.assertTrue(url.startswith(f"https://github.com/{CFG.repo}"), url)


if __name__ == "__main__":
    unittest.main()
