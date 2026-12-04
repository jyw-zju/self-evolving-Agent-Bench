# 撤回的题

从 `accepted.md` 撤回的题按原样收在这里。撤回时同一个提交里：题包移出 `before-delivery/tasks/`／`before-delivery/tasks-internal/`，证据目录移出 `before-delivery/evidence/`（放 `archive/experiments/<案例>-<slug>/evidence-withdrawn/`），`accepted.md` 的整条移到本文件，在「状态」一行写撤回日期与理由。题包留在 `testcopies/<案例>-<slug>/`，运行与评审记录都不删。

`check_task.py` 会拦：本文件里出现的 slug 若仍在交付架上，就是 FAIL。

---
