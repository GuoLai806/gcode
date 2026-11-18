# 初始化证据

2026-11-18，北京时间。现场检查为 macOS arm64，Python 3.12.13，pip 26.0.1。

| 证据等级 | 检查 | 结果 |
| --- | --- | --- |
| 实测 | `git ls-remote --symref origin HEAD refs/heads/main refs/heads/feat/reliable-harness-cu-20261105` | 默认分支 `main` 为 `e480127bc1590efadf505aca4a71f86ed95f6742`，历史交接分支为 `53b10f3a286989fd2be885a30deedf9fe66dca95`。 |
| 实测 | 对两提交比较 `gcode/`、`tests/`、`sidecar/`、`pyproject.toml` 和 `uv.lock` | 无差异。历史检出工作区干净。 |
| 实测 | `command -v gcode`、读取启动脚本并检查目标 | PATH 解析到本机 shell 脚本。其目标虚拟环境的 `bin/gcode` 和 `bin/python` 均不存在。 |
| 历史实测，当前回读 | 解析 `e480127` 的 JUnit | `tests=799 failures=0 errors=0 skipped=0`。 [原始 JUnit](https://github.com/GuoLai806/gcode/blob/e480127bc1590efadf505aca4a71f86ed95f6742/docs/development/reliable-harness-20261105/evidence/integration-delivery.xml) |
| 待确认 | 当前安装和回归、模型任务、旧任务实际状态库 | 待隔离启动与回归时核实。 |
