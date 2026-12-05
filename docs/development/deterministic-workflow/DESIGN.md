# 确定性研发工作流 v0.1

2026-12-06。基线 `e480127`，以用户消息提供的完整十四节规格为需求来源。工作目录和下载目录未找到同名独立文件。目标仓库是含 Python Agent、SQLite 及 Pydantic 的 GCode，不是另一个 Node/Pi 项目。

## 已核对的路径

| 现有代码 | 调用链与复用 | 风险及明确处置 |
| --- | --- | --- |
| `gcode/__main__.py`、`gcode/app.py`、`gcode/agent.py` | CLI 和 Textual 驱动同一个 Agent；标准回复或 ExitPlanMode 生成 LoopComplete，run_to_completion 还会报告异常、限制和取消 | 研发入口独占控制，模型回复只结束阶段调用；只有数据库中的 COMPLETED 对应成功交付。普通 CLI/TUI 沿用原路径。 |
| `gcode/tools/agent_tool.py`、`gcode/teams/{spawn_inprocess,shared_task,mailbox}.py` | 现有进程内 Team 句柄、共享任务和 SQLite 邮箱；普通 AgentTool 另有前台、后台和 skill fork 路径 | 研发阶段禁用可继续派生的工具；通过 Team 句柄按 DAG 运行 Worker，任务和回执由宿主录入。共享任务与邮箱是投影，工作流事务为完成的权威依据。 |
| `gcode/skills/{loader,executor}.py`、`gcode/hooks/{events,engine}.py` | SkillLoader 解析用户指定文件或内置测试、评审，SkillExecutor 显式激活；现有 HookEngine 包围 Agent 调用 | 手工 Skill 或 Hook 只是阶段输入，不能写入门禁。研发角色不加载仓库 Hook。旧 skill fork 不继承完整权限，研发角色不注册 LoadSkill。 |
| `gcode/worktree/{manager,setup}.py` | WorktreeManager 负责登记、Git 锁及创建；默认 setup 会复制 .env、忽略文件并配置全局共享 hooksPath | 为研发工作树关闭 setup 与 Git hooks，不引入密钥副本。只写新工作树和分支，保留冲突与历史，原始检出不合并。 |
| `gcode/permissions/{checker,rules,sandbox}.py`、`gcode/runtime/{budget,tool_ledger,artifacts}.py` | ScopedRuleView 把工作树路径映射回父策略；所有角色共享持久预算；现有 Bash 捕获命令退出码与日志工件 | 工作角色只开放内置文件工具且校验工单路径，评审只读，拒绝任意模型命令、Git、MCP、CU。宿主仅运行操作者明确配置的 unittest/pytest 受信入口。当前仍要求目录与测试代码受信，应用层校验不是 OS 沙箱。 |
| `gcode/runtime/{store,journal,recover}.py` | RunStore SQLite WAL 与 CAS 事件，Agent 持久工具回执和检查点 | 独立 workflow 表复用同一连接机制和 runtime 数据目录。每次开始副作用前登记 attempt，完成与状态在 SQLite 事务提交。重启发现未知 attempt 留在 BLOCKED；人工核对并确认后只在新工作区继续。 |

## 阶段与证据

```mermaid
flowchart LR
    REQUIREMENTS --> PLAN --> IMPLEMENT --> TEST
    TEST --> REVIEW --> INTEGRATE --> DELIVERY_GATE
    DELIVERY_GATE --> COMPLETED
    DELIVERY_GATE --> AWAITING_APPROVAL --> COMPLETED
    TEST --> REWORK --> IMPLEMENT
    REVIEW --> REWORK
    INTEGRATE --> REWORK
    DELIVERY_GATE --> REWORK
```

- 操作者提交独立 YAML 输入（原需求、范围、AC 编号、受信测试与覆盖关系、允许修改的文件，相当于授权边界），不覆盖项目文档。Supervisor 使用需求 Skill 输出结构化明确项或待澄清项，待澄清保留状态并用 revise 升版。再规划工单及依赖，每个 AC 均被覆盖且依赖无环。文件冲突由精确文件范围串行处理。
- 每个工单从固定 Git base 加入依赖成果，在独立工作树完成。宿主确认仅授权路径变化、保护验收测试、建立候选提交，打包 Worker 自测所需证据：受信测试在每个阶段适用快照运行，单工单没有独立测试时明确记录由整组测试负责。按依赖拓扑顺序串行集成候选。集成先产生预览候选用于测试和评审，随后正式集成工作树重新执行受信测试与独立评审并绑定最终提交。
- 阶段内 Agent 可提出计划、完成叙述和评审请求。测试执行、状态转移、读回提交、评审身份及验收引用由程序控制；模型不具备写工作流存储的工具。选择分阶段外层编排可保留旧工具和 TUI 行为。模型格式错误有限次重试，各阶段共享预算与墙钟限制。
- 证据包含命令、退出码、日志 hash、commit/tree、AC、角色、attempt 与需求版本。交付前重读 Git 并校验当前指纹、测试覆盖、证据是否存在，以及独立评审的引用与阻断项。需审批时停在 AWAITING_APPROVAL，审批再次验证快照与证据。
- 返工优先定位受影响 AC/文件，将工单与其下游置为待执行，保留历史工件；交叉失败无法定位时重跑相关组。升版、集成或修改使旧证据与当前候选不匹配。默认只提供本地集成分支和报告。
- CLI 自工作树根运行 `gcode workflow start/status/pause/resume/cancel/revise/approve`；默认单独命令显式启用。运行配置与模型公开身份存快照，密钥只从环境注入。关闭研发模式保留普通模式；取消有未交付状态。

## 实施及测试顺序

1. 明确命令和模型输出数据契约，增加合法转换表和以 SQLite 版本比较写入的工作流事件；验证非法转换、并发覆盖、重复恢复、缺漏 AC 和计划依赖。
2. 接入 Agent 调用的完成边界、权限与受信测试执行机制；用一个 Worker 的真实 CLI 入口模拟早退、测试非零、独立评审和篡改证据。
3. 接入 Team 调度、邮件回执和 Worktree 组装，验证两个 Worker 并行、依赖等待、同文件冲突、返工、最终集成重新验证、保护用户改动。
4. 完成暂停、恢复、取消、升版、审批、耗尽停止；杀进程检查数据库和工作树真实状态，确认动作不会因重启被盲目执行。
5. 全量 pytest、安装后的可用性和真实 DeepSeek Flash/high 合成任务，并行对照采用预先锁定题目与独立判题。只有完整配对且固定参数的运行才报告对比数，模型演示范围另记。

开发阶段应保留可审查的提交。运行与评测使用隔离配置和仓库。回退到基线 CLI 仍可运行，工作流数据库和已创建工作树保留用于排查，不执行清理或远程发布。
