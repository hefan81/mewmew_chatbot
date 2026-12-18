# 架构说明

本仓库是 NcatBot 5.x 上的插件集合，核心是 `plugins/darling_chat`。重构后的原则是：

- 插件入口只负责配置默认值、初始化运行状态和组合混入类。
- 业务方法按职责拆成 `Mixin`，共享同一个插件实例上的 `self.data`、`self.config`、`self.api` 等属性。
- 纯函数和独立管理器放到普通模块，方便单测，不依赖插件生命周期。
- 身份、API Key 和本机路径统一由 `nbot.config` 管理，插件只声明业务默认值；首次启动由根目录 `main.py` 引导。
- AI 调用统一经 `ai_client` 的客户端包装器写入本地用量日志，统计工具只读汇总；日志只含调用元数据。
- 对插件外部保持 `plugins.darling_chat.main` 的旧导入路径，兼容 `__all__` 重新导出。
- 启动入口唯一：只支持在仓库根目录执行 `python main.py`；该入口负责统一配置、旧配置迁移和 `bridge/` 导入路径，直接让 NcatBot 加载本仓库插件不在支持范围内。

## 目录结构

```text
main.py                 仓库根启动器：配置向导、迁移、启动 NcatBot
nbot/
  config.py             统一配置读写、路径解析、插件配置注入
  stats.py              每日活跃用户与消息量统计（只读 SnowLuma 数据库）
  usage.py              AI 用量记录、缓存/搜索计数与 OpenAI 客户端包装器
plugins/
  darling_chat/          核心聊天插件
    main.py              入口：默认配置、on_load、DarlingChatPlugin 组合
    common.py            公共常量与小工具
    text_utils.py        文本纯函数
    reminders.py         ReminderManager（提醒持久化与调度）
    ai_client.py         大模型/视觉模型客户端与调用
    code_runner.py       代码运行器
    state.py             StateMixin：历史、引用、群成员等状态
    messaging.py         MessagingMixin：发送文本/图片/语音、读消息
    meme.py              MemeMixin：表情包选择与发送
    buffering.py         BufferingMixin：活跃期消息防抖合并
    unlimited.py         UnlimitedMixin：解除限制模式与控制文件
    speech.py            SpeechMixin：发言频率预算与在途会话
    context.py           ContextMixin：回复前上下文拼装
    handlers.py          HandlersMixin：群聊/私聊/戳一戳事件入口
  rvc_cover/             RVC 翻唱插件
  meme_maker/            表情包合成插件
bridge/
  msg_registry.py        出站消息登记（引用机器人自己消息时使用）
  humanize_delay.py      出站消息随机延迟补丁
  infinite_reconnect.py  WebSocket 重连次数补丁
tests/
  conftest.py            测试导入路径
  test_*.py              当前 pytest 基线
  test_config.py        统一配置、向导、迁移、注入测试
  test_stats.py         每日统计聚合与命令行测试
  test_usage.py         AI 用量记录、聚合与客户端包装器测试
eval/
  dataset.jsonl          确定性决策层评测集
  adapters.py            任务 → 生产纯函数映射
  metrics.py             指标计算
  runner.py              运行器与 JSON/Markdown 报告
  reports/               最近一次评测报告
docs/
  ARCHITECTURE.md        本文档
  CONFIG.md              统一配置与首次启动说明
  EVAL.md                评测范围、指标、基线与局限
config.example.yaml      配置模板（不含真实密钥）
```

## darling_chat 的组合方式

```python
class DarlingChatPlugin(
    StateMixin,
    MessagingMixin,
    MemeMixin,
    BufferingMixin,
    UnlimitedMixin,
    SpeechMixin,
    ContextMixin,
    HandlersMixin,
    NcatBotPlugin,
):
    ...
```

所有 Mixin 都假定自己是插件类的一部分，方法内部直接使用 `self`。它们之间不存在互相持有实例的关系。
`tests/test_plugin_structure.py` 会检查：

- 8 个 Mixin 都在 `DarlingChatPlugin` 的 MRO 中；
- 三个事件监听都经过 registrar 注册；
- Mixin 之间没有同名方法互相覆盖；
- `main.__all__` 的旧导出仍然存在；
- `manifest.toml` 的 `name` / `version` 与类属性一致。

### 各 Mixin 的主要职责

| Mixin | 方法数 | 主要内容 |
| --- | ---: | --- |
| `StateMixin` | 22 | 聊天历史读写/裁剪、消息字段解析、引用消息查询、群成员与群名缓存、离线消息补录 |
| `MessagingMixin` | 13 | 文本分段发送、图片/生成图/语音发送、引用消息转文本、转发内容解析、代码运行触发 |
| `MemeMixin` | 11 | 表情包目录索引、名字匹配、频控、表情包发送、问句兜底回答 |
| `BufferingMixin` | 4 | 活跃期同用户连续消息的防抖合并与延迟刷新 |
| `UnlimitedMixin` | 19 | 解除限制模式开关、`unlimited_control.yaml` 读写、群级状态持久化 |
| `SpeechMixin` | 15 | 发言预算、硬上限、会话在途状态、困难任务进度提示、发言名额预占 |
| `ContextMixin` | 24 | 回复前上下文拼装：历史、链接正文、黑话、图片暂存/描述、复读 |
| `HandlersMixin` | 5 | 群聊/私聊/戳一戳入口和戳一戳应答 |

## 一次群聊回复的大致链路

1. `HandlersMixin.on_group_message` 收到 `GroupMessageEvent`。
2. 入口做过滤、触发条件判断，并交给 `ContextMixin._prepare_reply` 准备上下文。
3. `StateMixin` 负责记录历史、解析引用消息、读取群成员和群名缓存。
4. `ContextMixin` 补充链接正文、黑话、用户近期上下文、暂存图片等动态内容。
5. `ai_client` 发起模型调用；客户端包装器记录 token、缓存和搜索计数；需要工具调用时走 `chat_with_tools` 等接口。
6. 结果经过 `SpeechMixin` 的发言预算、`UnlimitedMixin` 的群模式判断，再由 `MessagingMixin` 分段发送。
7. `MemeMixin` 可能在回复中插入表情包；`BufferingMixin` 负责活跃期消息合并。

## 模块依赖与导入约束

- 本仓库是 NcatBot 的第三方插件集合，不是 NcatBot 的 fork，也不包含或重新分发 NcatBot 源码；NcatBot 通过 `ncatbot5` 依赖安装。
- 本仓库依赖 **NcatBot 5.5.7**（PyPI 包名 `ncatbot5`）。旧包 `ncatbot`（4.x）与 5.x 共用 `ncatbot` 顶级包，不能同时安装。
- `bridge/` 以 monkeypatch 方式依赖 NcatBot 内部实现（`OB11Protocol.call`、`_MAX_RECONNECT_ATTEMPTS` 等），不修改 site-packages；升级 NcatBot 后需要回归验证。
- 许可证：本仓库自身代码为 MIT；NcatBot 上游 `LICENSE` 为非商业许可证（与上游 `pyproject.toml` 的 MIT 字段不一致），使用 NcatBot 时须遵守其 `LICENSE`。
- NcatBot 5.5.7 的 `ncatbot.core` 与 `ncatbot.plugin` 存在循环导入。`main.py` 在导入 `NcatBotPlugin` 之前先执行 `import ncatbot.core`；测试里如果直接写 `from ncatbot.plugin import ...`，可能在没有先导入插件入口时触发循环导入。
- `plugins/darling_chat/state.py`、`humanize_delay.py` 等会 `import msg_registry`。运行和测试时需要让 `bridge/` 位于 `sys.path`；测试由 `tests/conftest.py` 自动处理。
- 运行插件统一走根目录 `main.py`：它会固定工作目录、设置 `NCATBOT_CONFIG_PATH`、把 `bridge/` 加入导入路径，并用 `BotClient(plugins_dir=仓库/plugins)` 加载本仓库插件，不再依赖 NcatBot 目录下的插件副本。
- 插件配置分两层：插件 `on_load` 里的 `init_defaults()` 只提供默认值；中央配置通过 `apply_plugin_config(self)` 注入身份、密钥、地址和路径，只覆盖这些共享项，保留插件自己的调参项。凭据和绝对路径不进入源码或版本库：`config.yaml`、`.env*`、`**/data/` 都在 `.gitignore` 中。
- AI 用量日志位于 `<data_dir>/metrics/usage.jsonl`，只记录时间、API 类型、模型、耗时、token/缓存/搜索计数和成功/失败，不记录 prompt、回复正文、用户标识或密钥；目录被 `.gitignore` 排除。

## 测试与质量命令

```bash
python -m pytest
python -m ruff check .
python -m ruff check . --select I
python -m eval
```

当前基线：

- `pytest`：131 项通过；
- `ruff check .`：通过；
- `python -m eval`：285 / 289 通过（98.62%），详见 `docs/EVAL.md`；

## 发布前检查

- `python -m pytest`、`python -m ruff check .`、`python -m eval --fail-under 0.95` 全部通过；
- 确认 `config.yaml`、`.env*`、数据、日志和模型文件没有进入版本库；
- 确认 README 与 docs 中的项目名、启动方式、依赖和 NcatBot 许可证说明保持同步。
