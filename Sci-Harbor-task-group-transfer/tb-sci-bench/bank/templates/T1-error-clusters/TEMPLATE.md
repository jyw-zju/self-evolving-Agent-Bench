# T1 注入错误簇：模板说明（v1）

## 1 题目形态
- 真实素材经整层重合成（挡联网回连），在合成底数据上注入 ≥ 30 个错误簇、≥ 5 族；交逐行 `flagged_rows.csv`（`table,_row_id`）。
- 判分：簇召回 = 1（簇内任一行被标即找到）且行精度 ≥ θ。θ 由面板规则定，不贴参考解。
- 题面只写错误的类别定义（不可能 / 与同一单位其他记录矛盾 / 派生字段与来源不符；记录约定不算错；矛盾两侧同属一簇；缺行由同单位剩余行承接），不写生成机制和族清单。

## 2 适用素材（`bank.py screen` 的打分依据）

加分：多表且有跨表键；字段之间有能写成规则的领域约束（单位与量程、跳问逻辑、时间窗、处方与问卷、解剖与术式、评分规则）；能按单位整层重合成；约束种类 ≥ 5 族，其中一半要领域知识。
## 3 组成与分工
| 部分 | 位置 | 共用 / 每素材手写 |
| --- | --- | --- |
| 序贯 CART 重合成、保秩抖动 | `generator/core.py` `cart_synth`、`jitter_at_precision` | 共用 |
| 注入框架：插件注册、`pick`、`label`（错误侧 + 对侧）、增删行、两侧标注 `add_witnesses` | `core.py` `Registry`、`Subtype`、`Injector` | 共用 |
| 输出：行序打乱、随机 `_row_id`、簇号打乱、labels/meta | `core.py` `emit` | 共用（参数在 spec.emit） |
| 运行器、私有种子只记 sha256 | `generator/run.py` | 共用 |
| 判分（簇召回 + 行精度） | `grader/score.py` | 共用；题包 `tests/checks.py` 包一层 |
| 清点：干净底数据零命中、领域参照核对、参考规则召回、无标签对侧探针 | `qa/census.py` | 共用；规则本身在 adapter |
| 联网回连 defense_grid | `qa/defense_grid.py` | 共用；adapter 给 `defense_frame` |
| 负例矩阵：只交对侧行、留一簇、整表全标、整样本全标、诱饵、随机 3 倍、删除型承接行 | `negatives/matrix.py` | 共用 |
| 读源数据、合成规则（enforce）、表布局、各亚型插件（注入 + 检出规则 + 对侧枚举）、诱饵、领域参照 | `instances/<案例>-<slug>/adapter.py` | **每素材手写** |
| 族与亚型计划、合成参数、输出格式、θ | `instances/<案例>-<slug>/spec.json`（`spec.schema.json`） | 每素材填 |
- 判分器从 `pack_skeleton/tests/checks_reference.py` 起步：UTF-8（接受 BOM）、`csv.reader(strict=True)`、表头恰好 `table,_row_id` 两列；任何非空数据行多于两个字段、或 `(table,_row_id)` 不在交付表里，整份无效、两项都挂，题面照写这一条。只写 `reward.txt`，不写 `reward.json`。
