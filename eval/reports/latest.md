# Nbot 评测报告

> 本报告由 `python -m eval` 自动生成。评测覆盖确定性决策层，不调用任何模型或网络服务。

- 生成时间（UTC）：2026-12-18T12:04:32+00:00
- Python：3.14.0
- Git：`f2e7025`（工作区有未提交改动）
- 数据集：`eval/dataset.jsonl`（289 条用例，SHA-256 `99f7dad8101ad6cd08231ab443a89c67ff2d9910ba3525ea6b7873762a80bad8`）

## 总览

| 指标 | 值 |
| --- | --- |
| 用例总数 | 289 |
| 通过 / 失败 | 285 / 4 |
| 总体准确率 | 98.62% |
| 任务宏平均准确率 | 98.80% |

### 能力组

| 能力组 | 任务数 | 用例数 | 准确率 |
| --- | --- | --- | --- |
| 文本后处理 | 7 | 57 | 100.00% |
| 意图与路由 | 6 | 60 | 96.67% |
| 表情包决策 | 3 | 28 | 92.86% |
| 解除限制模式 | 5 | 46 | 100.00% |
| 改图触发 | 1 | 12 | 100.00% |
| RVC / 音乐 | 7 | 86 | 100.00% |

### 任务

| 任务 ID | 名称 | 能力组 | 用例 | 准确率 | 失败 |
| --- | --- | --- | --- | --- | --- |
| `strip_bot_prefix` | 去除喵喵前缀 | 文本后处理 | 8 | 100.00% | 0 |
| `strip_echo_prefix` | 去复读前缀 | 文本后处理 | 8 | 100.00% | 0 |
| `extract_after_think_tag` | 剥离思考标签 | 文本后处理 | 6 | 100.00% | 0 |
| `clean_cq_codes` | 清理 CQ 码 | 文本后处理 | 7 | 100.00% | 0 |
| `extract_links` | 提取链接 | 文本后处理 | 8 | 100.00% | 0 |
| `split_into_sentences` | 按喵波浪线分句 | 文本后处理 | 8 | 100.00% | 0 |
| `ensure_meow_tail` | 统一猫尾 | 文本后处理 | 12 | 100.00% | 0 |
| `has_reminder_intent` | 提醒意图 | 意图与路由 | 8 | 100.00% | 0 |
| `looks_hard_task` | 困难任务粗筛 | 意图与路由 | 11 | 81.82% | 2 |
| `parse_local_datetime` | 本地时间解析 | 意图与路由 | 8 | 100.00% | 0 |
| `extract_slang_token` | 缩写识别 | 意图与路由 | 11 | 100.00% | 0 |
| `should_keep_bare_reply` | 短回复保留原样 | 意图与路由 | 10 | 100.00% | 0 |
| `is_public_http_url` | 公网链接校验 | 意图与路由 | 12 | 100.00% | 0 |
| `extract_meme_mark` | 提取表情包标记 | 表情包决策 | 8 | 100.00% | 0 |
| `looks_like_question` | 提问判断 | 表情包决策 | 12 | 83.33% | 2 |
| `is_meow_noise` | 纯语气词判断 | 表情包决策 | 8 | 100.00% | 0 |
| `unlimited_command` | 开/关命令识别 | 解除限制模式 | 13 | 100.00% | 0 |
| `unlimited_status` | 状态查询识别 | 解除限制模式 | 8 | 100.00% | 0 |
| `unlimited_passive` | 被动触发判断 | 解除限制模式 | 8 | 100.00% | 0 |
| `pending_follow_needs_judge` | 先图后文裁判 | 解除限制模式 | 7 | 100.00% | 0 |
| `looks_technical` | 技术话题粗判 | 解除限制模式 | 10 | 100.00% | 0 |
| `looks_like_image_edit` | 改图触发词 | 改图触发 | 12 | 100.00% | 0 |
| `rvc_match_command` | RVC 指令解析 | RVC / 音乐 | 18 | 100.00% | 0 |
| `rvc_safe_name` | RVC 文件名清洗 | RVC / 音乐 | 11 | 100.00% | 0 |
| `rvc_song_label` | RVC 歌名标签 | RVC / 音乐 | 10 | 100.00% | 0 |
| `music_clean_keyword` | 歌曲关键词清洗 | RVC / 音乐 | 13 | 100.00% | 0 |
| `music_split_name_artist` | 歌名歌手拆分 | RVC / 音乐 | 11 | 100.00% | 0 |
| `music_duration_parse` | 时长解析 | RVC / 音乐 | 12 | 100.00% | 0 |
| `audio_looks_like_audio_url` | 音频直链判断 | RVC / 音乐 | 11 | 100.00% | 0 |

## 任务明细

### 去除喵喵前缀（`strip_bot_prefix`）

- 能力组：文本后处理；指标：`exact`；通过：8/8
- 说明：去掉模型自报家门的「喵喵：」前缀（支持多行、重复前缀）

### 去复读前缀（`strip_echo_prefix`）

- 能力组：文本后处理；指标：`exact`；通过：8/8
- 说明：去掉模型复读用户原话时带出的「标签：」前缀

### 剥离思考标签（`extract_after_think_tag`）

- 能力组：文本后处理；指标：`exact`；通过：6/6
- 说明：去除 </think> 前的内容并清理前缀

### 清理 CQ 码（`clean_cq_codes`）

- 能力组：文本后处理；指标：`exact`；通过：7/7
- 说明：移除 CQ 码，保留 @QQ号 供模型理解

### 提取链接（`extract_links`）

- 能力组：文本后处理；指标：`list`；通过：8/8
- 说明：从文本和 QQ 卡片中提取 http(s) 链接并过滤图片资源地址
- 集合 P/R/F1：1.0000 / 1.0000 / 1.0000；顺序精确匹配：100.00%

### 按喵波浪线分句（`split_into_sentences`）

- 能力组：文本后处理；指标：`list`；通过：8/8
- 说明：按「喵+波浪线」切分回复，保留句末标点
- 集合 P/R/F1：1.0000 / 1.0000 / 1.0000；顺序精确匹配：100.00%

### 统一猫尾（`ensure_meow_tail`）

- 能力组：文本后处理；指标：`exact`；通过：12/12
- 说明：回复结尾规整为「喵~」，并覆盖活人感 allow_bare 分支

### 提醒意图（`has_reminder_intent`）

- 能力组：意图与路由；指标：`binary`；通过：8/8
- 说明：关键词/时间表达粗判是否需要提醒工具
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=5 FP=0 TN=3 FN=0

### 困难任务粗筛（`looks_hard_task`）

- 能力组：意图与路由；指标：`binary`；通过：9/11
- 说明：粗筛是否值得升级到强模型处理
- Precision 0.7143 / Recall 1.0000 / F1 0.8333；TP=5 FP=2 TN=4 FN=0

失败样例（最多 10 条，完整数据见 JSON 报告）：

| 用例 | 输入 | 期望 | 实际 |
| --- | --- | --- | --- |
| `t09_07` | <code>{&quot;text&quot;: &quot;你觉得新架构怎么样&quot;}</code> | <code>false</code> | <code>true</code> |
| `t09_08` | <code>{&quot;text&quot;: &quot;今天写代码好累&quot;}</code> | <code>false</code> | <code>true</code> |

### 本地时间解析（`parse_local_datetime`）

- 能力组：意图与路由；指标：`exact`；通过：8/8
- 说明：解析模型给出的本地日期时间并返回本地墙钟时间

### 缩写识别（`extract_slang_token`）

- 能力组：意图与路由；指标：`exact`；通过：11/11
- 说明：识别整条消息是否为待联网查询的英文/拼音缩写

### 短回复保留原样（`should_keep_bare_reply`）

- 能力组：意图与路由；指标：`binary`；通过：10/10
- 说明：活人感模式下短梗/反问/代码块等不强行补「喵~」
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=5 FP=0 TN=5 FN=0

### 公网链接校验（`is_public_http_url`）

- 能力组：意图与路由；指标：`binary`；通过：12/12
- 说明：链接抓取前拒绝 localhost、内网 IP 和非 http(s) 地址
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=2 FP=0 TN=10 FN=0

### 提取表情包标记（`extract_meme_mark`）

- 能力组：表情包决策；指标：`list`；通过：8/8
- 说明：从回复中抠出 [表情包:名字]，返回正文与名字
- 集合 P/R/F1：1.0000 / 1.0000 / 1.0000；顺序精确匹配：100.00%

### 提问判断（`looks_like_question`）

- 能力组：表情包决策；指标：`binary`；通过：10/12
- 说明：问句/求助不允许只用一张表情包糊弄
- Precision 0.8750 / Recall 0.8750 / F1 0.8750；TP=7 FP=1 TN=3 FN=1

失败样例（最多 10 条，完整数据见 JSON 报告）：

| 用例 | 输入 | 期望 | 实际 |
| --- | --- | --- | --- |
| `t15_03` | <code>{&quot;text&quot;: &quot;这是什么&quot;}</code> | <code>true</code> | <code>false</code> |
| `t15_07` | <code>{&quot;text&quot;: &quot;我知道怎么做&quot;}</code> | <code>false</code> | <code>true</code> |

### 纯语气词判断（`is_meow_noise`）

- 能力组：表情包决策；指标：`binary`；通过：8/8
- 说明：回复只有「喵~」等语气词时视为没有正文
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=6 FP=0 TN=2 FN=0

### 开/关命令识别（`unlimited_command`）

- 能力组：解除限制模式；指标：`multiclass`；通过：13/13
- 说明：识别解除限制模式的开启、关闭或非命令（三分类）
- Macro F1：1.0000

| 标签 | Precision | Recall | F1 | 样例数 |
| --- | --- | --- | --- | --- |
| `false` | 1.0000 | 1.0000 | 1.0000 | 6 |
| `null` | 1.0000 | 1.0000 | 1.0000 | 4 |
| `true` | 1.0000 | 1.0000 | 1.0000 | 3 |

混淆矩阵（行=期望，列=预测）：

| 期望 \ 预测 | `false` | `null` | `true` |
| --- | --- | --- | --- |
| `false` | 6 | 0 | 0 |
| `null` | 0 | 4 | 0 |
| `true` | 0 | 0 | 3 |


### 状态查询识别（`unlimited_status`）

- 能力组：解除限制模式；指标：`binary`；通过：8/8
- 说明：识别「解除限制状态」这类查询命令
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=5 FP=0 TN=3 FN=0

### 被动触发判断（`unlimited_passive`）

- 能力组：解除限制模式；指标：`binary`；通过：8/8
- 说明：解除限制模式下消息是否没有点名、由喵喵自行判断
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=1 FP=0 TN=7 FN=0

### 先图后文裁判（`pending_follow_needs_judge`）

- 能力组：解除限制模式；指标：`binary`；通过：7/7
- 说明：发图后紧接文字是否先跑「要不要接话」判断
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=1 FP=0 TN=6 FN=0

### 技术话题粗判（`looks_technical`）

- 能力组：解除限制模式；指标：`binary`；通过：10/10
- 说明：关键词粗判技术/排障话题，用于少插话提示
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=7 FP=0 TN=3 FN=0

### 改图触发词（`looks_like_image_edit`）

- 能力组：改图触发；指标：`binary`；通过：12/12
- 说明：粗筛这句话是否像要求对图片动手
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=8 FP=0 TN=4 FN=0

### RVC 指令解析（`rvc_match_command`）

- 能力组：RVC / 音乐；指标：`exact`；通过：18/18
- 说明：解析翻唱/清唱/取消等指令与参数，区分正常说话

### RVC 文件名清洗（`rvc_safe_name`）

- 能力组：RVC / 音乐；指标：`exact`；通过：11/11
- 说明：把歌名清洗成安全的文件名并截断长度

### RVC 歌名标签（`rvc_song_label`）

- 能力组：RVC / 音乐；指标：`exact`；通过：10/10
- 说明：从「歌名 - 歌手」中提取给文件名用的歌名

### 歌曲关键词清洗（`music_clean_keyword`）

- 能力组：RVC / 音乐；指标：`exact`；通过：13/13
- 说明：去掉「帮我翻唱一首…吧喵~」等噪音词

### 歌名歌手拆分（`music_split_name_artist`）

- 能力组：RVC / 音乐；指标：`list`；通过：11/11
- 说明：拆分「晴天 周杰伦」「晴天-周杰伦」等写法
- 集合 P/R/F1：1.0000 / 1.0000 / 1.0000；顺序精确匹配：100.00%

### 时长解析（`music_duration_parse`）

- 能力组：RVC / 音乐；指标：`exact`；通过：12/12
- 说明：把 B 站返回的 m:ss / h:mm:ss 转成秒

### 音频直链判断（`audio_looks_like_audio_url`）

- 能力组：RVC / 音乐；指标：`binary`；通过：11/11
- 说明：判断 URL 是否为可直接下载的音频直链
- Precision 1.0000 / Recall 1.0000 / F1 1.0000；TP=6 FP=0 TN=5 FN=0

## 失败样例汇总

共 4 条，以下展示前 50 条；完整数据保存在 JSON 报告的 `tasks.*.errors` 中。

| 任务 | 用例 | 输入 | 期望 | 实际 |
| --- | --- | --- | --- | --- |
| `looks_hard_task` | `t09_07` | <code>{&quot;text&quot;: &quot;你觉得新架构怎么样&quot;}</code> | <code>false</code> | <code>true</code> |
| `looks_hard_task` | `t09_08` | <code>{&quot;text&quot;: &quot;今天写代码好累&quot;}</code> | <code>false</code> | <code>true</code> |
| `looks_like_question` | `t15_03` | <code>{&quot;text&quot;: &quot;这是什么&quot;}</code> | <code>true</code> | <code>false</code> |
| `looks_like_question` | `t15_07` | <code>{&quot;text&quot;: &quot;我知道怎么做&quot;}</code> | <code>false</code> | <code>true</code> |

## 复现方式

```bash
python -m eval
python -m eval --fail-under 0.90
```

评测范围、指标定义、数据集扩展方式和当前已知局限见 `docs/EVAL.md`。
