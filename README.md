# ai-ime

**让 Fcitx5 + Rime 根据前文调整拼音候选。** 保留原来的候选栏、数字键、空格和翻页。约 4.49 MB 的 4M 模型在 CPU 上运行，输入时可离线使用。

同样打 `dianji`，空格会选中哪个词？

| 光标前的文字 | 实际候选栏 | 按空格上屏 |
| --- | --- | --- |
| 我想换一台 | ![电机第一，点击第二](docs/assets/motor.png) | 电机 |
| 请用鼠标 | ![点击第一，电机第二](docs/assets/click.png) | 点击 |

截图来自隔离的 Mousepad 和 Fcitx5，使用公开版模型、全新 Rime 用户库，关闭个人学习。不同词库和使用习惯可能改变结果。

[桌面指南](docs/DESKTOP.md) · [版本发布](https://github.com/Qi-huanye/ai-ime/releases) · [运行原理](docs/MODEL_CARD.md) · [开发与微调](docs/DEVELOPMENT.md) · [参与贡献](CONTRIBUTING.md)

## 安装

目前验证过 Arch Linux、Fcitx5、fcitx5-rime 和雾凇拼音。需要 Linux、Python 3.11+、C++20、CMake、Make、pkg-config、Rust、Cargo、curl、busctl，以及 librime 1.18+、json-c 和 Fcitx5 5.1.22+ 的开发文件。请先在 Fcitx5 中配置 Rime 并完成雾凇拼音部署。

确认系统词表目录 `/usr/share/rime-data/cn_dicts/` 有 `8105.dict.yaml` 和 `base.dict.yaml`。将 `~/.local/bin` 加入 PATH。使用普通用户执行以下命令。

```sh
git clone https://github.com/Qi-huanye/ai-ime.git
cd ai-ime
make install
ai-ime status
```

首次构建会获取 Rust 依赖，从 Hugging Face 下载并校验固定版本的公开模型，在本机生成词典索引。升级会重启 Fcitx5。安装后插件随 Fcitx5 加载，无需单独启动。详见[依赖、离线构建与恢复](docs/DESKTOP.md#安装与恢复)。

## 试一试

| 场景 | 怎么输入 | 可以找的候选 |
| --- | --- | --- |
| 整句中打错两个字母的顺序 | `nizaixueixshenme` | 你在学习什么 |
| 结合前文打简拼 | 在“服务器提示”后打 `wlljcs` | 网络连接超时 |
| 从连续选词学习 | 分三段上屏“会议”“待办”“事项”，在同类场景重复两遍，再打 `hydbsx` | 会议待办事项 |

选错词可以退格重打。输入法会核对读音和光标位置，约一秒后再记录符合条件的纠正。用 `ai-ime stats hydbsx` 查看指定拼音的个人记录，用 `ai-ime rollback` 撤销最近一次学习。多个错拼、罕见词和长句分词仍可能需要手动改选。

## 隐私与开关

所有通过 Fcitx5 使用 Rime 的普通输入框默认启用排序、自动纠错和个人学习。插件使用光标附近的文字，不自动截屏，也不上传输入内容。个人词条与错拼配对保存在本机，数据库未加密。标记为密码或敏感的输入框会停用增强，部分应用可能不提供这些标记。处理机密内容前可用 `ai-ime off` 暂停。

| 命令 | 作用 |
| --- | --- |
| `ai-ime settings` | 打开图形设置，需要 GTK 3 和 PyGObject |
| `ai-ime off` / `ai-ime on` | 暂停或恢复全部增强 |
| `ai-ime learning off` | 停用个人偏好的读取和写入，保留旧记录 |
| `ai-ime correction off` | 关闭自动纠错 |
| `make rollback` | 在源码目录恢复上次安装的程序版本 |
| `make uninstall` | 卸载插件，保留个人词库和设置 |

### 句式偏好和空闲微调

个人学习会区分相同场景下不同前文的选词。用 `ai-ime status` 查看进度。可选的 [本机自动微调](docs/ADAPTIVE.md) 需要单独安装训练环境，接电且桌面空闲时才运行。通过个人验证和通用回归后才切换模型。

## 测试与贡献

在 320 条开发和回归输入中，原生首选正确 170 条，公开 4M 版正确 255 条。测试使用独立的 Fcitx5 和临时用户词库。样例参与过开发，不能推算日常准确率。详见[评测条件、长句失败样例和延迟](docs/DESKTOP.md#实测结果)。

- 无需安装输入法即可运行 `make test-portable`，只需 Python 3.11+、Make 和 C++17 编译器。
- 在部署了雾凇拼音的开发机上运行 `make check`。更多命令见[开发指南](docs/DEVELOPMENT.md)和[项目计划](PLAN.md)。
- 欢迎[提交能复现的问题](https://github.com/Qi-huanye/ai-ime/issues/new/choose)。请使用虚构例句，避免公开真实聊天记录、用户词库或截图。

原创代码采用 [MIT 许可](LICENSE)。[第三方模型、词典和依赖](THIRD_PARTY.md)各自适用上游条款，源码包不附带模型权重、用户数据或雾凇词库。
