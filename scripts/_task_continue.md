刚才宿主进程重启了（我修了一个系统 bug）。请接着往下做，不要重来。

已知情况，直接采信，不用再查：
- 你已经写了 core/ 的 5 个文件：`__init__.py`、`state.py`、`robot.py`、`apps.py`、`log.py`。
- 之前它们被系统的路径 bug 误写到了用户工作区，我已经把它们搬回 `workspace/omnios/core/`，内容没改。现在 `python -c "from core import ..."` 应该能在 `workspace/omnios/` 下直接 import。
- 那个 bug 已修复：以 `workspace/` `/app/` `/web/` `/scripts/` 开头的相对路径，现在一定落进项目根。

接下来按你原来的清单继续，剩下的是：无头模式、触屏外壳、verify.py 对照表。
两点提醒：
1. 动手前先 `ls workspace/omnios/core/` 确认文件都在，再读一眼你写过的内容，别重写一遍。
2. 无头模式的机器人必须和图形界面是同一个身体 —— 不要另造一份内存里的假状态。走 `robot/` 那个 HTTP 服务（8770），或者在 core 里复用同一份 sim 实例。你选一条，但要说清为什么。
