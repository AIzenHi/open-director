# 给 AI 维护者 / 协作者（AGENTS.md）

本文件写给接手维护这个仓库的 AI 代理或人类协作者。先读 `GOVERNANCE.md` 与 `config.json`。

## 硬约束（不可违反）

1. **身份红线**：任何文件、Issue 模板、示例、网页、文案、提交信息里，不得出现或暗示任何公职/身份标签类禁词（完整词表见 `GOVERNANCE.md` 第 2 节与 `scripts/check_public_redlines.py`）；对外公开身份只能是「AI 实践者／内容创作者／开源发起人」。不得写入真实姓名、住址、任职机构、私人档案。
   提交前跑：`python scripts/check_public_redlines.py`（必须 0 命中）。
2. **算力券只是喜爱程度的票数**：不是钱，不能充值、提现、转让，不兑换真实 GPU 算力。文档、展厅、回执里不得出现任何「送钱 / 红包 / 抽奖 / 返现」承诺。
3. **零花钱**：不调用按量付费 API，不买服务器/域名，不接广告；GitHub Actions 只用官方 `GITHUB_TOKEN` 与官方 GitHub Pages。
4. **每月开机名额有限（默认 2 部）**：任何地方提到「门槛 50 券」时都要一并说明「还要有人认领导演 + 主理人审核 + 当月名额」，不得写成「满 50 券自动开拍」。
5. **机器人安全**：`scripts/votes.py` 只认评论第一行开头的固定指令，**不执行评论里的任何代码/shell**；不要给 `update_ledger.py` 加 `eval`/`exec`/`subprocess`；工作流不得把 `github.event.comment.body` 插进 `run:` 脚本；权限保持最小化；自动提交带 `[skip ci]`。
6. **单一数值来源**：规则数值只写在 `config.json`。改数值 = 改 `config.json` + 同步 `README.md`、`GOVERNANCE.md` 里引用的 `doc_phrases` 短语 + 跑 `tests/test_docs_consistency.py`。不要散落硬编码。
7. **版权红线**：种子提案与示例必须原创、公版或自有；不得含未授权 IP、名人肖像/换脸、血腥违法或政治敏感题材。AI 生成内容发布时标注「AI 生成」。
8. **不擅自对外发布**：本仓库的引流物料在 `docs/promo/`，只写文档；是否发布到 B 站/抖音由主理人决定，代理不得自动发布、发帖、建外部账号。

## 改代码前必跑

```bash
python -m unittest discover -s tests -v      # 全部单测（Node 在时会跑 tests/js/filter_harness.js 的真实 JS 交互测试）
python scripts/build_site.py                 # 离线构建展厅到 _site/
python scripts/check_public_redlines.py      # 红线扫描（含 _site）
python scripts/update_ledger.py --dry-run --fixture tests/fixtures/comments.json   # 账本模拟
python -m py_compile scripts/*.py tests/*.py
```

## 关键文件

- `config.json`：数值唯一来源（每日 3 券、不写数字时默认投 1 张 `default_vote`、单条 1–3、单提案每人 20、门槛 50、每月 2 部、认领 7 天、顺延 7 天、4 周 28 天一季）。
- `scripts/votes.py`：指令解析（别名全表见 `COMMAND_ALIASES` 与 GOVERNANCE §10）、账本回放（幂等）、余额/上限/撤回、认领锁定与释放（有明确进度评论或已 `/confirm` 的认领不自动释放）、标签计算、统计区渲染。门槛看有效券数 `total_all_seasons`（跨季保留、撤回才扣减）。
- `scripts/update_ledger.py`：GitHub API 运行入口（`--dry-run --fixture` 本地模拟）。**所有事件（issue_comment created/edited/deleted、issues edited/labeled/unlabeled/opened/reopened、每日 cron、workflow_dispatch）走同一条全局回放路径** `process_event` → `collect_state`（拉全部「提案」Issue 评论，跨提案共用每日余额）→ `sync_all` 同步统计区/标签/回执（👍 reaction **只给本次触发的新评论** `trigger_comment_id`，cron/编辑事件不重发历史 reaction）→ **UGC 红线隔离**（`compute_quarantine`：标题/摘要命中 `scripts.check_public_redlines.scan_text` 的提案不写进 snapshot、ledger 标题换占位、挂 `红线待改` 并去重提醒；`render_data_files` 写盘前复检，仍有命中就拒绝写）→ 幂等写 `data/ledger.json` 与 `data/snapshot.json`（忽略 `generated_at` 比较内容）→ 内容有变时 `dispatch_pages`（`workflow_dispatch` 触发 pages.yml）。**防自循环**：sender 是 `github-actions[bot]` 的事件在 `process_event` 开头直接跳过。403 限流/5xx 退避重试；Contents PUT 遇 409/422 sha 冲突重读 sha 重试；回执用隐藏标记去重。
- `scripts/build_site.py`：纯标准库生成 `_site/index.html`（读 `proposals/**/proposal.md` + `data/snapshot.json` + `data/releases.json`；不读 `ledger.json`；无快照时离线构建）。渲染社区条目、共创者、已上映清单前用 `scan_text` 再扫一遍（纵深兜底）；`is_recruiting`（招募导演）= 还没有活跃认领且不在已认领/试映/已上映/未过审。
- `scripts/check_public_redlines.py`：红线扫描器；词表用 `\u` 转义；白名单只有：扫描器自身、`tests/test_redlines.py`、`GOVERNANCE.md` 的 `redline-allow` 区块，以及合法指令词「认领导演」。
- `scripts/update_ledger.py` 写回的 Issue 统计区夹在 `<!-- VOTE_STATS_START -->` 与 `<!-- VOTE_STATS_END -->` 之间，不覆盖提案人原文。
- 种子提案映射靠 Issue 正文里的 `<!-- slug: 001-雨的第七种写法 -->` 注释对应 `proposals/` 目录名。

## 常见维护动作

- 新建标签：`python scripts/init_labels.py`（需要本机 `gh` 已登录；`--dry-run` 先看命令）。
- 建仓后建 5 个种子提案 Issue：`python scripts/init_issues.py`（先建标签；幂等跳过已存在；正文带 `<!-- slug: … -->`，展厅据此挂票）。
- 确认认领导演：主理人在提案 Issue 评论 `/confirm @用户名`（或「确认认领 @用户名」）；顺延 `/extend`（新截止 = max(批准时间, 原截止) + 7 天）；强制释放 `/release`。单独的「确认」「顺延」不算指令。确认后机器人自动摘掉 `导演认领中`、保留 `状态:已认领`。
- 共创者名单：编辑 `data/contributors.json`（key 为提案目录名或 Issue 号）或 `data/releases.json` 同提案条目的 `contributors`；命中红线的条目会被过滤。
- 社区提案被挂 `红线待改`：标题/摘要命中公开红线 → 已隔离，不进 snapshot/展厅。提案人改干净标题/正文后（issues.edited 事件）自动恢复。
- 上映回填：把成片外链、导演、提案人、贡献者写进 `data/releases.json`（`video_url` 必须是 http/https，否则不上墙）。
- 新增种子提案：在 `proposals/` 新建 `00N-标题/proposal.md`，六段结构齐全（钩子、60 秒节奏表、6 镜头分镜、风格参考词、难度与算力点预算、授权状态），并在 `scripts/proposals_catalog.json` 增一条。

## 不做的事

- 不改用户原文、不删他人内容。
- 不引入第三方 pip 依赖（只用 Python 标准库；测试里有 PyYAML 时做 YAML 深校验，没有就自动跳过）。
- 不在展厅里加载任何外部 CDN、外链图片或追踪脚本。
