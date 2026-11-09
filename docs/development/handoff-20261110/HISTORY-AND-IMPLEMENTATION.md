# GCode初始差距、开发历史与实现映射

[用户版](PLAN-FOR-YOU.md) · [AI版](PLAN-FOR-AI.md)。本页筛选原跨项目研究/交付内容，来源hash见evidence/history-sources.json；不复制私有Pi实现。

初始GCode=221c870f8cc0872e6704a0140f1dd9923ac66a5c；Pi核心1.0.4和pi-subagents0.76.1分别比较循环/投影与后台任务/Worktree。自有原生CU桥是独立系统，不能算Pi核心自动拥有的能力。对照以固定源码和只读探针为依据，没有完整端到端性能胜负。

|旧问题|发现与证据范围|实际改造|
|---|---|---|
|G01目录|相对ReadFile探针读到父目录；不是完整子任务事故|Tool.invoke+ContextVar让路径、权限与I/O一致，不用全局chdir|
|G02共享任务|两个JSON实例顺序创建就覆盖前一任务|SQLiteWAL短事务、CAS，rename无法解决多作者覆盖|
|G03工作树|Git非零返回被当零改动；未实际删树|未知fail-closed，共Git锁、归属、进程登记封存和新鲜清理计划|
|G04工具证据|清理删除被保留消息引用的文件；中等输出仅截断|先存内容寻址工件，旧引用别名兼容，GC只计划|
|G05循环/摘要|摘要停止原因、溢出删前缀、schema刷新有分叉风险|复用Agent.run，正常摘要/九节验证，source_history先fsync，用户原文保留|
|G06后台/消息|内存状态与读后删除难以恢复|持久run/通知/journal/claim-ACK，unknown不重放|
|G07权限|子后端可能默认放宽；shell不是OS沙箱|普通child继承父ceiling与共享budget；技能fork缺口另列|

旧源码：[ReadFile](https://github.com/GuoLai806/gcode/blob/221c870f8cc0872e6704a0140f1dd9923ac66a5c/gcode/tools/read_file.py)、[共享任务](https://github.com/GuoLai806/gcode/blob/221c870f8cc0872e6704a0140f1dd9923ac66a5c/gcode/teams/shared_task.py)、[工作树检查](https://github.com/GuoLai806/gcode/blob/221c870f8cc0872e6704a0140f1dd9923ac66a5c/gcode/worktree/changes.py)、[压缩](https://github.com/GuoLai806/gcode/blob/221c870f8cc0872e6704a0140f1dd9923ac66a5c/gcode/context/manager.py)。探针与源码发现分开，不把组件探针称为完整用户事故。

## 为什么没有照搬初始提案

统一AgentRunner最后复用Agent.run事件源，兼容TUI；显式context使用Tool.invoke+ContextVar，避免改所有第三方签名。会话schema与旧引用继续兼容，保存完整source_history而非直接复制Pi公共保留边界协议。窗口沿用实际10k/至少5条/上限40k，未采用原提20k，也未证明10k最优。内容寻址工件保留旧别名，清理只dry-run。多任务默认并发4、深度2、累计spawn32是策略约束，不是吞吐优化结论。工作树保护成果优先，禁止按年龄自动删或-B重置。CU采用独立sidecar连接已有桥，公开授权不包含原桥和完整context hook移植。

## 开发与验收时间线

11-05固定源码、隔离探针和详细规格；11-05→06分别修内核/状态/CU，保留基线失败与定向修复记录；11-06最终799、构建身份、干净安装、真实模型CLI、有限CU并快进当时main。11-07后仅框架/工作流研究与进度文档，控制层未开发。11-09→10本次交接补入口和历史映射，业务代码保持main=e480127一致。

摘要/预算/未知动作、来源恢复和安装失败都沿[阅读顺序](READ-FIRST.md)的原始报告回看；完整回归数按最终DELIVERY，历史阶段不改成799。新AI先理解技能fork缺口，再等用户下一轮方案。
