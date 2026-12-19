# 开发、回放与微调

以下命令都在仓库根目录执行。这里保留分阶段的研究方法，桌面插件当前行为见[桌面指南](DESKTOP.md)。

运行 `make desktop-eval` 对照原生与增强后的 Fcitx5 菜单。`make desktop-sentences` 对照同音词、整句、全拼和简拼的首选及首页命中，并列出误改。`make desktop-sequences` 对照整句错拼、正确拼写和新简拼，`make desktop-stress` 扩大到长句对照。`make desktop-compat` 验证实际应用与选词操作。`make desktop-typos` 单独比较自动纠错开关。下面的离线实验保留各阶段历史方法，日用逻辑见[当前模型与排序](MODEL_CARD.md)。

## 离线回放

使用 Linux、C++17、CMake ≥ 3.16、Make、pkg-config、librime ≥ 1.18、json-c、Python ≥ 3.11、GNU cp 和已部署的雾凇拼音。Python 只用标准库。评测直接调用 librime，无需启动桌面或联网。

```sh
make test     # 编译并运行单元和集成测试
make eval     # 编译并生成完整评测报告
make check    # 同时跑测试和第一阶段评测，检查历史结果
make phase2   # 测试、造句数对照、分段、纠错、学习及置顶回归
```

程序优先使用 Fcitx5 数据目录下的 rime/build，其次使用 /usr/share/rime-data/build。可在编译后指定路径或快速试跑。

```sh
python3 -m eval.run --runs 1 --rounds 1
python3 -m eval.run --build-dir /usr/share/rime-data/build --no-practice
python3 -m eval.run --max-sentences 5
```

仅复制编译好的方案和静态词典到临时目录。各组独立使用临时 HOME、XDG 目录及用户词库，结束后自动清理。不会向桌面发送按键，不读取日用动态词库，不下载模型。配置覆盖只作用于本次副本。

推荐安装 Bubblewrap。检测到 bwrap 时，回放进程会额外隔离网络和文件系统，日用家目录不可见。若系统禁止创建沙箱会停止运行。未安装 bwrap 时仅使用临时目录隔离，请使用可信的配置及插件。

## 试用第二阶段

在项目根目录运行以下命令。只打印新增候选、排名和来源，不保存查询报告。可以替换成自己的小写拼音。

```sh
make build
python3 -m eval.phase2 --query djzsbyz feikongrizhi dianjizhuasu djzhuansubyz
```

- `core/search.cpp` 从 Rime 预览获取候选实际覆盖的输入区间，缓存后缀路径并合并。保留原首选、置顶保护区和原始提交索引。无元音的简拼保留原首页，新增候选从第 8 项开始。
- 纠错只尝试一次补字母、删字母、邻键替换或相邻换位。用本机雾凇 cn_dicts 下的 8105、base、ext、tencent 四份 .dict.yaml 文件建立内存索引。词频、拼写代价和词组首尾的常见组合用于剪枝，不读取评分答案。
- 仅增强 4～32 个小写拼音字母。核心对已确认前缀、非拼音字符和超长输入保留原列表。新增分段限两个及以上基本汉字组成的词组，支持自定义术语表和桌面提交仍待后续开发。
- `make phase2` 的结果保存在 reports/phase2-时间戳/。results.json 中的 raw.expand 记录原始索引、分段、纠错类型和成本。各段区间按对应 spelling 从 0 起算，含起点、不含终点。新增项 index 为空。若三个必测目标未进前 32，或已有首选、前 7、前 32 命中丢失，命令返回失败。
- 这些回归题参与了规则调试，不能用来估算真实用户准确率。零修改的组合和纠错建议都可能不合语境。

## 第三阶段的本地排序

前两阶段无需模型。第三阶段另需 Rust/Cargo 和 curl。首次构建使用锁定的依赖版本，首次取权重从 Hugging Face 下载并校验 4.49 MB 的 INT8 文件。已有依赖和模型时可离线运行。权重和编译目录已加入忽略列表。

```sh
make phase3
python3 -m eval.phase3 --query '刚试飞完，我想看看这架飞机上的' feikong
python3 -m eval.phase3 --query '调用函数之前，这个指针必须' feikong
```

- `make ranker model` 可单独编译排序程序并取得 4M 权重。`python3 -m eval.phase3 --rounds 8` 可复跑最终评测。仅在指定 `--compare-25m` 时临时下载约 25.48 MB 的大模型对照，结束后清理。
- `eval/pool.py` 固定第二阶段候选，用关闭预测补全的隔离回放和公开静态词典作对照。生成证据并读取词典是离线准备工作，查询命令总耗时高于显示的单次评分耗时。未读取桌面环境。保护置顶和部分输入，超时、崩溃、缺少模型或校验失败时查询使用原首选。完整评测要求模型可用，否则报错。
- `eval/rank.py` 管理独立 CPU 工作进程、选择评分项并返回首选索引。模型接收已输入的前缀和完整候选。默认限长策略最多比较 4 项，候选共 12 字，前缀与候选合计最多 18 字。最后决策保留 5 ms 预算。模型评分超时会丢弃迟到的结果。
- `reports/phase3-*/results.json` 保留模型和样例校验值、冻结的候选、每组策略输出与延迟。额外核验浮点参数需要 NumPy，执行 `python3 -m eval.verify_4m`。
- 阶段一到三均在终端离线回放。桌面安装由单独的 make install 执行。

## 试用专项微调版

默认仍用原版。以下命令用本机单独登记的实验权重，模型损坏或未注册时回退到原始候选。

```sh
python3 -m eval.phase3 --tuned --query '请把这份文件放进' wenjianjia
python3 -m eval.phase3 --damped --query '我在地面站里查看' dianjizhuasu
```

完整复现需要 uv、Python 3.12 和本机雾凇词典。执行 `make train-compare` 将准备 CPU 训练环境、回放真实候选、训练三轮、按验证集选轮、导出并替换本地实验版，再独立对照测试。原版权重保留。只想重跑对照时，已有 build/finetune 训练产物可直接执行 `.venv/bin/python -m train.compare`。如需从两份浮点参数生成缩小更新版，再执行 `.venv/bin/python -m train.conservative` 和 `.venv/bin/python -m train.compare --damped`。也可以用 `make train-damped` 一次性从数据生成跑到两组评测。本地实验权重和词典派生数据暂不打包发布。

## 对话与环境消歧

[第二轮实测](DIALOGUE.md) · [合成场景](../train/dialogue/scenes.txt) · [追加自然回复](../train/dialogue/chat_check.txt)

用 --dialogue 启用本地对话实验权重。--previous 和 --topic 二选一，均为手动输入的合成文本。只运行查询不会读取桌面或修改词库。

    python3 -m eval.phase3 --dialogue --previous '现在电流超标了，串多少欧合适？' --query '先算一下' dianzu
    python3 -m eval.phase3 --dialogue --previous '盘下这个门面，一个月得交多少钱？' --query '先算一下' dianzu
    python3 -m eval.phase3 --dialogue --topic '展馆日历' --query '说的是' kaiguan

make dialogue-compare 可重新生成样本、训练并评测。只对照现有权重可运行 python3 -m train.dialogue.compare。

## 第四阶段环境感知

[接口验证、隐私边界和评测结果](PHASE4.md)。日用输入法没有安装观察模块。以下两项可分别运行。

    make phase4          # 离线比较有无环境信息
    make context-probe   # 在 Hyprland 打开临时 GTK 测试窗口，需短暂保留焦点

桌面探针使用隔离的 Fcitx5 和无障碍总线，仅验证合成消息、输入框和密码回退。无自动截图、无按键注入、无真实上屏。源文件位于 context/，不要把测试模块复制到日用插件目录。

## 看结果

每次运行在 reports/ 下新建时间戳目录。summary.md 给出分组命中率、首选变化、练习路径、逐题结果与耗时。results.json 另存原始候选、逐键微秒数、每次性能测试、警告和文件校验值。报告可能包含自定义样例，默认忽略提交。

- 空库只输入拼音，重启同一组做未练习复测。另一组从空库按 protocol.json 中指定的文字分段选词并检查上屏，再重启测量。找不到指定选项会中止，可用 --no-practice 单独评估空库。
- 评分按整条候选与目标完全相等计算。排名从 1 开始，空值表示前 32 项未出现。不同语境共用同一份拼音候选，基础回放不进行上下文排序。
- 未练习复测出现候选变化时返回失败。--check-reference 还会对照 reference.json 的历史首选、目标排名和分段路径。词典版本不同可能造成差异，请先看逐题结果。
- 在 eval/data/ 对应题组的 JSONL 文件中追加样例，一行一题。id 全局唯一，task 描述类型，pinyin 为 1～128 个小写字母，target 为目标全文。prefix 和场景信息仅用于描述题意。请用合成或可公开的文本，不要填入真实私人对话。不要用回归题训练模型。
