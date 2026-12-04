# 进库与判定的题包

**题包一进库（有效 `qwen1 = 0`，进 `before-delivery/tasks/` 与 `before-delivery/evidence/`）就在这里追加一条**，之后每补完一次运行、每次改版，都更新该条的「运行结果」表、「状态」「版本」「验收哈希」「运行证据」。本文件与 `before-delivery/tasks/`、`before-delivery/tasks-internal/` 一一对应，**只收进库与已判定金、银、铜的题**；撤回的题把整条移到 `withdrawn.md`。测试中与停止的题看 `validation.md`。`check_task.py` 会拦：交付架上的题包在本文件里找不到自己的 slug、条目的版本或验收哈希与题包不一致、或该 slug 已在 `withdrawn.md` 里，都是 FAIL。

状态只有两种：**进库，待补齐**（还有运行没跑，判定写「待补」）、**已判定：金／银／铜**（可多选，运行与理由齐全）。运行齐了三个标准都不满足的，撤回。判为撤回的题不留在本文件，见 `withdrawn.md`。

单题通过的判据：

1. 交付题包过官方 26 项静态检查（`python3 -I tb-sci-bench/code/official_checks.py <题包>` 26/26），`[agent].timeout_sec` 为 28800；
2. `oracle1`、`oracle2`、`oracle3` 在**同一包哈希**上都是 1，`NOP` 是 0，且每条负例只挂它自己那一项；运行记录的 `task_checksum` 与定稿题包哈希一致；
3. `pipeline_gate.py` 的 design、evidence、review 三个阶段都通过；
4. 金、银、铜标准（`docs/science泛化数据需求.md` §2，口径见 `tb-sci-bench/knowledge/acceptance.md` §2）：在同一包哈希上 Qwen 8 次、Opus 5.5 与 GPT-6.1 sol 各 4 次，满足至少一个标准的单题要求，正确性 `p_corr_pass_any | p_corr_human` = 1；
5. A01–A09 有证据。

`p`（单次全对概率）只作记录与解释，不参与通过判定。

**撤回**：已收录的题判为撤回（运行齐了金银铜都不满足、判出题包缺陷、改版后不再合规）时，同一个提交里：题包移出 `before-delivery/tasks/`；证据目录移出 `before-delivery/evidence/`，放 `archive/experiments/<案例>-<slug>/evidence-withdrawn/`；本文件的整条移到 `withdrawn.md`，在「状态」一行写撤回日期与理由。

---

## <案例号> — <一句话题目>

| 项 | 值 |
| --- | --- |
| 案例号 | |
| 状态 | 进库，待补齐 / 已判定：金／银／铜 |
| 进库日期 | |
| 出题模型 | |
| 出题框架版本 | |
| 交付 slug | `<slug>`（官方 slug，最多三段、不带案例号） |
| 题包目录 | `before-delivery/tasks/<domain>/<field>/<slug>/` |
| 运行证据 | `before-delivery/evidence/<案例号>-<slug>/<版本>/`；评审意见 `before-delivery/evidence/<案例号>-<slug>/评审意见.md` |
| 交付目录 | `delivery-general/tasks/<domain>/<field>/<slug>/`（判定满足金银铜之一后导出；未导出写「—」） |
| 领域 | |
| 版本 | |
| 验收哈希 | |
| 官方静态检查 | 26/26 |
| 参考论文 | |
| 数据来源 | |
| 数据格式 | |
| 数据大小 | |

### 运行结果（同一验收哈希；完整成功记 1，否则记 0；无效运行不填，写在备注；未跑的格留空）

| 模型 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen（qwen4-max） | | | | | | | | | |
| Claude Opus 5.5 | | | | | — | — | — | — | 本项目跑第 1 次，第 2–4 次另行补跑 |
| GPT-6.1 sol | | | | | — | — | — | — | 另行补跑 |

另：oracle1、oracle2、oracle3、NOP（同一哈希）。

### 指标（`code/pass_rate.py --case <案例号>` 复算；样本不够的留空）

| 指标 | Qwen | Opus 5.5 | GPT-6.1 sol |
| --- | --- | --- | --- |
| 有效运行数 n／完整成功 c | | | |
| `pass@1` | | | |
| `pass@4` | | | |
| `pass@4.avg` | | | |
| `pass@8` | | — | — |
| `p_corr_pass_any`（强模型任一次成功） | — | | |

### 标准判定

| 标准 | 单题要求 | 实测 | 结论 |
| --- | --- | --- | --- |
| 正确性 | `p_corr_pass_any \| p_corr_human` = 1 | | |
| 金 | 强模型、Qwen 的 `pass@4.avg` 均 ≤ 0.5 | | |
| 银 | 强模型 `pass@4` > Qwen `pass@4` | | |
| 铜 | Qwen `pass@8` < 0.6 | | |

**判定理由**：逐条写数值从哪几次运行来、满足或不满足的原因；强模型写明取的是 Opus 5.5、GPT-6.1 sol 中哪一个。整批要求（银 `p3 > 0.5`、铜 `p4 > 0.4`）不在单题条目里判。

### 题目主要任务

### 构造用时

挂钟与实际作业分开写；被环境故障阻断的时段单独扣掉。

### 轮次

### 各次模型为什么失分

### 已知的取舍与遗留

### 证据指针
