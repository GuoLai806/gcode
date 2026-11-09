# GCode当前进度（2026-11-09）

执行可靠性改造和基础CU适配已完成，工程代码已进main；SuperAgent集成与进一步CU效果验收继续待办。[同决定AI版](PLAN-FOR-AI.md) · [快照](evidence/status-snapshot.json)。

已做的主要工作：主/子Agent共执行循环；任务目录/权限/缓存隔离；SQLiteWAL持久任务、消息、预算和工具回执；未知写入停写且不自动重放；压缩保存完整历史与用户原文；大输出哈希归档；Worktree保守核对清理。摘要结构不能保证语义无遗漏，预算不是在途硬上限，应用权限不是OS沙箱。

可选CU通过独立stdio适配器调用用户已有本机桥，公开库不捆绑私有桥源码/程序，默认不启用。历史验收有一次真实模型只读定位、两次非模型驱动的可逆界面动作、实际已安装headless模型读文件任务。尚无跨app成功率、稳定文本输入或与Pi速度/精度AB；终端团队后端缺可验证授权路径仍拒绝启动。

历史最终799项完整回归通过，干净wheel安装、148模块与6sidecar同源，独立评审及失败记录保留；本次未重跑测试或控制设备。实测macOSAppleSilicon，Linux需独立验收，Windows需适配。

核对前main e480127bc1590efadf505aca4a71f86ed95f6742已包含工程升级；feat/reliable-harness-cu-20261105为f4711a23c0481ca74110226be73b9165ddb19d24，ahead2/behind0仅README和调研文档，不是工程代码尚未入主线。本次文档提交不新增业务。

下一阶段等待用户决定：DeepSeekSuperAgent长期任务控制层、Pi更完整工程体验对照、进一步高精度CU及跨app评测、平台适配。已完成SuperAgent源码研究和工作流建议，但没有框架集成或效率AB，不写效率提升百分比。原Word未改；已备候选项目措辞，写“集成既有控制桥”，不写全部自研或全面超过Pi。

[工程说明](../reliable-harness-20261105/PLAN-FOR-YOU.md) · [证据索引](../reliable-harness-20261105/DELIVERY.json) · [CU使用和限制](../reliable-harness-20261105/cu-setup.md) · [SuperAgent建议](../superagent-workflow-fit-20261107/PLAN-FOR-YOU.md)。本次只整理进度，不启动开发、安装或后台服务；TUI/headless可用性依据历史安装验收，没有今天新的长期任务运行记录。
