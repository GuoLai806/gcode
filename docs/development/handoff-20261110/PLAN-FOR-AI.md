# GCode接手执行依据

[用户版](PLAN-FOR-YOU.md)同决定。基线de3e9667296a3a33fcdde2ccb0e34504c5af281a，文档分支 `feat/reliable-harness-cu-20261105`；main=e480127bc1590efadf505aca4a71f86ed95f6742已有最终工程代码，后续差异仅README/docs。本轮不改产品版本。

## 范围和验收

本轮只交接：问题来由、选型/替代方案、规格差异、最终源码/产物身份、恢复边界和后续。HISTORY/DECISIONS/READ-FIRST/current-state及GitHub ref/tree/blob回读验收；不重跑799、CLI、CU，不重启服务、安装、整合main或开发SuperAgent。先前其他项目等方案的暂停继续有效。

## 实现与接口

Agent.run统一普通主/子执行，run_to_completion为事件消费者；Tool.invoke(params,ToolExecutionContext)经ContextVar提供任务局部目录、权限和缓存，兼容既有execute(params)。具体源码在agent.py、tools/base.py、tools/agent_tool.py；runtime/store.py/tool_ledger.py/budget.py/notifications.py用SQLiteWAL、短事务与CAS。

外部动作先journal，结果unknown fence持久保留，不自动重放；人工recover inspect/reconcile保留审计。消息claim→持久通知→ACK，JSONL/checkpoint/通知合并。摘要正常结束且九节非空；source_history先fsync再替换投影，真实用户原文保留，超过30000字符拒绝压缩。实际近期目标10k、最少5msg、上限40k、tool-pair对齐；原拟20k与Pi firstKeptEntryId/source_range未实施。

工件内容寻址SHA，Bash完整流落盘；GC目前dry-run。Worktree公共Git目录锁、登记/封存进程与归属、新鲜计划CAS，自动清理关闭。终端team无授权传递时拒绝。预算暂停缺失usage后的请求，不硬停在途请求；应用权限非OS沙箱。

CU独立NDJSON/stdio sidecar动态hello/schema/身份/manifest，未知投递回执保留；--cu-config只取使用者私有配置，原桥不捆绑。当前真实MCP SDK2.3.0 snake_case属性/wire camelCase兼容，1.x仅替身形态验证。所有细节与default以源码/root/state/cu-decisions为准。

## 已知GC-H1

skills/executor.py:97–105 execute_fork直接Agent(permission_checker=None)，没有父ceiling、共享预算、spawn上下文；app.py和handlers/skill_register.py可达。普通AgentTool子任务统一并不关闭此入口。799通过也不代表这个缺口已测或已修。以后控制层授权后，先统一全部child入口并做真实权限/预算继承验证，本轮只记录。

## 依赖、运行、证据与恢复

Python3.12/Textual/SQLite，macOSAppleSilicon实测；Linux未完成实际验收，Windows需适配。真实云凭据与CU bridge由owner安全提供，不复制秘密。依[READ-FIRST](READ-FIRST.md)先看最终DELIVERY.json→root/state/cu→现行源码及任务相关测试。新AI核对分支、worktree、installed模块hash、state_dir、进程与在途动作再执行。

最终799、source7a962ad97433142b3b3c84b59cda429e8cfacb42bbd08a30dfa2c3036550fb88、wheel930b1081088b0134e472d2202170b244c27f69bba11ef6684ea6b2a166073829；148模块+6sidecar匹配，干净安装与真实模型CLI通过。baseline35failed/516passed/19errors以及各阶段修复/真实usage和压缩来源失败保留。详见DECISIONS，CU仅有限验证，摘要无普遍语义保持率或CU跨appAB。

恢复先inspect/reconcile未知动作，保留新状态与fence；旧版使用兼容副本，不更换state_dir绕过unknown。CU关闭前确认自己的owner/run及known idle，Worktree未经新鲜计划不删。文档修错后继普通提交；本轮无schema迁移、安装或部署。

后续SuperAgent持久控制层、进一步CU、多平台及其他项目联动待用户方案。发布只HANDOFF/README/新目录，排除私有Pi源码、原桥/GUI、聊天、Word、DB和凭据；新增逐文件回读，业务文件不变。
