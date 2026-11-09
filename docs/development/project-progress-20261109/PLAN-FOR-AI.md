# GCode状态交接

[用户版](PLAN-FOR-YOU.md)，2026-11-09。[状态快照](evidence/status-snapshot.json)包括远端和历史证据hash。范围仅本目录双版/evidence和README入口；不改变源码、测试、模型、配置、sidecar、Pi或GUI。不合并/force/部署。本次无新依赖、业务接口、构建或模型评测。

功能基线：devf4711a23c0481ca74110226be73b9165ddb19d24，feat/reliable-harness-cu-20261105；main e480127bc1590efadf505aca4a71f86ed95f6742；ahead2/behind0仅docs/README。历史799tests、source_snapshot7a962ad97433142b3b3c84b59cda429e8cfacb42bbd08a30dfa2c3036550fb88；wheel930b1081088b0134e472d2202170b244c27f69bba11ef6684ea6b2a166073829，148模块/6sidecar同源、干净venv和真实headless已验收。主子共loop、task-local路径、持久邮箱/预算/journal/fence、原文压缩保留、artifact/Worktree、可选CU适配均已有，不因为旧笼统TODO重新标未实现。

验收边界：CU一项真实模型只读定位与两次非模型可逆动作非跨appAB；源桥不归档到public。摘要结构不证语义、token不为inflighthardcap、权限非OSsandbox、终端队友授权路径缺口保留。macOS已测，Linux/Windows未新增验收。SuperAgent只有研究/建议，正式控制层、memory联动、精度CU/完整PiAB暂停等用户方案；不擅自启动。

顺序：读远端/历史证据→文档→事实/链接/隐私核对→白名单普通提交→nonforce推送→逐文件ref/tree/blob验证→本机receipt。两个版本同决定且独立可读为验收；历史测试不重跑、不增加通过数。普通文档同步授权有效，未来方案待选择时按交互式弹窗。文档错误正常后继提交改，业务部署/回退沿用[原交付](../reliable-harness-20261105/PLAN-FOR-AI.md)。
