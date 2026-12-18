# Nbot（喵喵）

基于 [NcatBot](https://github.com/ncatbot/NcatBot) 的 QQ 群聊多模态 AI 机器人与 RVC 翻唱插件集合。

> 本仓库正在从个人工作目录重构为可复现、可测试的独立工程；接口和文档会随重构持续更新。

## 包含的内容

| 目录 | 说明 |
| --- | --- |
| `plugins/darling_chat/` | 核心插件：多模型聊天、看图/识图/图生图、表情包、提醒、链接阅读等 |
| `plugins/rvc_cover/` | RVC AI 翻唱：多平台找歌、换源、人声分离、副歌截取与发送 |
| `plugins/meme_maker/` | 头像/引用图合成表情包 |
| `bridge/` | 运行在 NcatBot 主体上的少量桥接模块（发送消息登记、延迟/重连补丁） |
| `tests/` | pytest 测试；`tests/_legacy/` 为重构前的历史脚本，待逐个迁移 |
| `docs/` | 架构、测试、评测与运维文档 |

## 快速开始

1. 安装 NcatBot（版本以调试时的 5.5.7 为准）并准备 OneBot v11 协议端。
2. `pip install -e ".[dev]"`
3. 复制配置模板并填写 API key、bot QQ 等（模板在后续重构中提供）。
4. 运行测试：`pytest`
5. 代码检查：`ruff check .`

## 文档

- 架构说明：`docs/ARCHITECTURE.md`（待补充）
- 评测说明：`docs/EVAL.md`（待补充）

## License

MIT
