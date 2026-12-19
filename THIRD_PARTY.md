# 第三方依赖与数据来源

[MIT 许可](LICENSE)适用于本项目的原创代码与文档。第三方组件适用各自的许可。以下列出使用入口，方便核查特定版本。

## 运行和构建

| 组件 | 用途 | 获取方式 |
| --- | --- | --- |
| [Fcitx5](https://github.com/fcitx/fcitx5) 和 [fcitx5-rime](https://github.com/fcitx/fcitx5-rime) | 输入上下文、候选栏和 Rime 接入 | 系统安装 |
| [librime](https://github.com/rime/librime) 和 [json-c](https://github.com/json-c/json-c) | 本机候选回放和评测 | 系统安装 |
| [雾凇拼音](https://github.com/iDvel/rime-ice) | 已部署的拼音方案和本机静态词典 | 用户自行安装，构建时读取本机词表 |
| [chinese-ime-lm](https://github.com/metasequoiaime/chinese-ime-lm)、[Serde](https://github.com/serde-rs/serde) 和 [serde_json](https://github.com/serde-rs/json) | CPU 推理和数据传递 | Cargo 按 [Cargo.lock](ranker/Cargo.lock) 解析 |
| [公开 4M 排序模型](https://huggingface.co/msime/pinyin-ime-reranker-4M/tree/9b1234ccf92e1033ce4b77af0b96e04cfbbd53e7) | 桌面候选打分 | 首次构建下载并[校验](eval/models.py)，详见[模型卡](docs/MODEL_CARD.md) |

可选的训练依赖见 [train/requirements.txt](train/requirements.txt)。桌面设置、测试和手动 OCR 工具的环境要求见[桌面指南](docs/DESKTOP.md#安装与恢复)。

## 发行内容

- 仓库提供本项目的源代码、配置、合成例句、最小测试词表、评测基线和说明。README 的两张候选栏图来自隔离环境，展示 Fcitx5 ClassicUI 使用 Rime 时的实际结果。
- 源码包不附带第三方运行库、雾凇词库、派生索引、预训练或微调权重、原始训练语料和个人输入记录。
- 如果要另行分发二进制包、模型、索引或词表，请先核对实际包含的上游版本、许可、署名和再分发条件。
