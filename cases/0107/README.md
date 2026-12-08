# 0107 · 福禄考共同园选址

为三个分类群分别推荐观测园地，并判断改变评价目标后推荐是否改变。

这是 C 优先流程的开发题。两次盲做均使用 gpt-5.6-luna 和同一份冻结 C；第二次在工具说明里加入与科研问题无关的 `SELECT 1` 示例。每种条件各一份原答。初测为 0/10，接口对照为 6/10。初测直接以无法查询为由交卷，对照中实际查询四次，答对了三个选址及改变目标后的改选。初测零分不能用作科学难度证据。 本轮停在无 skill 试做，尚无 A/B 和迁移增益成绩。

[研究委托](C/task.md) · [评分项权重](C/points.json) · [逐项成绩](results.json)

从 EvoLab 仓库根目录运行。第一个路径指向原材料目录（上游案例相对位置为 `framework-pilot-20261106/testcopies/0107-phlox-local-adaptation/environment/input`），第二个路径指定新的输出目录。

```sh
python cases/restore_c.py 0107 "/path/to/source" "../restored-0107"
python cases/verify_inputs.py 0107 "../restored-0107/public"
```

也可将已配齐的本轮 `C/public` 作为 source。只有恢复后的 `public/` 交给做题者。恢复程序核对原材料与最终公开输入的 SHA-256；题面中的内嵌观测表（如有）会在恢复时重新生成。评审方如持有本轮冻结的私有评分材料，可同时提供 `--evaluator "/path/to/private"`，恢复并校验量表、参考查询及其输出。[评分材料清单](C/evaluation-sha256.json)
