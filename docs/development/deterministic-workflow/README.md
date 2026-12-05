# GCode 确定性研发工作流

研发模式由控制器锁住测试、独立评审、集成和交付。普通 `gcode` 及 `gcode -p` 继续走原有入口。产品不推送，不创建 PR，也不会改变用户当前分支。

- [使用说明与限制](PLAN-FOR-YOU.md)
- [实现与验收记录](PLAN-FOR-AI.md)
- [编码前技术设计与测试计划](DESIGN.md)
- [研发规格示例](workflow.example.yaml)
- [模型配置示例](deepseek.example.yaml)
