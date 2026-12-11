# C 先盲做，再出训练题

适用于开发题。科研出题者先用原始材料出 C，公布研究委托和独立作答所需数据。做题者在新的会话中只见公开输入。评测方保留评分器、参考解、原答和失分依据。用这个 C 选择训练方向后的复测属于开发实验，正式迁移需要另行留出任务。

下面用 `tg` 表示 `python tb-sci-bench/code/task_group.py`。文件路径按运行环境替换。首轮原材料、参考解和数据须先取得使用权限。

1. `tg draft-c --source MATERIAL --output C --model gpt-6.2-sol`。此步只出 C，出题提示默认带入 0279 的通用经验。可通过 `--lesson-bank DIR` 或环境变量 `TBS_AUTHOR_LESSONS` 加载其他已复核的出题经验。审核公开材料、参考解和量表后再冻结。已有 C 可以直接冻结。
2. `tg pilot freeze PILOT --pack C --public C/public --rubric C/private/rubric.md --points C/private/points.json --id dev-c --model gpt-5.6-luna --conditions public-sql-v1-medium-6x900`。评分点索引示例为 `{"precision":2,"decision":2,"delivery":1}`。量表解释每项的准则。C 目录整体被冻结；运行输出放在该目录外。
3. 在 EvoLab 仓库可用 `tg pilot trial PILOT --runner python ABSOLUTE_PATH_TO/engine/pilot_solver.py`。自带适配器使用公开文本、CSV 和只读 SQL，每次启动新的模型会话，限 6 步、900 秒、medium 推理。需要兼容的本机模型登录和 CLI。二进制科学数据或复杂工具链需改用能完整读取材料的隔离运行器。也可用 `pilot stage PILOT --output NEW_DIR` 导出公开输入，走现有团队环境后导入原答。复制目录本身不提供运行时隔离。
4. 使用冻结的量表和评分器逐项评卷。给 `trials/SESSION/trial.json` 的**副本**补上 `grader` 和 `scores` 后运行 `tg pilot record PILOT --receipt SCORED.json --answer SEALED_ANSWER`。外部运行可提供等价回执，须核实同一设置和独立会话，导入器只能核对记录，不能证明第三方运行过程。原答可为单份报告，或包含报告、程序等提交物的封存文件。只在评分侧存放这些文件。
5. `tg pilot status PILOT`。满分返回 `ceiling`；只有工程或未归因失分返回 `review_non_scientific_loss`；首次有科学失分返回 `repeat_blind`。有两份独立无 skill 答卷，在同一评分点漏了同一种科学判断，才会列入 `supported`。不要求总分恰好落在某个区间。
6. 将获准用于训练的评分点和错误类型写入 JSON，如 `{"precision":"unverified-assumption"}`。运行 `tg pilot target PILOT --targets SELECTED.json`，然后 `tg design --pilot PILOT --source MATERIAL --pack-root PACKS --output design.json --model gpt-6.2-sol`。用私有失分证据指导出题者，在独立观测上教适用条件和相应处理。原有照搬、单步省略和常规方法审查仍适用。C 须复用同一路径与版本，`author` 只构造训练题。为兼容历史、联合设计和未见留出，原先从零同时设计多题的入口可显式使用 `design --unpiloted-design`。
7. 按原有 `stage-skill / generate-skill / freeze-skill` 流程只从 A/B 提炼经验。用同一试做命令加 `--skill SKILL.md --revision v1` 重做 C，导入打分时也提供该文件。查看 `pilot status PILOT --revision v1` 中的逐项均分、原目标差和总分差。需要返工时使用 `design --pilot PILOT --after-revision v1 ...`，在新输出目录出下一版训练题；新 skill 用 `--revision v2` 复测。各版共用原始基线，保留每次结果。
8. `tg pilot lesson PILOT --id my-note --reviewer NAME --bank PRIVATE_BANK` 记录本轮结果对应的通用出题建议；可用 `--rule "经审核的通用说明"` 修改，并用 `--revision` 指定训练版本。下一次 `draft-c` 指向同一经验目录就会读取这些建议。写入前审核有无题目特有答案。模型做题和学习 A/B 时都不加载此目录。

**一项评分回执示例**。满分项只填 `earned`。未得满分要标记 `scientific`、`execution` 或 `uncertain` 并说明依据。科学失分还需稳定的错误类型、公开证据文件（相对 public）和应改变的决策。错误类型由评分者统一，程序按这个标记汇总，不替代科学评审。

```json
{"earned":0,"cause":"scientific","error_id":"unverified-assumption","public_evidence":"observations.csv","decision":"是否保留原精度标注","reason":"原答直接沿用了汇总表的精度，缺少对该假设的验证"}
```

## 已有 skill 的开发题

用现成的 skill 定考点时，给 `draft-c` 提供 skill 文件、论文证据摘录和可用数据。首版接受合计不超过 256 KiB 的 UTF-8 材料，论文中的图表可以先整理成带页码和表号的文本与 CSV。通过 `--public-data` 指定原样放入题包的源文件，该选项可重复使用。

```sh
tg draft-c --skill SKILL.md --skill-ref REPOSITORY@COMMIT --source materials --public-data materials/observations.csv --output C --model gpt-6.2-sol
```

模型返回结构化草案，由程序写成 `public/task.md`、公开数据、私有量表、参考解、评分程序和错解。先核对科学证据，再运行参考解和错解。冻结后的 `pilot trial` 使用相同的公开材料进行盲做。如果要复试，`--skill` 必须匹配出题时记录的文件摘要，并限于已验证且对应 skill 的评分点。

0279 的历史试验只有一次无 skill、一次带 skill，目标项均为 0/2。内置的一条经验只给出题者。历史数据可以回放验证分流，新增的独立重复要求不能用历史带 skill 那一次来补。
