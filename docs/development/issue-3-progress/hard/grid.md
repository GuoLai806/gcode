# Grid 程序归纳实验

[实跑结果与局限](results.md)。来源为 [ARC-AGI-2 官方仓库固定提交](https://github.com/arcprize/ARC-AGI-2/tree/f3283f727488ad98fe575ea6a5ac981e4a188e49)，许可 Apache-2.0。[冻结清单](grid.json) 记录源归档摘要、顺序摘要、题目和示例摘要及统一说明。原网格、官方源码和模型答案不随仓库发布。

## 固定选题

只用官方 training 分区的 1000 题检查网格格式。对 evaluation 分区全部 120 题，取 UTF-8 字符串 `gcode-issue3-arc-v1/` 加原始文件名去扩展名后的 SHA-256，按十六进制升序，平局按原始文件名排序。固定前 30 题，其余保留原序。程序核对输入重复、网格结构及内容摘要，不显示留出数据。正式题号为 `grid-001` 至 `grid-030`，共 90 组示例和 41 组留出测试。题目与分组不依赖模型成绩。

## 与官方答题方式的区别

模型拿到每题的 train 示例和统一说明，提交一个 Python 程序。每个网格的首行为高、宽，随后每行给出对应颜色整数。题目自己的 test 输入和输出都不提供给模型。提交冻结后，宿主在隔离进程中逐一运行该程序，按空白分词精确比较尺寸及所有单元。全部通过才算代码通过。官方直接作答会提供测试输入供求解者预测输出；这里要求程序在看不到测试输入时归纳规则，成绩不能当作官方 ARC 分数。公开数据也不能排除训练污染。

## 离线重建

使用上述固定提交的原始 ZIP 快照，输出到新的私有目录。脚本仅从本地读取，校验归档、选题顺序、公开示例和完整案例，写出匿名题库与原始许可文件。

```sh
python -B -m scripts.rebuild_grid "$ARCHIVE" "$DATA"
python -B -m pytest -q tests/test_grid.py tests/test_hard_judge.py tests/test_hard_progress.py tests/test_hard_worker.py
```

本次沿用 [formal v2 协议](protocol.md) 的首次作答共享、主管决策、独立评审、预算以及并发设置，协议标识为 `grid-progress-v2`。仅使用 `--split formal` 和独立输出目录，避免复用其他任务的缓存。离线预检使用替代工人核对模型可见数据的字段和示例摘要，真实题集只走公开判题。留出判定路径用合成案例测试。

## 运行 A 组

下列命令用于新的独立实验。先按上文准备题库，使用支持沙箱的 macOS 环境，将 `OUT` 设为新的私有目录。前两条会使用 `DEEPSEEK_API_KEY` 发出付费请求，第三条只对冻结的程序本地计分。公开摘要不能代替原始冻结记录。

```sh
python -B -m scripts.hard_progress --data "$DATA" --out "$OUT" --split formal --stage initial
python -B -m scripts.hard_progress --data "$DATA" --out "$OUT" --split formal --stage arm --arm A
python -B -m scripts.hard_progress --data "$DATA" --out "$OUT" --split formal --stage score --arm A
```

核对 `$OUT/formal/A/score.json` 的 `summary` 和 `tickets`。首稿和最终代码都需通过两侧测试，缺稿仍计入全样本分母。
