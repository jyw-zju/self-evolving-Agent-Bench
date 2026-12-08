# 科学任务组试点

### 核对公开输入，实算只省略一个判断的后果

新的双训练开发题组在照搬检查之后、组装之前要求本项检查。旧设计可通过给每个开发协议的 `tasks[C]` 增加 `decision_steps` 来复测。沿用 `audit-design` 和 `prepare` 入口。私有配置含 `public_root`（相对于协议目录或绝对路径）、`tables`（别名到相对文件名）、`file_sha256`（公开文件名到冻结指纹）、`sqlite_vm_steps`、`sql_template` 和 `steps`。本版支持 CSV/TSV 的分类科学结论。

SQL 返回一个包含所有评分字段的 JSON 对象。模板中 `{{a}}`、`{{b}}` 各出现一次。每个角色登记 `judgment`、`conclusion_field`、`decision_labels`、`full`、`skip` 和 `skip_reason`，以及 `visibility`。后者指定要核查的 `table`、支持计算的 `observed_columns`、代表该判断已给出的 `supplied_column`、预期取值 `supplied_values` 及其科学含义 `reason`。出题或审查者负责将判断映射到真实公开材料，检查其他公开文件中的等价线索；执行器核验已登记的表头、取值和输入指纹。未登记的设计不会因缺少证据而放行。

执行器在同一组只读表及同一预算下分别执行完整方法、替换 a、替换 b，并沿用 C 原有的分项计分。公开输入已提供判断时直接注明，即使误用对照会改变结论也不能给该训练点记功。相同结论、等价答案、参考计算失败和缺证分别记录。结果位于 `decision_step_screen.tasks[C]`，含三份答案、逐项评分、运行错误和每个训练点的输入证据。

### 选考点时先试交训练答案

为开发协议的每个 C 在 `tasks[C].training_answer_files` 登记训练参考文件。键为该 C 的 `training.a`、`training.b` 所指的实际任务 ID，值为文件列表，例如 `[{"path":"train-a/sentinels.json","sha256":"<该文件的 SHA-256>","target":"sentinels.json"}]`。源路径相对于协议所在目录；`target` 是 C 要接收的文件名。当前选考点执行器支持顶层为 JSON 对象的分项提交。A、B 应使用各自在训练观测上算出的文件。私有协议和这些文件只交给评测侧。

直接运行 `audit-design design.json --probe-protocol probes.json --output audit.json`（使用下文同一个 task_group.py 入口）。摘要和 `training_copy_screen` 记录 A、B、A+B 在 C 上的实际得分。全分优先退回；两份文件作用于同一输出位置且内容不同，不能用拼接替代原样提交。三份都没命中的分项仍须检查其他捷径与科学证据。新生成的双训练开发设计默认要求这个检查；旧开发设计可在协议中登记文件以启用。`prepare` 在组装前重验文件指纹并执行同一检查。

## 开发题组在组装前怎样检查常规方法

对新的开发设计，先保留候选考点逐项错解检查，再用整道 C 检验预先选定的常规方法。第一版执行器接收 CSV/TSV 表格。出题者在私有 `plan.json` 中填写 `version: 1`、统一预算 `sqlite_vm_steps`、按测试题 ID 索引的 `tasks`，以及按预登记顺序排列的 `methods`。每题填写 `public_root`、公开文件清单 `files`、表名到文件的映射 `tables` 和全体方法均须提交的字段 `required_outputs`。每种方法填写 `id`、依据公开材料选它的 `rationale`，以及按测试题 ID 索引的 `sql`。每条查询用公开表计算一行一列的 JSON 对象。为保证判断可复现，核对查询确实计算了答案，登记表中只列做题者可以看到的文件。

```bash
python3 tb-sci-bench/code/task_group.py freeze-methods design.json --probe-protocol probes.json --plan plan.json --output methods.lock.json
python3 tb-sci-bench/code/task_group.py audit-design design.json --probe-protocol probes.json --method-lock methods.lock.json --output audit.json
```

同一方法须完成全部测试题，报告保留完整答案、分项得分和并列者。任一方法执行失败则等待补测。最高分的单一方法全对时停止组装。如果它有错，先读报告中的实际失分，再给同一次检查加 `--method-review review.json`。复核文件用 `lock_digest` 关联冻结版本，`tasks[测试题ID][评分点]` 记录 `method_id`、出错的 `field`、原样的 `submitted_value` 及 `cause`。若归因为科学判断（`scientific`），再填写 `public_file`、`public_quote`、`training_task`、`training_support`（`present` 或 `missing`）与 `training_reason`。文件输出问题用 `export_only`，超出观测所支持范围用 `outside_scope`。复核者负责判断引文在科学上是否足以作决定。

可附 `--blind-run` 读取同版本、已封存的单 C 无 skill 试做。通过逐项检查且确有证据支持剩余判断时，给 `prepare` 传同一套 `--probe-protocol`、`--method-lock` 及适用的复核、盲做参数。执行器会在创建目录前重算。旧开发设计可显式传入冻结的方法配置来复测。
