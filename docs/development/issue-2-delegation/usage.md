# 主管委派桌面任务

普通单 Agent 继续使用原有的 `--cu-config` 和权限设置。开启
`enable_coordinator_mode: true` 并设置 `GCode_COORDINATOR_MODE=1`，或显式使用
`--delegate-cu`，主管从会话第一轮开始只使用协调工具。创建、删除团队都不会恢复执行权限。

## 操作步骤

1. 在项目外准备自己的私有 JSON 授权文件，权限设为 `0600`。项目文件可被工人改写，不能用作授权来源。启动时只读一次，修改文件不会给正在运行的任务增加权限。
2. 从已提交的 Git 项目根目录启动。CU 配置沿用本机已验证的 provider 和共享设备目录。写入要求 CU 开启 `allow_write`，且原有父级权限明确允许相关动作。后台工人遇到需询问的动作会拒绝执行。
3. 告诉主管创建指定团队，按授权的名字和任务原文派出工人。使用新团队名，例如 `demo`。已有同名团队时系统会自动改名，改名后的团队不继承授权。授权只适用于一个进程内队友的第一轮任务，不能指定不同模型或自定义 Agent 类型。
4. 核对接收端状态和任务回报。结束、失败、取消后授权失效。新任务需重新指定授权。主管可以继续派出独立的项目检索、修改和审查任务。

```sh
gcode --cu-config "$HOME/.gcode/cu.json" --delegate-cu "$HOME/.gcode/desk-task.json"
```

启动后可输入「请创建 demo 团队，按 TeamCreate 返回的授权字段派工，核对结果后报告」。交互界面可用 `/tasks`、`/tasks info <task-id>` 查看进度，用 `/tasks cancel <task-id>` 请求取消。主管根据任务通知核对结果，再派出独立工作。

下例对应测试中的模拟设备。实际操作时将路径、应用、窗口 ID 和参数替换为可信 provider 的真实值。项目路径使用 `pwd -P` 的结果。工人工作区由项目、团队和工位决定，示例为 `.gcode/worktrees/team-demo+desk`。任务原文会提供给主管，操作参数会提供给执行模型，避免写入凭据。

```json
{
  "workspace": "/absolute/project",
  "team_name": "demo",
  "name": "desk",
  "prompt": "toggle",
  "app": "Fixture",
  "window_id": "w1",
  "observe": {"target": "task"},
  "operations": [
    {"method": "ax_action", "params": {"text": "after"}},
    {"method": "ax_action", "params": {"text": "before"}}
  ]
}
```

`observe` 是获准重复使用的 `ax_observe` 参数。只读查看可以省略 `operations`。其他调用按顺序逐条匹配完整参数，仅支持 provider 已声明且启用的 `ax_query`、`ax_action` 和 `window_keyboard`。每次操作前检查当前任务窗口的完整快照、应用和窗口 ID。provider 仍需保证操作绑定该窗口，不能把前台焦点当作目标。不能提供完整窗口证明的 provider 无法用于此类委派。

浏览器、手机当前没有可验证目标范围的专用驱动。主管和它派出的工人不通过 Shell、任意转发或未限定作用域的 MCP 工具代为操作。工人能在获准工作区内使用已启用的文件和检索工具，继续共享父级预算。普通单 Agent 的工具注册和授权方式不变。

## 核对回执

任务结果包含写入动作 ID 和投递状态。`delivered_unverified` 仍需核对现场。未决写入会把原本显示完成的任务标为 `unknown`。若显示 `delivery_unknown`，先用动作 ID 核对本机 CU 共享目录中的 `ledger.json` 及接收端状态。保留账本和锁，避免重发。sidecar 重启后仍拒绝未查清的写入。任务状态保存在项目 `.gcode/runtime/runs.sqlite3`，具体工具结果保存在工人工作区的 `.gcode/runtime/tool-calls.sqlite3`。

## 隔离复验

```sh
python -B -m pytest -q tests/test_coordinator_delegation.py tests/test_cu_transport.py
```

Node 测试使用临时 Git 项目、脚本化模型、本地 sidecar 和文件模拟设备。CLI 用例从派工到任务通知均使用真实引擎，独立读取设备值，验证 `before → after → before` 及两次写入的回执。中断和不明回执用例复查接收端调用次数以及重启后的停止状态。未操作个人桌面、浏览器或手机。
