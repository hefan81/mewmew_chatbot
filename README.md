# Nbot（喵喵）

基于 [NcatBot](https://github.com/ncatbot/NcatBot) 的 QQ 群聊多模态 AI 机器人与 RVC 翻唱插件集合。

## 包含的内容

| 目录 | 说明 |
| --- | --- |
| `plugins/darling_chat/` | 核心插件：多模型聊天、看图/识图/图生图、表情包、提醒、链接阅读等；入口为 `main.py`，按职责拆分为多个模块与 Mixin |
| `plugins/rvc_cover/` | RVC AI 翻唱：多平台找歌、换源、人声分离、副歌截取与发送 |
| `plugins/meme_maker/` | 头像/引用图合成表情包 |
| `bridge/` | 运行在 NcatBot 主体上的少量桥接模块（发送消息登记、延迟/重连补丁） |
| `tests/` | pytest 测试；`tests/_legacy/` 为重构前的历史脚本，待逐个迁移 |
| `docs/` | 架构、测试、评测与运维文档 |

## 环境要求

- Python 3.12+
- NcatBot 5.5.7（PyPI 包名 `ncatbot5`）
- 一个可用的 OneBot v11 协议端（如 NapCat / SnowLuma / OpenQQ）

> 注意：旧版 `ncatbot` 4.x 与 5.x 共用 `ncatbot` 顶级包，不能同时安装。如果环境里已有旧包，请先卸载后再安装 5.x。

## 快速开始

```bash
pip install -e ".[dev]"
pytest
ruff check .
python -m eval
```

本地开发时如果使用自己的 NcatBot 源码，可设置 `NBOT_NCATBOT_PATH` 指向 NcatBot 仓库根目录；默认优先使用已安装的 `ncatbot`。

配置与密钥不进入仓库：`config.yaml`、`.env*`、`**/data/`、日志和模型文件都已加入 `.gitignore`。运行前需要按自己的环境准备 API key、bot QQ 等配置，并把 `bridge/` 放到可导入路径中。

## 文档

- [架构说明](docs/ARCHITECTURE.md)
- [评测说明](docs/EVAL.md)

## 当前重构状态

`plugins/darling_chat` 已完成模块化拆分：`main.py` 从约 5180 行降到约 420 行，业务逻辑按职责拆分到 `state.py`、`messaging.py`、`context.py`、`handlers.py` 等模块，并对原有的 114 个方法做了结构对齐校验，pytest 与 ruff 均通过。

已建立离线评测基线：289 条确定性决策用例，当前通过 285 条（98.62%），详见 [评测说明](docs/EVAL.md)。评测只覆盖规则/纯函数层，不包含模型回复质量和真实 QQ 链路。

部署时请注意：NcatBot 目录下的插件副本与本仓库不会自动联动，运行前需要确认实际加载的是本仓库版本。

## License

MIT
