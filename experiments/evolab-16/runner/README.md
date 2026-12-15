# 做题与冻结经验对照实验

这里收录 EvoLab 开发实验用过的求解、经验生成、对照和评分代码。看一次实验怎样从 A/B 走到 C，可以先读 [三条件的 `train_group` 和 `test_slot`](engine/legacy/trial.py#L275)，再看 [八条件的 `prep_views`、`learn` 和 `get_note`](studies/trajectory/run.py#L106)。

## 不调用模型就能核对什么

在仓库根目录使用 Python 3.11 或更新版本和带 SQLite 的标准库。保留 Python 的断言检查。

```bash
python -B experiments/evolab-16/runner/check.py
python -B experiments/evolab-16/runner/check.py --table
python -B experiments/evolab-16/runner/test_offline.py -v
```

- 第一条命令验证源码和公开成绩表的哈希，检查每个题号、条件和重复编号。它还会按历史代码重新生成八条件、训练信息、反馈、双范围和跨项目配对实验的排程，逐个比对顺序。最后用合成样例检查工具读取、SQL 重放、多文件提交、空答和技术故障等行为。
- 第二条命令从 [6 份 CSV](../) 的 453 条记录重建[成绩表](../README.md)。主项直接读 `primary`，原分读 `raw`，保留每题原有满分。可用它核对同分答卷的主项是否不同。
- 第三条命令检查表格一致性、重复或缺失位置、异常分数、文件篡改和目录覆盖保护。三条命令均不需要账号、原题或联网。逐份原答重新判分需要受限材料。

## 实验入口

下表的数量指协议计划的 **C 测试位置**，不含训练和生成笔记。多次作答可以落在同一题、同一项目上。只有前两行对应这次索引旁的公开 CSV。后续各轮提供代码和排程核验信息，成绩与轨迹仍由实验组织者保管。

| 实验 | C 位置 | 代码与比较内容 |
|---|---:|---|
| 三条件，含 15-R | 198 | [首批与 ESOL](studies/first/run.py) · [补齐与跨项目复验](engine/legacy/supervise.py) · [判分](engine/legacy/results_round.py)。同一道 C 分别只读公开题、附加自学笔记或附加一条模型预写规则。 |
| 五条件 | 255 | [首批 ESOL](studies/first/run.py) · [调度](engine/schedule_five.py) · [冻结](engine/methods.py) · [检索](engine/retrieve_five.py) · [试做](engine/solve_five.py) · [判分](engine/score_five.py)。每种方法与同类训练信息的普通总结对照。 |
| 新版 05 和 15 | 51 | [调度](studies/v2/schedule.py) · [训练](studies/v2/learn_v2.py) · [求解](studies/v2/solve_v2.py) · [评分](studies/v2/score_v2.py)。三、五条件各有独立基线，15 另加旧笔记。 |
| 八条件轨迹 | 456 | [总入口](studies/trajectory/run.py) · [三种新增方法](studies/trajectory/new_methods.py) · [工具和可见轨迹](studies/trajectory/solver_adapter.py)。19 个留出题版本，各 8 个条件，每项 3 次。 |
| ESOL 语句与行顺序 | 12 | [2×2 对照](studies/esol-order/experiment.py)。保留或删除冻结笔记中的一句话，同时改变预测表的物理行顺序。 |
| 配对实验 | 18 + 36 + 18 | [FreeSolv](studies/paired-free/run_pair.py) · [三个项目](studies/paired-three/run_pair.py) · [标尺证据](studies/paired-scale/execute.py)。分别保留各自的版本对、条件和预算。 |
| 其他小规模复核 | 9 + 6 | [葡萄酒数据复验](studies/wine-check/run_blind.py) · [逆合成试验](studies/retro/run.py)。后者把公开文本直接交给模型，工具预算为零。 |
| 训练信息消融 | 90 | [允许读取的字段](studies/information/ablation.py) · [执行](studies/information/run.py)。E0 无笔记，E1 只给 A/B 公开题，E2 再加自己的提交，E3 再加工具动作与返回，E4 再加成败标签。 |
| 反馈消融 | 54 | [条件定义](studies/feedback/ablation.py) · [标签复核](studies/feedback/feedback.py) · [执行](studies/feedback/run.py)。沿用上轮训练经历，比较不加标签、加成败、再区分内容与格式。 |
| 双范围对照 | 72 | [设计](studies/dual-scope/design.py) · [执行](studies/dual-scope/runner.py) · [审核](studies/dual-scope/audit.py)。比较相关与对照项目的普通总结和 ACE 笔记，另设无经验和预写规则。 |
| 跨项目决策复验 | 48 | [排程](studies/decision-pairs/design.py) · [执行](studies/decision-pairs/run.py) · [评分](studies/decision-pairs/judge.py)。两项目各两种版本，比较 E0、E1、E4 和在同一份 E4 上附加提醒的 E4R。 |

## 一份经验怎样影响 C

1. **确定训练信息。** 三条件的 `skill` 可以看 A/B 公开材料、自己的提交、可观察动作、训练反馈和训练参考解。`rule` 只看公开 A/B，由模型预写，未经真人专家核准。五条件和八条件另行区分示范与轨迹。
2. **冻结并选择。** 普通示范总结和 [GDPevo creator](engine/methods.py) 同看两份训练示范。普通轨迹总结和 [ReasoningBank](engine/retrieve_five.py) 同看带成败标签的训练经历，后者用本地 MiniLM 对当前公开题检索一个训练任务。八条件新增 CLIN、ACE 和 Dynamic Cheatsheet 的离线适配。三者固定按 A 后 B 的顺序重放，Dynamic Cheatsheet 去掉了成败标签。各适配细节见 [ADAPTATIONS](studies/trajectory/new_methods.py#L30)。
3. **让求解器独立试做。** [作答接口](studies/trajectory/solver_adapter.py)记录公开输入、模型返回、工具动作与结果、提交和可得用量。每个 C 位置重新开始，测试输出不回写经验。要判断规则是否被采用，还需比对实际送入的文本、工具动作与最终决定。
4. **封存后评分。** [会话封存与故障处理](engine/legacy/trial.py#L129)和[分题评分适配](studies/trajectory/casebook.py)区分技术中断、空提交、原始分和主项。比较同轮基线，尤其留意八条件使用了新的公开材料读取方式。

## 在受限环境恢复目录

仓库按功能共用代码。原实验有各自的目录约定，脚本会检查历史依赖的字节哈希。以下命令只把源码写到一个**尚不存在的仓库外目录**，不会下载依赖或执行实验。

```bash
python -B experiments/evolab-16/runner/prepare.py ../evolab-runner-local
```

[release.json](release.json) 给出版本目录、文件映射、行尾还原规则和源文件 SHA-256。[plans.json](plans.json) 记录各批次的条件、计划数量及位置摘要。摘要按原顺序将每个位置写成 `[题号或变体, 条件, 重复编号, 实验线或空串]`，用紧凑 UTF-8 JSON 计算 SHA-256。公开 CSV 用排序后的位置核对，表中行序不代表模型实际完成顺序。

**实际重跑**需要 Linux、相应版本的 Codex CLI 和本人已有登录、原批次的协议与锁文件、受限题包、训练视图和评分材料。账号核验由宿主完成。依赖 `EVOLAB_ACCOUNT_SHA256` 的脚本需在宿主配置已核实的摘要。部分复验还读取上轮封存的笔记、工具轨迹或输入。请在独立副本中操作，保留原有校验。以八条件为例，准备好受限依赖后，在该版本目录中依次使用 `python -B code/run.py plan` 核对并锁定计划，`python -B code/run.py execute` 会调用模型。已有完整封存记录时可用 `python -B code/run.py replay` 重新评分。

- 五条件使用 [GDPevo](https://github.com/Prism-Shadow/GDPevo/tree/5082a777379156a048881e94940d640702e5e09a/evaluation/eval_workspace/codex_skill_creator_comparison) 和 [ReasoningBank](https://github.com/google-research/reasoning-bank/tree/ed80611788292ea739f1effd31f16c53823b8a0d/WebArena) 的固定版本。检索的本地编码器和选择代码也有哈希检查。扩展版可用 `EVOLAB_EMBED_RUNTIME` 指定本地资源路径，八条件读取首批版本的 `runtime/`。
- CLIN、ACE、Dynamic Cheatsheet 的上游文件及许可见[固定来源清单](studies/trajectory/method_sources/sources.json)。如已有相同目录结构的副本，准备源码时可追加 `--method-sources <本地目录>`，逐文件验证后放进对应目录。
- 受限目录需另备 `native_contracts.json`、各题的 `private/` 和原 ESOL 的 `replay/report.py` 等。ESOL 语句实验从 `private/ace-removal.txt` 读取要删的精确字节，并用原哈希核对删除结果。反馈消融从 `private/reviewed_content.json` 读取训练提交编号到审核依据的映射。这两个公开适配文件同时记录原版和公开版哈希。逆合成小试共用首批会话基类，保留专用的会话启动与退出实现。
- 真实题目、答案、运行记录、冻结经验、登录资料和第三方源码均未打入本目录。若要从新题组开始做一次完整的本地实验，可从仓库的[通用 ABC 入口](../../../engine/study.py)开始。
