# 开源导演局 · open-director

> **下一条片子拍什么、谁来当导演，大家投票说了算。**

「开源导演局」不是一个主理人的个人选题号，而是一个**谁都能来当导演**的开源短片共创平台：任何人可以提点子（提案 Issue）、用算力券投票、**认领导演**、或者用 PR 贡献分镜、台词、设定、首帧图、配乐和代码。同一个主题欢迎不同导演各拍一版——**一题多拍**，是本平台的特色。

- 🎬 **在线展厅（GitHub Pages）**：https://aizenhi.github.io/open-director/
- 💡 **我要提案**：[提交提案 Issue](https://github.com/AIzenHi/open-director/issues/new?template=proposal.yml)
- 🎬 **我想当导演**：看中哪条提案，就在那条 Issue 下面评论 `/claim 制作思路 + 预计交付日期`
- 📜 **规则章程**：[GOVERNANCE.md](GOVERNANCE.md)（硬边界都写在那）
- 🛠 **规则建议 / 报 Bug**：[规则与平台建议模板](https://github.com/AIzenHi/open-director/issues/new?template=bug_or_rule.yml)

---

## ⚠️ 先看这一条：每月开机名额有限，门槛到了 ≠ 自动开拍

**平台每月开机名额有限（初始默认每月 2 部，写在 `config.json` 里，可调）。**

一条提案的算力券到了门槛（当前 **50 券**），只是进入「🔥 冲刺开机」候选，**不等于自动开拍、更不欠债开拍**。真正开拍要同时满足三件事：

1. 算力券达到当期门槛（**50 券**）；
2. **有人认领导演**，并得到主理人确认；
3. 主理人内容/版权审核通过，并且**排得上当月开机名额**（**每月 2 部**）。

名额排满时，达标的提案**保留券数进入下期**，下个月继续排队，不用重新拉票：门槛按「有效券数」算（全周期累计投出、撤回才扣减），**已投出的券永不因换季清零**，所以换季也不会掉回「征集中」。换季只清个人手里**未投出**的余额（每 4 周（28 天）一季）。所以：喜欢哪条，就早点投、早点认领。

---

## 算力券是什么、不是什么

**算力券只代表「喜爱程度的票数」。**

- 不是钱，不是币，**不能充值、不能购买、不能提现、不能转让**；
- 不对应现金收益，**也不兑换真实 GPU 算力**（「算力券」只是个好记的说法）；
- 当前版本**不接广告**，不做「点广告换票」，不做小程序，不收任何预付款。

| 规则 | 默认值（来源：`config.json`） |
|---|---|
| 每人每天免费获得 | 每人每天 3 张（按北京时间自然日发放，当天没用完的留着；**跨提案共用一份余额**） |
| 单条评论可投 | 单条评论投 1–3 张（`/vote 2` 或 `投票 2`；只写 `投票` 或 `/vote` 默认投 1 张） |
| 同一提案每人上限 | 每人同一提案最多 20 张（防一个人包场） |
| 开机门槛 | 50 券 |
| 每月开机名额 | 每月 2 部 |
| 撤回 | `/unvote` 或 `撤回投票`：撤回你**本季**在该提案投出的全部券，券回到你本赛季余额，提案有效券数同步扣减 |
| 赛季清零 | 4 周（28 天）一季：换季时手中**未投出**的余额清零；**已投出的券永不清零**（撤回才扣减），门槛/冲刺判定看有效券数，换季不掉冲刺 |
| 认领锁定期 | 7 天（到期**未交样片或明确进度**才自动释放回池；锁定期内发过进度/样片评论，或主理人已 `/confirm` 的，不再自动释放） |
| 顺延 | 顺延 7 天（每任导演只可顺延一次，主理人 `/extend`；新截止 = max(批准时间, 原截止) + 7 天） |
| 👍 reaction | 只作热度参考，**不计入券池** |

> 以上数值与 `config.json`、`GOVERNANCE.md`、展厅底部规则速览一字不差；要改规则只改 `config.json` 一处（并同步文档与测试）。

---

## 平台上的四方角色

| 角色 | 做什么 | 在哪儿做 |
|---|---|---|
| 💡 **提案人** | 用 Issue 模板提交一个 15–60 秒的短片点子：钩子、梗概、时长、画幅、风格、分镜设想、难度、版权声明 | GitHub Issue（模板：💡 我要提案） |
| 🗳 **投票人** | 把每天的免费算力券投给喜欢的提案；评论 `/vote 2`、`投票 2` 或 `投票` | 提案 Issue 评论区 |
| 🎬 **认领导演** | 认领一条提案，写一句制作思路与预计交付日期，在锁定期内做出样片 | 提案 Issue 评论区 `/claim` |
| 🎨 **共创贡献者** | 用 PR 贡献分镜、台词、设定、首帧图、配乐、代码；成片片尾与展厅都会署名 | GitHub PR（模板见 PR 说明） |

---

## 三步参与指南

### 1. 不会代码、没有 GitHub 账号的人怎么参与？

- 在 **B 站** 的每条影片/动态评论区留言：`投票 2 N号`（或「支持 001」这种写清楚编号的留言），运营会按大众呼声**手动摘录**，作为展厅里的「大众呼声参考票」展示。
- 注意：**大众呼声参考票只作参考，不进入算力券池**，不改变门槛判定——真正算券的是 GitHub 提案 Issue 里的 `/vote` 评论。有 GitHub 账号的人，算力券权重最高。
- 想看片子、想挑刺：在 B 站/抖音评论区说就行，主理人会把有价值的意见整理进 Issue。

### 2. 会 GitHub 的人怎么参与（投票 / 共创）？

- **投票**：打开带 `提案` 标签的 Issue（或在展厅点「去提案页投票」），评论 `/vote 2`（投 2 张，单条 1–3 张）；改主意就 `/unvote`。
- **点赞不算票**：👍 reaction 只作热度参考，不计券池。
- **共创 PR**：按 `PULL_REQUEST_TEMPLATE.md` 填：改了哪部分、贡献类型（分镜/台词/设定/首帧图/配乐/代码）、关联 Issue。改了代码请本地跑 `python -m unittest discover -s tests -v` 和 `python scripts/check_public_redlines.py`。

### 3. 想当导演的人怎么认领？

1. 选一条提案（`🌱 征集中` 或 `🔥 冲刺开机` 都行）；
2. 在提案 Issue 评论区发：`/claim 我想用剪纸风做，预计 10 天交 15 秒样片`（或 `认领导演：……`）；
3. 机器人登记后挂上 `导演认领中` 标签，锁定期 **7 天**；
4. 锁定期内在 Issue 发一条带「进度 / 样片 / 试映 / 首帧 / 交付」字样（或贴样片链接）的普通评论，就算交过明确进度——**有进度的认领不会再被自动释放**；主理人确认后评论 `/confirm @你的用户名`，提案进入 `🎬 已认领/制作中`，确认后同样不再受锁定期约束（由主理人 `/release` 管理）；
5. 到期**既没确认、也没有任何有效进度**，机器人每日自动释放回池，其他导演可以接；需要多 7 天可以请主理人 `/extend` 顺延一次（从原截止时间往后加 7 天，提前批准也不会缩水）；
6. 成片片头/片尾、Issue、展厅页都会署：**导演 + 提案人 + 共创贡献者**。

---

## 状态流转

```mermaid
stateDiagram-v2
    [*] --> 征集中: 提案 Issue 创建
    征集中 --> 冲刺开机: 有效券数 ≥ 50（全周期累计）
    冲刺开机 --> 征集中: 券被撤回、有效券数掉回门槛以下
    征集中 --> 已认领: 导演认领 + 主理人确认(/confirm)
    冲刺开机 --> 已认领: 导演认领 + 主理人确认(/confirm)
    认领中 --> 已认领: 主理人 /confirm
    已认领 --> 试映中: 交样片，放链接收意见
    试映中 --> 已上映: 成片发布、回填链接与署名
    征集中 --> 休眠: 主理人手动休眠（到期未达门槛 / 认领超时）
    冲刺开机 --> 休眠: 当月名额已满，保留券数进入下期（主理人手动）
    休眠 --> 冲刺开机: 券数达标（含原有有效券）
    认领中 --> 冲刺开机: /unclaim、/release 或到期未交且无进度释放回池
    征集中 --> 未过审: 版权/内容审核不通过
    冲刺开机 --> 未过审: 版权/内容审核不通过
```

> 说明：上图的「认领中」指 Issue 上的 `导演认领中` 标签（锁定期内），它不是状态标签；状态标签只取 `状态:征集中 / 状态:冲刺开机 / 状态:已认领 / 状态:试映中 / 状态:已上映 / 状态:休眠 / 状态:未过审` 之一。`状态:已认领` 及之后的状态由主理人手工流转，机器人**不会**自动改。时机：换季不会把冲刺打回征集中（门槛看有效券数）；`状态:休眠` 只有主理人手工打，券数重新达标时机器人自动改回 `状态:冲刺开机`。

---

## 架构与流转

```mermaid
flowchart LR
    P[💡 提案人<br/>提交提案 Issue] --> I[(提案 Issue<br/>标签: 提案 + 状态:征集中)]
    V[🗳 投票人<br/>评论 /vote 2] --> W[GitHub Actions<br/>vote-ledger.yml]
    D[🎬 认领导演<br/>评论 /claim] --> W
    I --> W
    W -->|全量拉取全部提案 Issue 评论<br/>全局回放（评论是唯一凭证，幂等）| W
    W -->|内容有变才提交 [skip ci]| L[(data/ledger.json)]
    W -->|快照（社区提案先过红线扫描，命中则隔离）| S[(data/snapshot.json)]
    W -->|写回统计区/标签/回执| I
    W -.->|数据有变则 workflow_dispatch| P2[pages.yml]
    S --> B[scripts/build_site.py]
    PR[/proposals/**/proposal.md/] --> B
    CR[(data/contributors.json / releases.json)] --> W
    B --> G[_site/index.html<br/>GitHub Pages 展厅]
    C[🎨 共创贡献者<br/>PR 分镜/台词/设定/首帧/配乐/代码] --> R[提案 Issue / 仓库]
    R --> M[🎬 导演制作 → 样片试映 → 成片]
    M --> Y[🎞 已上映墙<br/>成片外链 + 署名 + AI 生成标识]
```

- **账本**：`data/ledger.json` 由 Issue 评论全局回放重建，重跑幂等（评论事件与每日 cron 走同一条路径，跨提案共用每日余额）；`data/snapshot.json` 给展厅用（种子提案 + 社区 Issue 提案都在里面；`build_site.py` 只读 `snapshot.json`、`releases.json` 与 `proposals/`，不读 `ledger.json`）。两者由机器人内容有变才提交（提交信息带 `[skip ci]`）。
- **事件链路**：`issue_comment`（created / edited / deleted）与 `issues`（edited / labeled / unlabeled / opened / reopened）以及每日 cron、`workflow_dispatch` 全走同一条路径：拉全部「提案」Issue 评论 → 全局回放 → 写统计区/标签/回执（👍 只点给触发评论）→ 红线扫描并隔离命中项 → 写 `data/` → 数据有变则 `workflow_dispatch` 触发 `pages.yml` 重建展厅（`GITHUB_TOKEN` 的 `[skip ci]` 提交不会触发 push，所以必须显式 dispatch）。机器人自己改正文/加标签产生的 `issues` 事件按 sender 是 `github-actions[bot]` 直接跳过，不会自循环。
- **自动展厅**：`scripts/build_site.py` 纯标准库读 `proposals/**/proposal.md` + `data/snapshot.json`，无 token 也能离线生成 `_site/index.html`。种子提案优先读本地 `proposal.md`；**社区自提提案**（snapshot 里没有对应本地目录的 Issue）也会生成卡片、详情与冲刺大卡，票数、状态、认领、共创者名单、跳转 Issue 入口都会显示。**社区 UGC 红线隔离**：社区提案的标题/摘要写进 `data/` 前先用公开红线扫描器扫一遍，命中禁词/隐私串的整条不写进 `data/snapshot.json`、不进展厅（`data/ledger.json` 标题换占位），Issue 挂 `红线待改` 并给提案人一条去重提醒；改干净后自动恢复。`build_site.py` 渲染社区条目、共创者、已上映清单前还会再扫一遍（纵深兜底）。
- **零花钱**：只用 GitHub Actions 官方 `GITHUB_TOKEN` 和官方 GitHub Pages（公开仓免费）；不调用按量付费 API、不买服务器/域名。

---

## 仓库结构

```
.
├── README.md                  # 本文件：定位、规则速览、参与指南
├── GOVERNANCE.md              # 规则章程（硬边界、状态流转、版权、AI 标识）
├── AGENTS.md                  # 给 AI 维护者/协作者的硬约束与上手清单
├── LICENSE                    # 代码：MIT
├── LICENSE-CC-BY-4.0.md       # 提案故事文本：CC BY 4.0（投稿即授权）
├── config.json                # 全部规则的唯一数值来源
├── .github/
│   ├── ISSUE_TEMPLATE/proposal.yml      # 💡 我要提案
│   ├── ISSUE_TEMPLATE/bug_or_rule.yml   # 🛠 规则建议 / 平台 Bug
│   ├── PULL_REQUEST_TEMPLATE.md         # 🎨 共创贡献模板
│   └── workflows/
│       ├── vote-ledger.yml    # 评论/Issue 事件记账 + 每日清理到期认领 + 手动重建
│       ├── pages.yml          # 构建并部署 GitHub Pages 展厅
│       └── ci.yml             # 单测 + 公开红线扫描
├── proposals/                 # 5 条原创种子提案（001–005），每条一个 proposal.md
├── data/
│   ├── ledger.json            # 账本快照（建仓基线为空账本；机器人每次有变化才更新）
│   ├── snapshot.json          # 展厅数据快照（基线 generated_at=null，表示还没有真实投票数据）
│   ├── releases.json          # 已上映清单（成片外链 + 署名 + contributors）
│   └── contributors.json      # 共创者名单登记表（可选；按提案目录名/Issue 号登记，空表=展厅显示空态）
├── scripts/
│   ├── config.py              # 读 config.json；文档短语的唯一来源
│   ├── votes.py               # 核心逻辑：指令解析、账本、券、认领、标签
│   ├── update_ledger.py       # 运行入口（GitHub API / --dry-run --fixture）
│   ├── build_site.py          # 自动展厅生成器（纯标准库）
│   ├── check_public_redlines.py  # 公开红线扫描（身份标签 + 隐私串）
│   ├── init_labels.py         # 一次性创建仓库标签（gh label create）
│   ├── init_issues.py         # 建仓后创建 5 个种子提案 Issue（带 slug 注释、提案/状态标签）
│   └── proposals_catalog.json # 种子提案元信息（排序/短钩子）
├── tests/                     # python -m unittest（标准库）
└── docs/promo/                # B 站 / 抖音冷启动引流物料（只写文档，不发布）
```

---

## 指令速查（评论在提案 Issue 下）

| 指令 | 用途 | 谁可以用 | 去重/幂等 |
|---|---|---|---|
| `/vote 2`、`/vote2`、`投票 2`、`投票2` | 投 2 张算力券（单条 1–3 张） | 所有人 | 同一条评论只记一次 |
| `/vote`、`投票` | 投 1 张（默认 1 张，`config.json` 的 `default_vote`） | 所有人 | 同上 |
| `/unvote`、`撤回投票` | 撤回你本季在该提案投出的全部券（上一季已结算的不退） | 所有人 | 同上 |
| `/claim 思路 + 日期`、`认领导演：思路 + 日期`、`认领导演:思路` | 认领导演，进入 7 天锁定期 | 所有人 | 同上 |
| `/unclaim`、`放弃认领` | 主动放弃认领，释放回池 | 认领导演本人 | 同上 |
| `/confirm @某人`、`确认认领 @某人` | 确认认领，提案进入 `状态:已认领` 并摘掉 `导演认领中`；确认后不再受锁定期自动释放 | 仅主理人 | 幂等 |
| `/extend`、`顺延认领` | 给当前认领顺延 7 天（每任一次；新截止 = max(批准时间, 原截止) + 7 天） | 仅主理人 | 幂等 |
| `/release`、`释放认领` | 强制释放当前认领 | 仅主理人 | 幂等 |

机器人只认评论**第一行开头**的固定指令，后面的文字当普通留言；评论里写任何代码或 shell 都不会被执行。「确认」「顺延」这类日常词单独出现**不算**指令（主理人需写 `/confirm`、`/extend`、`/release` 或「确认认领」「顺延认领」「释放认领」）。写错数字（0、负数、超过 3、小数、乱写）不记账，机器人回一条说明。

---

## 本地开发与自测（只需 Python 3.10+ 标准库）

```bash
# 1) 单元测试（覆盖指令解析、幂等、每日券/上限/撤回、认领锁定与释放、标签、展厅构建、红线、文档一致）
python -m unittest discover -s tests -v

# 2) 离线构建展厅（无需 token / 网络）
python scripts/build_site.py            # 生成到 _site/index.html

# 3) 公开红线扫描（全仓文本 + _site）
python scripts/check_public_redlines.py

# 4) 用 fixture 模拟一遍评论记账（不联网、不写仓库）
python scripts/update_ledger.py --dry-run --fixture tests/fixtures/comments.json

# 5) 提交提案前自检
python -m py_compile scripts/*.py tests/*.py

# 6) 可选：单独跑展厅 JS 交互测试（单测里 node 在时会自动跑）
node tests/js/filter_harness.js _site/index.html
```

首次建仓后的初始化（需要本机 `gh` 已登录）：

```bash
python scripts/init_labels.py --dry-run   # 先看 15 条 gh label create 命令（含 红线待改）
python scripts/init_labels.py             # 创建/更新标签
python scripts/init_issues.py --dry-run   # 看将创建的 5 个种子提案 Issue（标题、标签、正文 slug 注释）
python scripts/init_issues.py             # 真正调用 gh issue create（幂等：同标题已存在则跳过）
```

**上线前检查清单（真实 GitHub / Pages，建仓后、公开前逐条做）**：

- [ ] 仓库 Settings → Actions → General：Workflow permissions 选 **Read and write permissions**（`vote-ledger.yml` 要写 `contents` / `issues` / `actions`）。
- [ ] 仓库 Settings → Pages → Build and deployment → Source 选 **GitHub Actions**（公开仓免费；首次不选好，`deploy-pages` 会报 pages 未启用）。
- [ ] **`main` 分支保护 / ruleset**：机器人用 Contents API 直接 PUT `data/ledger.json`、`data/snapshot.json` 到 `main`，所以不要给 `main` 开「必须走 PR / 必须通过状态检查」的规则（需要的话给 `github-actions[bot]` 开 bypass）。否则写盘会被 403/422 拒绝，账本与展厅都不更新。
- [ ] 跑一次 `python scripts/init_labels.py` 与 `python scripts/init_issues.py`，确认 5 个种子 Issue 正文里有 `<!-- slug: 001-雨的第七种写法 -->` 这类注释（展厅靠它挂票）。
- [ ] 手动 `workflow_dispatch` 一次 `vote-ledger.yml`，看日志里 `ledger_written` / `snapshot_written` / `pages_dispatched` 为 true，且 `data/snapshot.json` 出现 5 条种子提案（有 `issue_number`）。
- [ ] 用一条测试 Issue 走闭环：评论 `/vote 2` → 等十几秒 → Issue 正文出现「📊 算力券实时统计」、`data/snapshot.json` 票数 +2、Pages 展厅票数更新；再试 `/claim`、`/confirm`、`/unclaim`。
- [ ] 红线隔离演练：新建一个含禁词的测试 Issue（加 `提案` 标签）→ 机器人挂 `红线待改`、发一次提醒、`data/` 与展厅均不含该词、`check_public_redlines.py` 仍 exit 0、Pages 照常部署 → 改干净正文 → 自动恢复。
- [ ] 真实浏览器 + 手机各开一次展厅地址，点筛选（难度/画幅/招募导演/已上映）、排序、详情弹层。

---

## 上线后要维护的三件事（给主理人）

1. **每天**：`vote-ledger.yml` 的 cron 会做一个全量回放：清掉过期且没进度的认领、把账本/快照写回 `data/`（内容有变才提交），并显式触发 `pages.yml` 重建展厅；每次有人评论 `/vote`、`/claim` 等指令，或有人编辑/删除评论、主理人改 Issue 标题/正文/标签时也会走同一条路径即时重算，投完票展厅马上能更新。
   - **社区提案被挂 `红线待改`**：说明标题/摘要里有公开红线禁词，已自动隔离（不进 snapshot/展厅）。提案人改干净标题或正文后机器人自动摘标签恢复，不用重新提交。
2. **种子提案 Issue**：建仓后跑 `python scripts/init_issues.py` 一次性创建 5 个种子提案 Issue（正文带 `<!-- slug: 001-雨的第七种写法 -->` 与 `提案`、`状态:征集中`、难度标签，并附提案全文与统计区占位）；之后给任何已有 Issue 正文加一行 `<!-- slug: 对应目录名 -->`，展厅就会把投票数据挂到对应种子提案上。**社区成员自己用模板提交的提案**（没有对应 `proposals/` 目录）也会自动以「社区 Issue 提案」卡片出现在展厅并参与冲刺开机大区，详情里显示摘要、券数、状态、认领与跳转 Issue 的入口。
3. **每月开机确认**：达标的提案由主理人人工确认名额，把未排上的保持 `状态:冲刺开机` 并备注「进入下期」；认领确认用 `/confirm @导演`（确认后自动摘 `导演认领中`、进入 `状态:已认领`），试映/上映手工改状态标签；上映后把成片外链、导演、提案人、共创者写进 `data/releases.json`。
4. **共创者名单**：在 `data/contributors.json` 里按提案目录名或 Issue 号登记贡献者（例：`"001-雨的第七种写法": ["github登录名", {"github": "登录名", "type": "分镜"}]`），或写进 `data/releases.json` 同提案条目的 `contributors`；机器人同步时合并进 `data/snapshot.json`，展厅详情「共创者名单」就会显示。

---

## 种子提案（原创，欢迎投票与认领）

| 编号 | 标题 | 一句话 | 时长 | 画幅 | 难度 |
|---|---|---|---|---|---|
| 001 | 《雨的第七种写法》 | 一位盲人气象员用六种语言听过雨，第七种，只有站在屋檐下的那个小孩听得见。 | 60 秒 | 竖屏 9:16 | 中 |
| 002 | 《最后一班渡轮》 | 末班渡轮永远晚点七分钟，船上的乘客都在等一个不会再回来的人——除了船长。 | 60 秒 | 横屏 16:9 | 中 |
| 003 | 《失物招领处的哑巴钟》 | 失物招领处堆满无人认领的雨伞、钥匙和照片，只有那一口停走的落地钟，在午夜准点敲响。 | 60 秒 | 竖屏 9:16 | 低 |
| 004 | 《会唱歌的旧收音机》 | 旧货摊上淘来的老收音机只播一个频道：一个从没听过的电台，在给二十年后的你点歌。 | 30 秒 | 横屏 16:9 | 中 |
| 005 | 《先别叫醒月亮》 | 小城里有个不成文的规矩：月亮累了，就一起把灯调暗——今晚，灯忽然灭不掉了。 | 30 秒 | 竖屏 9:16 | 高 |

每条提案的完整内容（钩子、60 秒节奏表、6 镜头分镜、风格参考词、难度与算力点预算、授权状态）在 `proposals/<编号-标题>/proposal.md`，展厅里点「看分镜」也能看到。

---

## 许可证与版权

- **代码**（`scripts/`、`tests/`、`.github/` 工作流等）：[MIT](LICENSE)。
- **提案故事文本**（`proposals/**/proposal.md` 以及作为提案提交的 Issue 正文与评论中的故事创意）：[CC BY 4.0](LICENSE-CC-BY-4.0.md) 或按投稿条款约定——**投稿即授权**：你保留署名权，授予本项目非独占、可再许可的改编与拍摄权，允许「一题多拍」。
- **红线**：禁止搬运侵权剧本、未授权真人肖像/名人换脸、血腥违法或政治敏感题材；具体见 [GOVERNANCE.md](GOVERNANCE.md)。
- **AI 标识**：AI 生成的画面、配音、配乐发布时按平台规则标注「AI 生成」。
- 本项目的公开身份只以「AI 实践者／内容创作者／开源发起人」出现。
