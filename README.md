# 科学任务组的构造与冻结经验迁移评测

**看做题对照实验**，从[实验代码与复算说明](experiments/evolab-16/runner/README.md)进入。这里可以找到[三条件训练与作答](experiments/evolab-16/runner/engine/legacy/trial.py)、[五条件经验生成](experiments/evolab-16/runner/engine/methods.py)、[八条件轨迹实验](experiments/evolab-16/runner/studies/trajectory/run.py)和后续消融与跨项目复验。

开发新题组可从[C 先盲做，再出 A/B](Sci-Harbor-task-group-transfer/tb-sci-bench/examples/task-group/C先盲做.md)开始。先检查目标模型实际漏掉哪条科学证据，再决定是否投入训练题。

最新的 [0279 和 0105 开发案例](cases/) 包含训练材料、测试委托和有无冻结经验的实测对照。更新后的[组装前选点检查](Sci-Harbor-task-group-transfer/tb-sci-bench/examples/task-group/README.md)会试交训练答案、分别省略关键判断，并用预先冻结的完整常规方法复核 C。

本项目研究智能体能否把在两个科研项目 A、B 学到的方法，用到条件发生变化的新项目 C。仓库保留了两版出题代码，也提供一条针对已备好题组的本地 ABC 评测流程。

| 从哪里开始 | 代码和提示词 | 能做什么 |
| --- | --- | --- |
| 了解原版 TBS 怎样出一道题 | [Sci-Harbor-dev-btian](Sci-Harbor-dev-btian/) · [单题协调提示词](Sci-Harbor-dev-btian/tb-sci-bench/prompts/coordinator.md) | 从科学材料确定考点、准备公开输入、组织参考解与评分器，再做逐题检查。 |
| 查看在 TBS 上增加的题组设计 | [Sci-Harbor-task-group-transfer](Sci-Harbor-task-group-transfer/) · [题组协调提示词](Sci-Harbor-task-group-transfer/tb-sci-bench/prompts/task-group-coordinator.md) · [题组程序](Sci-Harbor-task-group-transfer/tb-sci-bench/code/task_group.py) | 设计 A、B、C，把 C 的每个迁移评分点对应到训练证据、可复用的方法和要重新判断的条件；生成逐题任务书，接入单题流程，再运行对照、审核和报告。 |
| 已有 A、B、C，想用模型自己的作答经历做实验 | [本地 ABC 评测](engine/study.py) · [匿名评分](engine/audit.py) | 让模型先做 A、B，再根据自己的原答、工具调用和参考反馈写出 `SKILL.md`。在全新会话中分别有、无这份经验做 C。 |

![科研任务组流程，包括 A/B/C 设计、TBS 逐题构造、冻结经验后的迁移校准和题组独立审核](docs/task-group-transfer.png)

图中 **a、b** 对应题组设计和逐题构造；私有迁移表供出题者和审核者使用。**c** 画的是题组扩展的默认方式，模型从 A、B 获准使用的输入和参考答案提炼经验。本地 ABC 评测则额外给学习会话提供模型自己的训练作答与操作记录。**d** 核查训练题是否支持目标方法、C 是否需要独立判断、照搬答案能否得分、评分器是否可靠，以及测试信息是否与学习过程隔离。题组质量和 skill 带来的分数变化分别报告。

### 两版代码的来源

原版取自本地 `Sci-Harbor-dev-btian` 的 [dev/btian 提交 6032c7b1](https://github.com/TianBian95/Sci-Harbor/tree/6032c7b144a4e5156c568809468ab63c173859eb/tb-sci-bench)。题组版取自以该提交为父版本的 `feat/task-group-transfer`，提交为 `870786e836b207cb7b60fb5fa96a9db76a08c96b`。两个目录保留原有的相对路径，可直接比较同名文件。仓库根目录的 `engine/` 是后续 ABC 试跑整理出的实现。

两个目录公开可复用的出题代码、提示词、模板、校验程序和虚构示例。公开版使用可配置的材料目录和运行环境，并从说明中移除了真实案例与内部运行记录。真实题库、原始数据、隐藏答案、评分密钥和实际作答轨迹由评测方另行保存。访问原仓库需要相应权限。

### 先跑一个虚构题组

从仓库根目录执行以下命令，最后一个参数指定一个尚不存在的输出目录。示例使用固定策略演示组题、冻结经验和逐项汇总，可在本地运行。真实模型试做另需配置 Harbor、Docker 和模型服务。

```sh
python Sci-Harbor-task-group-transfer/tb-sci-bench/examples/task-group/offline_demo.py --work ../tbs-group-demo
```

对照原版，可从[单题检查程序](Sci-Harbor-dev-btian/tb-sci-bench/code/check_task.py)开始。理解扩展的新增逻辑，可按[题组程序](Sci-Harbor-task-group-transfer/tb-sci-bench/code/task_group.py)、[照搬答案检查](Sci-Harbor-task-group-transfer/tb-sci-bench/code/task_group_probe.py)、[真实试做入口](Sci-Harbor-task-group-transfer/experiments/tools/run_eval.sh)的顺序阅读。

在自己的材料上使用 TBS 时，`bank.py` 通过 `BANK_SOURCE_ROOT` 定位材料目录，通过 `BANK_INSTANCES` 定位私有实例目录。真实试做请在 Linux 环境中配置 Harbor、Docker 和模型服务；可通过 `HARBOR_BIN` 指定本机安装的 Harbor，通过 `SCI_ENV_FILE` 指定运行配置。公开版不附带实验室服务器配置。

## 本地 ABC 评测

### 先用公开示例检查安装

在仓库根目录运行以下命令。离线测试会临时生成三份虚构的小题包，使用固定回复走完盲解、训练、封存、评分和组审，不调用模型。测试还会检查提前评分和改动已冻结评分标准能否被拦住。

```sh
python -m unittest discover -s tests -v
```

代码只依赖 Python 标准库，推荐 Python 3.13，SQLite 需包含 JSON、数学和窗口函数。想单独看题包和参考程序，可把示例生成在仓库外的空目录里。

```sh
python examples/make_demo.py --out ../abc-demo
python ../abc-demo/C/private/oracle.py
```

### 用自己的题组运行

把题组放在独立的本地目录。三道题各有一个 `public/` 和一个 `private/`，智能体做题时只能读对应题目的公开输入。每题的两个评分点分别记 0 或 1 分。

| 位置 | 出题者提供的内容 |
| --- | --- |
| `design.md` | 私有实验设计，说明 A、B 各能教什么，C 换了什么条件，两个评分点各由什么证据支持。 |
| `A/public/`、`B/public/`、`C/public/` | 必需的 `instruction.md`、CSV 数据与配套文字说明。提交给模型的材料须已获准用于所配置的远程模型服务。 |
| 每题的 `private/` | 可复算的 `oracle.py`、其数值输出 `oracle.json`、`scoring-guide.md`、`reference.md` 和 `wrong.md`。先运行参考程序并核对数值，再开始试解。 |
| `C/private/` | 另放 `only-a.md`、`only-b.md`，分别展示只作对第一项或第二项的答案，检验两项能否独立评分。 |

设置本地题组路径。例如在 PowerShell 中运行 `$env:ABC_STUDY_DIR = (Resolve-Path ../abc-demo).Path`，在 Bash 中运行 `export ABC_STUDY_DIR="$(cd ../abc-demo && pwd)"`。每份新设计使用新的题组目录。

真实推理沿用本地试跑的适配器，使用 `gpt-6.2-sol` 和 `medium`。适配器支持 `codex-cli 0.173.0-alpha.4.1` 与 `0.174.0-alpha.17`。运行者需要在可信设备上有相应模型权限和自己的文件式 ChatGPT 登录。每个角色从独立的临时会话开始。参考反馈、匿名评卷和审核材料也会按角色发给该模型服务。只做上面的离线检查无需 CLI 或登录。

| 顺序 | 在仓库根目录运行 | 得到什么 |
| --- | --- | --- |
| 1 | `python engine/study.py preblind` | 在第一份盲答前冻结公开输入和私有评分，三个独立会话各自试解一题。 |
| 2 | `python engine/study.py reviews` | 独立评审逐题核对可解性与评分依据。若需修改，在新的题组目录重走流程，保存旧版记录。 |
| 3 | `python engine/study.py train` | 逐题评审通过后，训练会话做 A、B，学习会话用两题的材料、原答、轨迹与反馈形成冻结的 skill。 |
| 4 | `python engine/study.py test` | 对同一份 C 做三对试验。每对分别有无 skill 两组，模型、工具、公开输入和预算相同。六份原答先封存。 |
| 5 | `python engine/audit.py grade` | 匿名评分，混入正确、错误、单项正确及照搬训练答案等对照。C 由两位评分者独立判分；若有分歧，加入第三位并对分歧项取多数。 |
| 6 | `python engine/audit.py group` | 审核训练支持、C 的独立性、照搬答案、单题评分和信息隔离，保留零收益和负收益。 |

### 查看结果

所有运行产物写入 `ABC_STUDY_DIR`。看两组逐次、逐项分数和平均分差，打开 `audit/scores.json`；看两组获得的材料、skill 和预算的核对记录，打开 `audit/isolation.json`。训练得到的 skill 在 `runs/learn/`，六份原答在 `runs/test-*/`，整组审核在 `runs/independent-group/`；各目录的 `seal.json` 指向最终采用的尝试。正式实验的 C、答案、评分文件和运行目录应保存在评测方自己的数据位置。

## EvoLab 16 组开发实验

[题目索引与逐次成绩](experiments/evolab-16/README.md)覆盖三条件、五条件和 15-R 跨项目复验。运行 `python -B experiments/evolab-16/runner/check.py --table` 可从 453 条公开记录重建成绩表。[实验代码索引](experiments/evolab-16/runner/README.md)列出了各轮入口、允许使用的训练信息和重跑依赖。
