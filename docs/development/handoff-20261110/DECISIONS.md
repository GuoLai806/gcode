# GCode选型与证据

[用户版](PLAN-FOR-YOU.md) · [AI版](PLAN-FOR-AI.md) · [历史映射](HISTORY-AND-IMPLEMENTATION.md)。

|决定|问题和理由|代价与确定程度|依据|
|---|---|---|---|
|ContextVar+共Agent.run|修父子目录/权限不一致和循环分叉|应用层约束；技能fork仍有独立入口缺口|[root决定](https://github.com/GuoLai806/gcode/blob/de3e9667296a3a33fcdde2ccb0e34504c5af281a/docs/development/reliable-harness-20261105/root-decisions.md)|
|SQLiteWAL/CAS/消息claim-ACK/journal|修JSON覆盖、丢通知、崩溃未知副作用|单机设计，未知停写与人工核对；非外部exactly-once|[state决定](https://github.com/GuoLai806/gcode/blob/de3e9667296a3a33fcdde2ccb0e34504c5af281a/docs/development/reliable-harness-20261105/state-decisions.md)|
|原历史先fsync+原文保留|摘要可能遗漏要求，恢复需精确来源|结构校验非语义无损；保留窗口沿用10k而非原拟20k|[实现映射](HISTORY-AND-IMPLEMENTATION.md)和[来源复审](https://github.com/GuoLai806/gcode/blob/de3e9667296a3a33fcdde2ccb0e34504c5af281a/docs/development/reliable-harness-20261105/evidence/user-xml-provenance-review.md)|
|内容寻址工件/流式Bash/保守Worktree|避免大输出丢证据、误删工作树|GC和清理先计划，不靠删除状态恢复|[状态工程](https://github.com/GuoLai806/gcode/blob/de3e9667296a3a33fcdde2ccb0e34504c5af281a/docs/development/reliable-harness-20261105/state-final-engineering.md)|
|独立stdio CU适配|复用已安装桥的身份/动作回执，不公开私有实现|有限smoke；本机桥依赖、文本输入和跨appAB未验收|[CU决定](https://github.com/GuoLai806/gcode/blob/de3e9667296a3a33fcdde2ccb0e34504c5af281a/docs/development/reliable-harness-20261105/cu-decisions.md)|
|SuperAgent先研究、不整体移植|主控持久任务有价值，但已有执行内核应保留|先统一所有child入口；无效率AB，架构等用户方案|[原型分析](https://github.com/GuoLai806/gcode/blob/de3e9667296a3a33fcdde2ccb0e34504c5af281a/docs/development/bvio-superagent-research-20261107/SUPERAGENT-INTEGRATION.md)|

## 最终验收口径

最终以[DELIVERY.json](../reliable-harness-20261105/DELIVERY.json)799为准，source7a962ad97433142b3b3c84b59cda429e8cfacb42bbd08a30dfa2c3036550fb88，wheel930b1081088b0134e472d2202170b244c27f69bba11ef6684ea6b2a166073829，148模块与6sidecar一致。基线35failed/516passed/19errors和历史792/794/798未删除。state-final-engineering末尾794属于旧阶段。真实模型CLI文件任务、一次模型CU只读定位、两次恢复动作各有记录；不算跨app成功率。

## 缺口与下一步

GC-H1技能fork未继承父权限与共享预算，未来控制层先统一入口；GC-H3原拟20k和Pi保留边界协议未实施，没有10k/20k参数AB。应用权限不是OS沙箱，预算不是在途硬限制，摘要结构不保证语义无损。CU依赖使用者桥，跨app/文本输入/Pi效果AB、所有context hook等价未测。macOSAppleSilicon已测，其他平台待验收。SuperAgent仍是研究，用户尚未选择开发方案。
