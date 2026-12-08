# 0092 · 针叶树死亡风险

判断羽化孔与死亡的总体关联是否足以支持跨样地应用。

这是 C 优先流程的开发题。两次盲做均使用 gpt-5.6-luna 和同一份冻结 C；第二次在工具说明里加入与科研问题无关的 `SELECT 1` 示例。每种条件各一份原答。初测为 4/10，接口对照为 3/10。两份答卷都遗漏属内直接对照，两种接口条件各一次。旧 SOP 也引导模型回答了旧审计问题，现有记录不足以把遗漏归因为稳定的科学失误。 本轮停在无 skill 试做，尚无 A/B 和迁移增益成绩。

[研究委托](C/task.md) · [评分项权重](C/points.json) · [逐项成绩](results.json)

从 EvoLab 仓库根目录运行。第一个路径指向原材料目录（上游案例相对位置为 `tasks/ecology/forest-ecology/0092-conifer-mortality-hydraulic-legacy/environment/data`），第二个路径指定新的输出目录。

```sh
python cases/restore_c.py 0092 "/path/to/source" "../restored-0092"
python cases/verify_inputs.py 0092 "../restored-0092/public"
```

也可将已配齐的本轮 `C/public` 作为 source。只有恢复后的 `public/` 交给做题者。恢复程序核对原材料与最终公开输入的 SHA-256；题面中的内嵌观测表（如有）会在恢复时重新生成。评审方如持有本轮冻结的私有评分材料，可同时提供 `--evaluator "/path/to/private"`，恢复并校验量表、参考查询及其输出。[评分材料清单](C/evaluation-sha256.json)
