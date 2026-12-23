# 使用 GCode 研发模式

研发模式可以接一份带验收标准的任务，让多名工人在不同工作树实现。控制器会检查真实测试结果、独立评审和集成候选。工人说「做完了」只表示它结束了自己的实现调用，交付完成由状态和可核对的证据决定。

1. 在受信任且工作树干净的 Git 项目中，把[研发规格示例](workflow.example.yaml)复制到 `.gcode/workflow.yaml`，填写真实需求、编号验收项、准确的可写文件和已提交的验收测试。一项验收需要至少一个测试入口。
2. 使用[模型配置示例](deepseek.example.yaml)，通过本机环境设置 `OPENAI_API_KEY`。官方 `deepseek-flash` 开启 `thinking: true` 时，GCode 发送 `reasoning_effort: high`。
3. 用以下命令启动。默认权限可能要求确认，研发 CLI 不会为后台 Agent 自动放行。可以通过现有权限文件允许所需的工具，也可以在专用、受信任的验收仓库显式使用 `--mode dontAsk`。研发模式仍会限制每个工单的写入路径。
4. 默认在 `AWAITING_APPROVAL` 等待。检查交付中的本地分支和 diff 后，用 `approve` 结束流程。批准会再核验候选与证据，当前分支是否合并由你决定。设成 `merge_policy: local-only` 可自动确认本地交付。

```sh
gcode workflow start --spec .gcode/workflow.yaml --config .gcode/deepseek.yaml
gcode workflow status WORKFLOW_ID --events
gcode workflow worker-log WORKFLOW_ID
gcode workflow worker-log WORKFLOW_ID TICKET_ID
gcode workflow worker-log WORKFLOW_ID TICKET_ID --attempt ATTEMPT_ID --offset 0
gcode workflow artifact WORKFLOW_ID DIFF_ARTIFACT_ID
gcode workflow approve WORKFLOW_ID --config .gcode/deepseek.yaml
```

用 `status` 查看工人进度，用 `worker-log` 列出本次工作流的工单与尝试。指定工单时默认读最新一次，每页 20 条，按返回的 `next_offset` 翻页。独立评审可调用只读工具 `WorkerLog`。日志来自实际调度的工具，展示调用时间、工具、工单内文件和执行结果标记，不含完整参数、文件正文或对话。工具执行完毕不代表工单通过验收。旧工作流未保存日志关联时无法追溯。

状态为 `BLOCKED` 时先检查原因。需求有实质变更时，用 `gcode workflow revise WORKFLOW_ID --spec .gcode/workflow.yaml --config .gcode/deepseek.yaml` 创建新版本，旧证据留在历史中。如果进程被杀掉，普通 `resume` 会保留未确认的那次执行。确认旧进程已结束，并检查工作树与工具回执后，才用 `resume --retry-interrupted` 重新推进。已确认的工单会复用，未确认动作会进入新的工作区。也可以用 `pause` 或 `cancel` 停止流程。

这一版的强制验收支持 macOS 上的 Python `unittest` 和 `pytest`。测试进程使用隔离环境。项目代码及验收测试本身应来自你信任的仓库。测试跳过、权限拒绝、预算耗尽、目标候选变脏以及必需工件丢失都不会被交付门禁视为成功。大于 96,000 字符的 diff 需要拆小。失败或已交付的工作树会保留供核查，本版没有自动清理入口。

[实现与验收记录](PLAN-FOR-AI.md) · [技术设计](DESIGN.md)
