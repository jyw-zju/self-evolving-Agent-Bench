# 交付包工具

将此目录与已审阅的 `tasks/`、`metadata/`、`reviews/` 和 `rollouts/` 放在同一交付根目录。实际任务、审查意见和运行记录由交付者提供。

- `evaluate.py --root <交付根目录>` 核对任务、元数据和逐次成绩。
- `review_acceptance.py --help` 查看评审材料检查的输入。
- `rollout.sh <任务标识> <阶段>` 通过 Docker 和 Harbor 运行给定题包。可先用 `oracle1` 和 `nop` 核对参考解及空提交，再按已配置的模型运行实际求解。已有同名运行会保留。使用 `HARBOR_BIN` 指定 Harbor 程序，`HARBOR_PYTHON` 指向已安装 Harbor 的解释器，`DELIVERY_ROOT` 指定交付根目录。模型服务和身份信息由运行者按所选阶段在本机环境中配置。
- `rollout_manifest.py --help` 查看生成或核对运行清单的参数。
