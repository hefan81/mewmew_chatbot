# mewmew_chatbot（喵喵）

mewmew_chatbot 是运行在 [NcatBot](https://github.com/ncatbot/NcatBot) 之上的第三方 QQ 群聊多模态 AI 机器人与 RVC 翻唱插件集合。它不是 NcatBot 的 fork，也不包含或重新分发 NcatBot 的源码。

> 发行名与展示名为 `mewmew_chatbot`；Python 包、配置段 `nbot` 与环境变量 `NBOT_*` 保留为内部兼容标识。

## 与 NcatBot 的关系

- **上游项目**：NcatBot（<https://github.com/ncatbot/NcatBot>，PyPI：`ncatbot5`）由 NcatBot 开发项目组维护，负责 OneBot v11 接入、事件分发和插件加载。本项目与 NcatBot 开发项目组没有官方隶属关系。
- **本项目负责**：`plugins/` 下的插件、`nbot/config.py` 的统一配置与首次启动向导、根目录启动器、`bridge/` 运行时补丁，以及 `eval/` 评测。
- **插件来源**：`plugins/` 下的三个插件均由 `hefan81` 独立编写；实现中参考了其他开源项目的接口和设计。
- **依赖方式**：通过 `pyproject.toml` 依赖 `ncatbot5>=5.5.7`，不从本仓库复制 NcatBot 源码。`bridge/` 通过 monkeypatch 修改 NcatBot 的进程内行为（如出站消息延迟、WebSocket 重连次数），不修改 site-packages；这些钩子依赖 NcatBot 内部实现，升级 NcatBot 后可能需要回归验证。
- **上游许可证**：NcatBot 仓库的 [`LICENSE`](https://github.com/ncatbot/NcatBot/blob/main/LICENSE) 是 **NcatBot Non-Commercial License（非商业许可证）**，限制商业用途；其 `pyproject.toml` 中的 `MIT` 字段与 `LICENSE` 不一致。使用、修改或分发 NcatBot 时请以 NcatBot 上游的实际许可证为准，公开或商用前请核对。本仓库自身的 MIT 许可证不会替代或放宽 NcatBot 的许可证。

## 包含的内容

| 目录 | 说明 |
| --- | --- |
| `plugins/darling_chat/` | 核心插件：多模型聊天、看图/识图/图生图、表情包、提醒、链接阅读等；入口为 `main.py`，按职责拆分为多个模块与 Mixin |
| `plugins/rvc_cover/` | RVC AI 翻唱：多平台找歌、换源、人声分离、副歌截取与发送 |
| `plugins/meme_maker/` | 头像/引用图合成表情包 |
| `bridge/` | 运行在 NcatBot 主体上的少量桥接模块（发送消息登记、延迟/重连补丁） |
| `nbot/config.py` | 统一配置读取、首次启动向导、旧配置迁移与插件配置注入 |
| `nbot/stats.py` | 每日活跃用户、消息量与 AI 用量统计（只读 SnowLuma 消息数据库和本地用量日志） |
| `nbot/usage.py` | AI 调用的本地用量记录、缓存/搜索计数和 OpenAI 客户端包装器 |
| `main.py` | 仓库根启动入口：先确认配置，再启动 NcatBot |
| `tests/` | pytest 测试 |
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
python main.py
```

## 启动方式

只支持在仓库根目录执行：

```bash
python main.py
```

Windows 下可以直接双击仓库根目录的 `start.bat`，它会在仓库根目录执行 `python main.py`，并把参数原样传给 `main.py`（例如 `start.bat --init-config`）。

启动器负责读取或生成 `config.yaml`、注入 `bridge/` 导入路径并启动 NcatBot。不要直接用 NcatBot 自身的入口加载本仓库的 `plugins/`，也不要把插件目录复制到其他 NcatBot 目录运行；这些方式不在支持范围内。

本地开发时如果使用自己的 NcatBot 源码，可设置 `NBOT_NCATBOT_PATH` 指向 NcatBot 仓库根目录；启动器默认优先使用同级 `NcatBot` 目录，找不到时使用已安装的 `ncatbot`。

## 首次启动与统一配置

第一次在一台新设备上运行 `python main.py` 时，启动器会依次询问：机器人 QQ、开发者 QQ、开发者昵称、协议端地址与 Token、DeepSeek/火山方舟/JKAPI 的 API Key，以及数据目录、FFmpeg、RVC 后端、QQ 本地文件、表情包、slang 表和 SnowLuma 消息数据库等路径。填完后写入仓库根目录的 `config.yaml`（已在 `.gitignore` 中忽略，不会提交）。

```bash
python main.py                 # 首次运行自动进入向导；已配置则直接启动
python main.py --init-config   # 主动重新填写/修改配置
python main.py --check-config  # 只检查配置，不启动机器人
python main.py --config D:/path/to/config.yaml
```

配置文件顶层保留 NcatBot 的 `bot_uin`、`root`、`adapters` 等字段，mewmew_chatbot 自己的配置集中在 `nbot` 段：开发者身份、LLM 地址、API Key 与可调路径。所有插件通过 `nbot.config` 读取，不再各自保存 QQ 号、密钥或本机绝对路径。详细字段见 [配置说明](docs/CONFIG.md)，模板见 `config.example.yaml`。

敏感信息也可以不写进文件，改用环境变量 `NBOT_DEEPSEEK_API_KEY`、`NBOT_ARK_API_KEY`、`NBOT_JKAPI_API_KEY` 提供，环境变量优先。旧机器如果同级存在 `NcatBot/config.yaml`，第一次启动会自动迁移其中的身份、密钥和路径，同时保留插件自己的调参项。

配置与密钥不进入仓库：`config.yaml`、`.env*`、`**/data/`、日志和模型文件都已加入 `.gitignore`。

## 每日统计

仓库自带一个只读统计工具，用于查看每天有多少活跃用户、发送了多少消息，以及 AI 调用的 token 消耗、缓存命中率和联网搜索次数。消息数据直接读取 SnowLuma 的 `messages.db`，AI 用量读取本地日志；工具不修改这些数据源，也不输出消息内容、QQ 号或密钥。

先在 `config.yaml` 的 `nbot.paths.snowluma_db` 填写数据库路径（通常是 SnowLuma 的 `data/<机器人QQ>/messages.db`），再运行：

```bash
python -m nbot.stats              # 全部有记录的日期
python -m nbot.stats --days 7     # 最近 7 天，没有数据的日期显示 0
python -m nbot.stats --json       # 输出 JSON，便于脚本处理
python -m nbot.stats --database D:/SnowLuma/data/10001/messages.db
python -m nbot.stats --metrics D:/path/to/usage.jsonl
```

AI 用量日志默认写入 `<data_dir>/metrics/usage.jsonl`，由 `plugins/darling_chat/ai_client.py` 的客户端包装器自动记录，不需要新增配置项；`--metrics` 可以临时指定另一个日志文件。该目录被 `.gitignore` 排除，记录从接入包装器后开始，Bot 重启后才会生效，历史调用无法补录。

统计口径：

- `活跃用户` 是当天发过消息的非机器人 QQ 去重数；`用户消息` 是非机器人发送的消息数；机器人自己发出的消息单列为 `Bot消息`；日期按运行机器的本地时区划分。
- `API调用` 是成功调用数，失败调用单列；`输入Token`、`输出Token`、`总Token` 汇总 API 返回的 usage；`缓存命中率` 是缓存输入 token / 全部输入 token（不是缓存输出，也不按模型分开）；`联网搜索`、`图片搜索` 是实际搜索工具调用次数（Chat Completions 会自动传 `include_tool_usage` 以取得计数）；`平均耗时` 包含成功和失败调用。
- `python -m nbot.stats --days N` 会同时筛选消息和 AI 用量，并为缺失日期补 0；不带 `--days` 时只显示各自有记录的日期。JSON 输出包含 `rows`、`totals`、`usage_rows`、`usage_totals`。

该工具目前只支持 SnowLuma 的 `messages.db` 结构；AI 用量只覆盖经过 `ai_client` 包装器的调用。

## 文档

- [架构说明](docs/ARCHITECTURE.md)
- [评测说明](docs/EVAL.md)
- [配置说明](docs/CONFIG.md)

## 当前重构状态

`plugins/darling_chat` 已完成模块化拆分：`main.py` 从约 5180 行降到约 530 行，业务逻辑按职责拆分到 `state.py`、`messaging.py`、`context.py`、`handlers.py` 等模块，并对原有的 114 个方法做了结构对齐校验，pytest 与 ruff 均通过。
统一配置与首次启动向导、每日统计工具已接入，pytest 当前 131 项通过。

已建立离线评测基线：289 条确定性决策用例，当前通过 285 条（98.62%），详见 [评测说明](docs/EVAL.md)。评测只覆盖规则/纯函数层，不包含模型回复质量和真实 QQ 链路。

部署时请注意：NcatBot 目录下的插件副本与本仓库不会自动联动，运行前需要确认实际加载的是本仓库版本。

## 许可证与第三方

本仓库自身代码采用 MIT 许可证，见 [LICENSE](LICENSE)。

`plugins/` 下的 `darling_chat`、`rvc_cover`、`meme_maker` 均由 `hefan81` 独立编写。

NcatBot 是其版权持有人独立发布的第三方项目，使用它时需要遵守 NcatBot 的许可证（见上文“与 NcatBot 的关系”）；本仓库不包含 NcatBot 源码。上游 `LICENSE` 当前为非商业许可证，若需商业使用请先向 NcatBot 项目组确认授权。
