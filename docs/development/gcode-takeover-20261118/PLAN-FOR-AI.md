# GCode 接手执行记录

下一项实施为恢复可重复的启动基线。本文仅覆盖 GCode。2026-11-18 完成初始化和只读核对，安装、当前回归和真实模型任务待验收。

## 工作入口与决定

- 仓库为 `GuoLai806/gcode`，默认分支 `main`，已从远端读回 `e480127bc1590efadf505aca4a71f86ed95f6742`。历史交接分支 `feat/reliable-harness-cu-20261105` 固定到 `53b10f3a286989fd2be885a30deedf9fe66dca95`。两者在 `gcode/`、`tests/`、`sidecar/`、`pyproject.toml`、`uv.lock` 无差异。后续实现从复核后的主线开独立工作区。 [历史交接与技术决定](https://github.com/GuoLai806/gcode/blob/53b10f3a286989fd2be885a30deedf9fe66dca95/HANDOFF.md)
- 项目为 Python 包，要求 Python 3.11 及以上，使用 Textual、SQLite 和 Hatchling。开发依赖由 `pyproject.toml` 的 `dev` dependency group 声明，仓库有 `uv.lock`。基线无已跟踪的 GitHub Actions 工作流。需求和验收沿用 `docs/development/` 下的双版本记录与证据，源码目录规则入口为 `AGENTS.md`。
- CLI 入口为 `gcode.__main__:main`。基线开启工作目录下的 `.gcode/debug.log` 后才处理 CLI 参数。默认任务库相对于工作目录位于 `.gcode/runtime/runs.sqlite3`，旧任务实际工作目录和状态库仍待核对。用户配置从 `~/.gcode/config.yaml` 与项目 `.gcode/` 读取。 [核对记录](evidence/initialization.md)

## 实施和验收

1. **隔离安装。** 记录候选完整提交、解释器和依赖环境。优先在可用的 `uv` 上用 `uv sync --locked --python 3.12`，接手机器也已验证 Python 3.12 和 pip 可用。使用 venv 与 pip 时，用支持依赖组的 pip（25.1 或更新）执行 `python -m pip install --group dev -e .`，记录解析后的版本。历史 README 的 `.[dev]` 与现行依赖组声明有出入。
2. **实际命令入口和回归。** 在临时工作目录使用该环境生成的 `gcode --help`，再用同一解释器执行 `python -m gcode --help` 和 `python -m gcode.runtime.recover --help`。在源码根目录运行 `python -m pytest -q`，保存命令、退出状态、用例结果和环境。历史 JUnit 为 799 项通过、0 失败、0 错误、0 跳过，作为对照。 [历史验收清单](https://github.com/GuoLai806/gcode/blob/e480127bc1590efadf505aca4a71f86ed95f6742/docs/development/reliable-harness-20261105/DELIVERY.json)
3. **真实路径。** 在独立的临时工作目录和配置环境，使用已授权的模型，默认权限下完成一次可核对的小文件任务。记录 CLI 退出状态、预期文件与实际结果。若要更换日常快捷命令，先保留原脚本副本，再指向已验证的安装并从正常 PATH 复验。发现失败时保留测试输出与状态副本，必要时回退快捷命令；旧状态库和既有任务原地保留。
4. **旧任务恢复。** 先核对活动进程、工作目录、状态库与任务范围，再用 `python -m gcode.runtime.recover inspect --db <db> --scope <scope>` 核对结果未知的写入。取得独立证据和相应授权后才执行 `reconcile`。保留 SQLite/WAL、回执和工件。
5. **功能顺序。** 多 Agent 实施以新需求为触发。优先让技能分叉复用普通子任务的派生流程，验收父权限上限、共享预算、持久化上下文和技能工具白名单，并回归普通子任务。SuperAgent 保留为研究材料，后续电脑操作先核对侧车身份和能力，再按该轮范围安排真机验收。 [历史取舍与已知缺口](https://github.com/GuoLai806/gcode/blob/53b10f3a286989fd2be885a30deedf9fe66dca95/docs/development/handoff-20261110/PLAN-FOR-AI.md)

后续候选按需求、开发、评审和复盘记录验收。真实模型、旧任务及 GUI 操作用各自会话中有效的授权。公开仓库仅提交脱敏证据，凭据、私人配置和实际任务数据保留在本机。

[用户版](PLAN-FOR-YOU.md) · [项目入口](README.md)
