# 0105 · 大山雀繁殖日历与食物错配

本案例使用 Wytham Woods 大山雀跨年繁殖记录，以及冬尺蛾幼虫的年度监测。原始科研数据与研究来源见 [Dryad 数据集](https://doi.org/10.5061/dryad.51c59zwjn)。历史题包使用冻结的数据副本和附加说明，五个文件的校验值见 [输入清单](C/input-sha256.json)。

A、B 和 C 由 gpt-6.2-sol 出题。A 用模拟标记个体训练跨年比较；B 用模拟季节和巢记录训练季节等权的平方错配。gpt-5.6-luna 做完两题后阅读训练反馈，生成一份冻结经验。[A 题](training/A/task.md) · [B 题](training/B/task.md) · [训练反馈](training/feedback.md) · [冻结经验](learned-skill.md)

| 版本 | 组装前实测 | 对照实验 |
| --- | --- | --- |
| [首版 C](C/v1/task.md) | A、B、A+B 直接照搬都得 0/2。个体固定效应配合季节等权的常规方法得 2/2，组装前退回。 | 冻结首版做本地诊断。无 skill 三次 7、8、7；带 skill 三次 6、4、7，满分 10。 |
| [返工版 C](C/v2/task.md) | 改查早晚时期能否用同一批雌鸟直接比较。核查两个时期的个体交集后，常规方法仍得 2/2，再次退回。 | 仅复核选点，无第二轮模型成绩。 |

首版两组都选对个体内比较和季节权重。带经验组的三份程序都把未取整的食物日期改为整数再计算，造成两个历史时期的错配数值失分。六份程序均在副本上复算过。原生两项程序分分别为 2、2、2 和 1、1、1。独立十分量表还评分推断边界、数据覆盖与解释。两版均未获正式 Harbor 验收。[逐项通过次数和各次得分](results.json)

在仓库根目录执行。第一条核对原题五份公开材料。另两条需要持有本次实验的授权 author 目录，使用本分支的原生代码重新冻结常规方法并复核两次退回结论。

```shell
python cases/verify_inputs.py 0105 "/path/to/author/C/public"
python cases/0105/recheck_selection.py "/path/to/author"
python cases/0105/recheck_selection.py "/path/to/author/v2"
```
