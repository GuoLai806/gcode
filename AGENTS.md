# GCode 项目入口

- 新接手先读 [GCode 接手记录](docs/development/gcode-takeover-20261118/PLAN-FOR-AI.md)，核对当前代码基线、运行动作和验收记录。
- 安装和测试以 [pyproject.toml](pyproject.toml) 为准。使用隔离环境验证候选版本，并把新测试证据放在对应的 `docs/development/` 任务目录。
- 恢复旧任务前，先确认工作目录、运行进程和状态库。对结果不明的写入用恢复工具的只读检查入口。
