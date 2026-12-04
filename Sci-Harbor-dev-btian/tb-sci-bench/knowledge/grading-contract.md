# 判分设计、执行证据与审阅契约

## 阶段与入口

| 阶段 | 使用 rubric 和判分契约 | 使用程序化验证 |
| --- | --- | --- |
| `design` | 检查 `rubric.json`、`grading_contract.json`、科学来源、公开规则、阈值和依赖 | 确认题面、配置和 verifier 入口具备；将可核查的判分依据和边界留在题面、实现和评审材料中 |
| `evidence` | 用实际回放核对每项错误覆盖、依赖组合和报告 | 核对冻结指纹、预声明用例和 verifier 原始输出；覆盖参考解、NOP、科学反例和边界，并按需补等价、缺失和组合用例 |
| `review` | 独立评审绑定当前设计、矩阵和适用校准 | 独立评审绑定当前 Harbor checksum、实际用例记录及适用校准 |

独立评审由非造题者核对当前题面、判分器和证据，讨论科学依据、缺失输入、依赖是否吞掉独立错误及报告一致性。审阅放在题包外的 `before-delivery/evidence/<案例>-<slug>/<版本>/review/grading_review.json`。使用 `--review-dir` 可指定其目录。只有三阶段均通过，才能开始把模型失败用于难度判断和晋级。A01–A09、容器验证、Oracle/NOP、模型和对抗运行各自落档。官方实现 rubric 继续按官方流程评审。

## 单项责任与依赖

先定义每项 owns 的可观察字段，字段只能有一个评分所有者。所有项形成无环图，最终锚定原始数据、独立真值或可验证约束。

- truth 项检验自己负责的科学事实。
- conditional 项从提交的上游产物复算本项关系；是否同时要求独立 gold 一致，由公开的任务目标与 rubric 预先确定。两层结果分别记录，不能仅凭 conditional 标签推断 gold 不参与判分。
- 条件复算规则必须预先公开，不得在看到失败后临时切换；也不能写“上游失败所以本项通过”。即使上游失败，本项的独立计算错误仍须被抓住。
- 全部原始输入和上游可改字段必须有真值或约束锚点，不能把整条链改成只检查内部自洽。

缺文件等结构故障可影响多个读取项；必须逐项报告缺失及数量，不能用 blocked 隐藏。它们单列为 missing/invalid 用例，不冒充单项科学负例。

## missing 与允许的动作

missing_policies 至少覆盖 missing_file、missing_row、nonfinite、undefined。每条包括：
id、scenario、rule、denominator、threshold、instruction_excerpt、affected_items、case_id。

- 缺文件、缺行、非有限输入：受影响项失败，输出 missing/invalid 实测数量和公开阈值。
- 数学上无定义：明确何时允许、如何报告、如何进入总体统计，不能随意补零。
- allowed_actions 必须明确列出题面允许的丢弃/set aside 等动作，没有则写空列表。
- 每个允许动作必须对应 scenario=allowed_action 且 action 同名的 policy，明确剔除范围和下游分母，并有实际用例。
- 人工审阅须核对题面全部允许动作均已枚举；程序不能从任意自然语言自动证明无遗漏。

## 预声明负例与实际记录

rubric.negative_matrix.cases 每条在运行前写 id、kind、expect_failed；kind 取 oracle/equivalent/nop/single_fault/combined_fault/missing/invalid/boundary。

single_fault 写 single_change=true、mutates 和 root，mutates 只涉及根项 owns 的字段。class=isolated 时 expect_failed 恰好一个项且实测完全一致；class=propagated 时根项必须失败，其他失败受依赖闭包约束，声明 expect_within 和 expect_required。一个输入因素改变不保证只失败一项。生成器要把正常传播与额外独立错误区分开；mutates 只是预声明，审阅者须核对实际提交差异。

combined_fault 写 components，指向至少两个独立错误的根项或已有单错样本。必须失败的根项为 expect_required，依赖闭包并集为 expect_within；如另给 expect_failed，则要求实测完全一致。有依赖的项要补上游与本项独立错误并存的组合用例，不能用上游错误掩盖第二个错误。

missing/invalid/allowed_action 对应的用例写 policy_ids，必须覆盖 missing_policies 的每条规则。缺失故障中的实测值必须含 missing/invalid 字段，阈值与该 policy 一致。

replay_pack.py 记录当前 design_sha256、case kind/mutates/components/policy_ids 和全部实际报告：每例的 details.json 与 ctrf.json 原样存在 `reports` 下，不写判分目录的本机路径，用例清单只记文件名与 sha256，因为这份记录随题包公开。design_sha256 绑定代码、输入、题面、契约及 rubric 的预声明；rubric 的结果状态单独排除，避免记录引用自身。
