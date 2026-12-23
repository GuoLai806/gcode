# 难题抽样与独立判题

[抽题清单](tasks.json)只含公开题目元数据、内容摘要和去重位置。[LiveCodeBench code_generation_lite](https://huggingface.co/datasets/livecodebench/code_generation_lite) 的 release_v6 使用 AtCoder、hard、标准输入输出。题号去掉 `atcoder-` 后就是 AtCoder 的任务 ID。原始版本标识与各分片 SHA-256 见清单。排名来自已冻结的 [AtCoder Problems 估计难度](https://kenkoooo.com/atcoder/resources/problem-models.json)快照，不能用后续更新的难度重排。

## 固定题目

按估计难度降序、ID 升序，沿用上次剔除原校准题后冻结的前 50 名。原排名清单 SHA-256 为 `19e51bd20a9719992405b3508cf6ca1d20018593577e6cc6a67a8cfafa793422`。本次抽样不读取历史模型答卷或分数。

- 正式集整批沿用此前的 30 题。按从 0 开始的位置取 `floor((2*j+1)*50/60)`，其中 `j=0..29`。
- 校准集按原顺序从剩余 20 题取 `floor((2*j+1)*20/12)`，其中 `j=0..5`。原排名为 4、14、22、29、39、47。第 39 名 `abc373_g` 接受任一合法的不交叉匹配，不能直接比较文本。开跑前将该位置替换为未使用且排名最靠前的第 2 名 `abc370_g`，其余题目不变。校准与正式集没有共同题目。

正式集复核了上次冻结的 30 份文件。完整重建时从 [ModelScope 镜像](https://modelscope.cn/datasets/livecodebench/code_generation_lite) 的 `resolve/master/<文件名>` 获取四个原始分片。镜像内容可能更新，各分片先与清单中冻结的 SHA-256 核对，再解析选定记录。所有 36 题均分别核对文件、题面、公开和隐藏测试的 SHA-256。图片缺失的纸张折叠和皇后攻击两题有文字定义，可按文字作答。正式集 `arc193_d`、`arc186_c` 和校准集 `abc382_g` 各只有一份批量隐藏输入，覆盖面应单独看待。

## 从本地原始分片重建

将 release_v6 原始 `test.jsonl`、`test4.jsonl`、`test5.jsonl`、`test6.jsonl` 放在同一个目录。进入仓库根目录，指定已存在的源目录和一个尚不存在的目标目录。完整重建后把目标路径传给实验的 `--data`。

```sh
python -B -m scripts.hard_prepare --source /path/to/shards --output /path/to/new-data
```

仅跑校准时可加 `--pilot-only`，只需要 test4、test5、test6。脚本按清单选择分片，不联网，不改动源文件，所有摘要通过后才创建目标目录。目标中含隐藏测试，请勿提交或传给模型。

`python -B -m pytest -q tests/test_hard_prepare.py` 使用合成分片验证完整重建、分组、摘要错误和归档拒收。使用上面的完整命令从四个真实分片重建后，正式 30 题和校准 6 题的全部文件、两个有序 ID 数组均与冻结版本逐字节一致。可用下面的 SHA-256 复核题号顺序。

| 文件 | SHA-256 |
| --- | --- |
| `formal.json` | `da9756af5984196284a3adf35271b71be12ce294db12fb18bf62d15c93e616ad` |
| `pilot.json` | `1ad4b7c63feb94bc52858934ce386d1667ac4e6c996677648d4cea946fa1a182` |

## 复核与评分

本地目录包含 `formal.json` 和 `pilot.json` 两个有序 ID 数组，以及 `cases/<id>.json`。文件不随仓库发布。用对应来源的记录重建时，字段依次为 `id`、`title`、`platform`、`timeLimit`（6）、`statement`、`starter`（缺省空字符串）、`fnName`（metadata.func_name，缺省 null）、`publicTestCount` 和 `tests`。测试按公开、隐藏顺序拼接，每项仅含 `input`、`output`、`testtype`。用 Python 的 `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()` 计算文件和测试数组摘要，题面取原文 UTF-8。压缩测试先验证源摘要，严格 Base64 解码，限制 zlib 展开为 512 MiB，使用 `pickletools.genops` 静态检查记录，只接受单个 Unicode 字符串及协议、分帧、记忆表和结束标记，再按 JSON 解析。不得直接加载不受信任的 pickle。

调用 `scripts.hard_judge.public_case(data, key)` 获取题面和公开样例。`grade(data, key, source)` 跑公开数据，`private=True` 时只跑隐藏数据。按空白分隔的输入 token 序列排除与公开样例一致的隐藏输入，清单中的 `excludedPrivateIndices` 从 1 开始。正式集公开 79 份，隐藏 1,011 份中排除 11 份。校准集公开 18 份，隐藏 171 份中排除 7 份。每题遇错停止，只有全过才记通过，隐藏失败不返回输入、期望值或程序输出。用例计数不等同于题数。

一般题目按输出 token 精确比对。正式集的两道多解题使用独立检查器。`arc185_c` 检查三个严格递增的合法下标和对应数值之和。`arc188_c` 检查二进制串，并沿证词图验证说谎者标记能否满足每条边的异或约束。声称无解时用参考答案核实。全部参考输出已通过检查，另测了合法替代解及非法解。

## 执行边界

每个输入使用单独的 macOS `sandbox-exec` 进程和隔离 Python，清空环境，不开放网络、宿主私有目录、文件写入或派生进程。允许读取 Python 运行时和系统库。计时从启动握手开始，每个输入 6 秒，标准输出上限 8 MiB，标准错误丢弃。宿主定期读取实际驻留内存，超过 1 GiB 终止。采样可能短暂超过阈值。程序启动异常、沙箱不可用、文件摘要不符或判题器异常标为 `infra_error`，应暂停或补验该次测量，不能算算法失败。缺少平台支持时不会改为裸跑。

用 `python -B -m pytest -q tests/test_hard_judge.py` 在 macOS 验证。另做真实计时回放，休眠 5.3 秒的合法程序通过，死循环在约 6 秒终止，随后的正常程序通过。这里的独立指判题器直接读取冻结测试并验证程序输出，不由作答模型自行判分。公开题目可能进入过模型训练集，去除公开样例重合不能排除训练污染。
