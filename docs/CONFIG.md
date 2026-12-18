# 配置与首次启动

mewmew_chatbot 的配置只有一个入口：仓库根目录的 `config.yaml`。它沿用 NcatBot 的顶层格式（`bot_uin`、`root`、`adapters` 等），mewmew_chatbot 自己的共享配置放在 `nbot` 段。所有插件都通过 `nbot.config` 读取身份、API Key 和路径，不再各自保存 QQ 号、密钥或本机绝对路径。

`config.yaml` 已在 `.gitignore` 中忽略，不能提交；模板见仓库根目录的 [`config.example.yaml`](../config.example.yaml)。

## 第一次启动

在新设备上先安装依赖，然后直接启动：

```bash
pip install -e ".[dev]"
python main.py
```

启动器会先检查配置：

1. 如果 `config.yaml` 已有真实的机器人 QQ 和开发者 QQ，直接启动；
2. 如果同一层父目录下存在旧的 `NcatBot/config.yaml`（或设置了 `NBOT_LEGACY_CONFIG`），先自动迁移；
3. 否则进入交互式向导，依次询问：
   - 机器人 QQ（`bot_uin`）和开发者 QQ（`root`，同时作为所有者 QQ）；
   - 开发者昵称；
   - 协议端 WebSocket 地址和 Token；
   - DeepSeek/OpenAI 兼容 API 基础地址和 Key；
   - 火山方舟 API 基础地址和 Key；
   - JKAPI Key（RVC 插件用）；
   - 共享数据目录、FFmpeg 路径及搜索目录、RVC 后端搜索目录；
   - QQ 本地文件根目录、自定义表情包目录、自定义 slang 回复表路径、SnowLuma 消息数据库路径（仅每日统计使用，可留空）。
4. 填写完成后写回 `config.yaml`，密钥字段在终端使用 `getpass` 隐藏输入。非交互环境（例如 CI）不会等待输入，而是提示先运行 `python main.py --init-config`。

向导只在终端交互时运行；填错或需要修改时可随时重跑：

```bash
python main.py --init-config    # 重新填写（已有值作为默认值）
python main.py --check-config   # 只检查配置，不启动机器人，也不打印密钥
python main.py --config D:/path/to/config.yaml
```

`--config` 会把该路径同时用于 NcatBot 和 mewmew_chatbot；没有指定时使用仓库根目录的 `config.yaml`。本仓库只支持通过 `python main.py` 启动；直接用 NcatBot 入口加载 `plugins/` 不在支持范围内。

## 配置结构

完整字段如下，示例中的 QQ、地址和 Key 都是占位值：

```yaml
bot_uin: "10001"
root: "10002"
adapters:
  - type: "snowluma"
    platform: "qq"
    enabled: true
    config:
      ws_uri: "ws://127.0.0.1:3001"
      ws_token: ""
      skip_setup: true
nbot:
  developer:
    name: "开发者"
    qq: "10002"
  llm:
    deepseek_base_url: "https://your-openai-compatible-endpoint/v1"
    ark_base_url: "https://ark.cn-beijing.volces.com/api/v3"
  api_keys:
    deepseek: ""
    ark: ""
    jkapi: ""
  paths:
    data_dir: "data"
    ffmpeg: ""
    ffmpeg_search_dirs: []
    rvc_backend_dirs: []
    qq_files_dir: ""
    meme_dir: ""
    slang_reply_table: ""
    snowluma_db: ""
plugin:
  plugin_configs:
    darling_chat:
      history_limit: 30
      deep_thinking: true
    rvc_cover:
      rvc_base_url: "http://127.0.0.1:7860"
      rvc_model: "your-model.pth"
      timeout: 600
```

### 身份

| 字段 | 含义 |
| --- | --- |
| `bot_uin` | 机器人自己的 QQ 号，NcatBot 使用 |
| `root` | 开发者/所有者 QQ 号；NcatBot 的 root 字段 |
| `nbot.developer.qq` | 显式开发者 QQ；未填时回退到 `root`。向导只写 `root`，不再生成重复项 |
| `nbot.developer.name` | 开发者昵称，用于提示词和身份展示 |

`123456` 和空字符串是 NcatBot 模板里的占位值，不算完成身份配置。`python main.py` 发现这些占位值时会重新进入向导。

### LLM 与 API Key

`nbot.llm.deepseek_base_url` 和 `nbot.llm.ark_base_url` 分别由 `darling_chat` 的聊天/视觉模型使用。`nbot.api_keys` 中的三个 Key 由插件通过 `nbot.config.get_api_key("deepseek" | "ark" | "jkapi")` 读取。

Key 也可以只放在环境变量中，环境变量优先于 YAML：

| 环境变量 | 对应字段 |
| --- | --- |
| `NBOT_DEEPSEEK_API_KEY` | `nbot.api_keys.deepseek` |
| `NBOT_ARK_API_KEY` | `nbot.api_keys.ark` |
| `NBOT_JKAPI_API_KEY` | `nbot.api_keys.jkapi` |

### 路径

相对路径都以 `config.yaml` 所在目录为基准，`~` 和环境变量会展开。

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `nbot.paths.data_dir` | `data` | 插件运行数据根目录；每个插件使用 `<data_dir>/<plugin_name>/`，AI 用量日志使用 `<data_dir>/metrics/usage.jsonl` |
| `nbot.paths.ffmpeg` | 空 | FFmpeg 可执行文件；为空时在 `PATH`、插件自带 `bin/` 和 `ffmpeg_search_dirs` 中查找 |
| `nbot.paths.ffmpeg_search_dirs` | `[]` | 额外 FFmpeg/ffprobe 搜索目录，多个用分号分隔时也支持 |
| `nbot.paths.rvc_backend_dirs` | `[]` | RVC 后端根目录列表；插件只会在这些目录下最多 4 层寻找 `ffmpeg`/`ffprobe`，不再扫描固定盘符 |
| `nbot.paths.qq_files_dir` | 空 | QQ 本地文件根目录；为空时用 `~/Documents/Tencent Files` |
| `nbot.paths.meme_dir` | 空 | 自定义表情包目录；为空时使用 `data/meme_maker`（插件自带表情包作为兜底） |
| `nbot.paths.slang_reply_table` | 空 | 自定义 slang 回复表；为空时使用 `data/darling_chat/slang_replies.json` |
| `nbot.paths.snowluma_db` | 空 | SnowLuma 的 `messages.db` 路径；供 `python -m nbot.stats` 只读统计每日活跃用户和消息量，留空则不启用 |

`darling_chat` 的提醒和 slang 文件、`rvc_cover` 的缓存、`meme_maker` 的头像缓存都落在 `data_dir` 下。升级旧机器时，把旧 `NcatBot/data/<plugin>/` 和旧 `NcatBot/plugins/<plugin>/data/` 合并到对应的 `data/<plugin>/` 即可；这些目录同样被 `.gitignore` 忽略。

### AI 用量日志

AI 用量日志不需要单独的配置项，固定写入 `<data_dir>/metrics/usage.jsonl`；`python -m nbot.stats --metrics <路径>` 可以临时指定其他日志文件。日志由 `plugins/darling_chat/ai_client.py` 的客户端包装器自动追加，每个 API 调用一行 JSON，只包含时间、API 类型、模型、耗时、输入/输出/总 token、缓存/推理 token、联网/图片搜索计数和成功/失败标记，不包含 prompt、回复正文、用户标识或密钥。该目录被 `.gitignore` 排除。`data_dir` 被修改后，新日志会写到新目录，历史记录不会自动搬移。

### 插件自己的配置

插件仍保留自己的调参项和业务白名单（例如 `darling_chat.history_limit`、`rvc_cover.rvc_model`），它们写在 `plugin.plugin_configs.<plugin_name>` 下，语义与 NcatBot 原生配置一致。身份、Key、LLM 地址和路径这些共享项由中央 `nbot` 段注入，插件 `on_load` 中的 `init_defaults()` 只提供默认值，不会覆盖中央值。

## 旧配置迁移

升级时如果配置文件仍指向旧位置，可通过以下任一方式提供旧配置：

- 在新配置文件的同级父目录放置 `NcatBot/config.yaml`（例如仓库在 `D:/work/nbot` 时会尝试读取 `D:/work/NcatBot/config.yaml`）；
- 设置环境变量 `NBOT_LEGACY_CONFIG` 指向旧配置文件；
- 把旧配置复制为仓库根目录的 `legacy-config.yaml` 后启动。

迁移会把旧插件配置中的 `owner_name`、`good_id`、`deepseek_base_url`、`ark_base_url`、`deepseek_api_key`、`ark_api_key`、`jkapi_api_key`、`ffmpeg_path`、`meme_dir`、`slang_reply_table_path` 提升到 `nbot` 段，其中共享字段已存在于 `nbot` 时以新字段优先；旧插件自己的调参项会保留。迁移后旧配置不会删除，确认新配置工作正常后可自行清理旧目录。

## 安全提醒

- 不要提交 `config.yaml`、`.env*`、`data/`、日志或模型文件；仓库已经在 `.gitignore` 排除它们。
- 不要把 API Key 写进 README、测试、截图或聊天记录。如果怀疑 Key 曾进入版本库，应先到服务商控制台轮换/撤销，再重写历史。
- 保存配置时会尝试把文件权限设为仅所有者可读写（`0600`），但这不能替代磁盘加密和访问控制。
