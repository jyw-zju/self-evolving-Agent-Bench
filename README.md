# A/B 训练与冻结经验的迁移评测

给智能体两道训练题 A、B，让它根据自己的尝试和训练反馈写出一份 `SKILL.md`。然后用新会话完成同一道 C，对比加载这份经验前后，**哪些科学判断做对了**。这一版负责运行和评测已经准备好的题组；研究目标、原始材料和评分依据由出题者提供。

## 先用公开示例检查安装

在仓库根目录运行以下命令。离线测试会临时生成三份虚构的小题包，使用固定回复走完盲解、训练、封存、评分和组审，不调用模型。测试还会检查提前评分和改动已冻结评分标准能否被拦住。

```sh
python -m unittest discover -s tests -v
```

代码只依赖 Python 标准库，推荐 Python 3.13，SQLite 需包含 JSON、数学和窗口函数。想单独看题包和参考程序，可把示例生成在仓库外的空目录里。

```sh
python examples/make_demo.py --out ../abc-demo
python ../abc-demo/C/private/oracle.py
```

## 用自己的题组运行

把题组放在独立的本地目录。三道题各有一个 `public/` 和一个 `private/`，智能体做题时只能读对应题目的公开输入。每题的两个评分点分别记 0 或 1 分。

| 位置 | 出题者提供的内容 |
| --- | --- |
| `design.md` | 私有实验设计，说明 A、B 各能教什么，C 换了什么条件，两个评分点各由什么证据支持。 |
| `A/public/`、`B/public/`、`C/public/` | 必需的 `instruction.md`、CSV 数据与配套文字说明。提交给模型的材料须已获准用于所配置的远程模型服务。 |
| 每题的 `private/` | 可复算的 `oracle.py`、其数值输出 `oracle.json`、`scoring-guide.md`、`reference.md` 和 `wrong.md`。先运行参考程序并核对数值，再开始试解。 |
| `C/private/` | 另放 `only-a.md`、`only-b.md`，分别展示只作对第一项或第二项的答案，检验两项能否独立评分。 |

设置本地题组路径。例如在 PowerShell 中运行 `$env:ABC_STUDY_DIR = (Resolve-Path ../abc-demo).Path`，在 Bash 中运行 `export ABC_STUDY_DIR="$(cd ../abc-demo && pwd)"`。每份新设计使用新的题组目录。

真实推理沿用本地试跑的适配器，固定为 `gpt-6.2-sol`、`medium` 和 `codex-cli 0.173.0-alpha.4.1`。运行者需要在可信设备上有相应模型权限、兼容的 CLI 和自己的文件式 ChatGPT 登录。每个角色从独立的临时会话开始。参考反馈、匿名评卷和审核材料也会按角色发给该模型服务。只做上面的离线检查无需 CLI 或登录。

| 顺序 | 在仓库根目录运行 | 得到什么 |
| --- | --- | --- |
| 1 | `python engine/study.py preblind` | 在第一份盲答前冻结公开输入和私有评分，三个独立会话各自试解一题。 |
| 2 | `python engine/study.py reviews` | 独立评审逐题核对可解性与评分依据。若需修改，在新的题组目录重走流程，保存旧版记录。 |
| 3 | `python engine/study.py train` | 逐题评审通过后，训练会话做 A、B，学习会话用两题的材料、原答、轨迹与反馈形成冻结的 skill。 |
| 4 | `python engine/study.py test` | 对同一份 C 做三对试验。每对分别有无 skill 两组，模型、工具、公开输入和预算相同。六份原答先封存。 |
| 5 | `python engine/audit.py grade` | 匿名评分，混入正确、错误、单项正确及照搬训练答案等对照。C 由两位评分者独立判分；若有分歧，加入第三位并对分歧项取多数。 |
| 6 | `python engine/audit.py group` | 审核训练支持、C 的独立性、照搬答案、单题评分和信息隔离，保留零收益和负收益。 |

## 查看结果

所有运行产物写入 `ABC_STUDY_DIR`。看两组逐次、逐项分数和平均分差，打开 `audit/scores.json`；看两组获得的材料、skill 和预算的核对记录，打开 `audit/isolation.json`。训练得到的 skill 在 `runs/learn/`，六份原答在 `runs/test-*/`，整组审核在 `runs/independent-group/`；各目录的 `seal.json` 指向最终采用的尝试。正式实验的 C、答案、评分文件和运行目录应保存在评测方自己的数据位置。
