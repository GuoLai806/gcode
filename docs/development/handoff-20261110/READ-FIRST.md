# GCode接手阅读顺序

先读[AI版](PLAN-FOR-AI.md)，再按下列顺序复核。历史报告中的“正在开发”和旧计数以本次交接的版本表为准。


1. [最终DELIVERY](../reliable-harness-20261105/DELIVERY.json)、[root选择](../reliable-harness-20261105/root-decisions.md)。
2. [state决定](../reliable-harness-20261105/state-decisions.md)、[状态工程](../reliable-harness-20261105/state-final-engineering.md)，旧794尾注只作历史。
3. [CU决定](../reliable-harness-20261105/cu-decisions.md)、[配置](../reliable-harness-20261105/cu-setup.md)、[来源复审](../reliable-harness-20261105/evidence/user-xml-provenance-review.md)。
4. [技能fork源码](https://github.com/GuoLai806/gcode/blob/de3e9667296a3a33fcdde2ccb0e34504c5af281a/gcode/skills/executor.py#L97)、[技能契约审计](../bvio-superagent-research-20261107/evidence/gcode-skill-contract-v2.json)。
5. [SuperAgent原型集成分析](../bvio-superagent-research-20261107/SUPERAGENT-INTEGRATION.md)、[工作流建议](../superagent-workflow-fit-20261107/PLAN-FOR-YOU.md)。


全部既有文档的路径与Git blob见[归档索引](evidence/existing-documents.json)。复现按对应阶段的REPRODUCTION或交付说明执行；本轮没有重跑业务测试。
