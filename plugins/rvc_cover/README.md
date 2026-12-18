# rvc_cover — QQ 群里的 AI 翻唱

群里发一句 **`翻唱 晴天`**，喵喵就会去找歌、做人声分离、把你的音色换上去、混回伴奏，
然后把成品当成语音条 + 完整 mp3 发回来。

```
主人：翻唱 晴天
喵喵：🎤 收到！正在找「晴天」喵~ 大概要等一会儿～
      （约 30 秒后）
      [语音 45s]
      [文件 晴天-喵喵翻唱.mp3]
```

> 指令和歌名之间**要打一个空格**。`翻唱晴天`、`翻唱了个啥`、`翻唱起来` 这类不带分隔符的
> 会被当成普通聊天（不会点歌），免得把正常说话当歌名去搜。

---

## 它需要什么

| 组件 | 作用 | 必需 |
| --- | --- | --- |
| **RVCSVC-API 后端** | 真正的推理（UVR 分离 + RVC 音色转换 + 混音） | ✅ |
| **B 站搜索** | 把「歌名」变成「能下载的音频直链」（**默认首选**：DASH 音轨，比第三方直链稳） | 二选一 |
| **jkapi key** | B 站没货时的第二音源（多平台、能按歌手校正） | 二选一 |
| **ffmpeg** | 把整首歌切成 45 秒语音条 | 可选 |

插件本身**不做推理**，它只是个调度员：找歌 → 排队 → 调后端 → 抓文件 → 发出去。
这样换音色、换后端版本都不用改插件。

---

## 一、装后端（一次性，最重的一步）

> ✅ **本机已经装好了**：`<rvc-backend>\rvc_cover_backend_50\`，
> 桌面快捷方式「**AI翻唱后端**」（`C:\Users\user\Desktop\AI翻唱后端.lnk`）。
> 要用的时候双击它，等两个黑窗口起来（7860 = API，7897 = RVC WebUI）即可。

1. 去 [RVCSVC-API](https://github.com/CCYellowStar2/RVCSVC-API) 的 README 拿整合包链接：
   - N 卡 50 系（RTX 50xx）：**10.9GB** 版 ← 本机 5070 Ti 用这个
   - N 卡非 50 系：11.0GB 版
   - A 卡 / 核显：8.82GB 版
   直链（hf-mirror，国内可用）：
   `https://hf-mirror.com/MercyStar/RVCSVC-API-Pro/resolve/main/rvc_cover_backend_50.7z?download=true`
2. 解压到一个**纯英文路径**（这台机就是 `<rvc-backend>\`），运行 `一键启动.bat`，
   它会拉起两个窗口：`go-webui.bat`（RVC 本体，7897）和 `start_rvcapi.bat`（API，7860）。
3. 把自备的 `.pth` 音色模型丢进后端的 `assets/weights/`（别再套一层文件夹），
   index 文件放 `logs/` 并改成与 pth 同名，然后在 WebUI 里「刷新音色列表」。
4. 验证：浏览器打开 <http://127.0.0.1:7860>，能看到页面就说明通了。

> 🎙️ **本机当前默认音色：`heidanningning.pth`**（来自 `<downloads>\heidanningning\`）
> - `heidanningning.pth` → `RVC20260718\assets\weights\heidanningning.pth`
> - `heidanningning_added_IVF55_..._v2.index` → 复制两份：
>   `RVC20260718\assets\indices\heidanningning.index` 与 `RVC20260718\logs\heidanningning.index`
> - WebUI 自动匹配索引时只看两个根目录：`index_root=logs`、`outside_index_root=assets/indices`
>   （`webui.py:15-16`），并且要求**索引名里包含模型名**（`webui.py` → `get_index_path_from_model`），
>   所以 index 必须改成 `heidanningning.index` 这种同名形式，放这两处才不会白放。
> - 生效标志（后端日志）：`模型已切换为: heidanningning.pth，自动匹配索引: ...heidanningning.index`
>
> 🛟 另有一个**兜底补丁** `<repo>\_run\patch_rvc_backend_index.py`：整合包的
> `/run/infer_refresh` 只回模型下拉框，`app_rvc.py` 的 `index` 全局变量因此恒为空；
> 补丁让它在拿不到列表时自己扫 `logs/`、`assets/indices/`，并按名字相似度挑索引
> （这样哪怕 index 没改名、叫 `xxx_added_IVF..._v2.index` 也能用上）。
> `--check` 查状态，写完要重启「RVC API」窗口。

> ⚠️ 12GB 显存建议 `split_duet: false`、`max_concurrent: 1`。同时跑两首会 OOM。
>
> 💡 整合包里**自带 ffmpeg / ffprobe**（在 `RVC20260718\` 和 `RVCSVC-API-Pro\runtime\`），
> 插件的 `audio.find_ffmpeg()` 会自动去 `<rvc-backend>\*\*` 下面找，不用另外装。

---

## 二、装插件

插件已经在 `NcatBot/plugins/rvc_cover/`，NcatBot 启动时会自动加载（4 个插件 → 5 个）。

配置在 `NcatBot/config.yaml` 的 `plugin.plugin_configs.rvc_cover`，**必改**：

```yaml
rvc_cover:
  jkapi_api_key: "你的key"     # 留空也能用：只走 B 站（B 站是默认首选音源）
  music_source_order: "bilibili,jkapi"   # 先问谁找歌，改成 "jkapi,bilibili" 就换回 jkapi 优先
  rvc_base_url: "http://127.0.0.1:7860"
  rvc_model: "heidanningning.pth"  # 留空=用后端第一个音色；本机已固定为目标音色
```

---

## 三、指令

| 指令 | 说明 |
| --- | --- |
| `翻唱 歌名` | 搜歌 + 翻唱（`翻唱 晴天` / `翻唱 晴天 周杰伦`）。**指令和歌名之间必须有空格**（或 `：`、`《》`），`翻唱晴天` 会被当成普通聊天 |
| 引用 + `翻唱` | 群里有人发了 mp3（群文件）或语音，你**引用那条**再发 `翻唱`，就直接翻那个音频，不搜歌。也可以写 `翻唱 这首歌` |
| `清唱 歌名` | 只要人声，不要伴奏 |
| `翻唱链接 <url>` | 用你自己的音频直链（mp3/wav/flac/m4a） |
| `翻唱状态` | 后端在不在、什么版本、当前音色、排队几首 |
| `翻唱模型` | 后端有哪些音色可用 |
| `取消翻唱` | 取消当前这首（顺带清掉排队的） |
| `翻唱帮助` | 用法 |

`/翻唱`、`cover`、`capella`、`linkcover` 也都认。

### 用自己的音频（引用群里那条）

群里已经有人发过 mp3（群文件）或某条语音，**引用那条消息，再发一个 `翻唱`**，
就直接翻那个音频，不用去搜歌：

```
主人：[引用 云原神-喵喵翻唱.mp3]  翻唱
喵喵：🎤 收到！正在翻唱你引用的「云原神」喵~
```

- `翻唱 这首歌` / `翻唱 这个` / `翻唱 它` 效果一样；
- 群文件会自动按 `file_id` 换下载链接，语音消息（`.amr`）也能解；
- 引用的东西不是音频（纯文字/图片）就当没引用，会提示你自己写歌名。

发出来的东西有两样：

- **一条 45 秒语音**：不是从头开始的，插件会先算出音量包络，在 `[10% 总长, 结束前 45 秒]`
  里找「持续最响」的那段——也就是**副歌**，晴天落在 0:48、起风了落在 1:03。
- **一个完整 mp3**：文件名是 `歌名-喵喵翻唱.mp3` / `歌名-喵喵清唱.mp3`（群文件和私聊都一样）。

搜歌的顺序**默认是 B 站优先**（2026-11-20 按用户要求改）：B 站是 DASH 音轨（AAC，
常见 192k），比 jkapi 那些第三方直链稳、也基本不会碰到「加密 mp3」，代价是多一次
`view`+`playurl` 请求（约多 1 秒）。配置项 `music_source_order: "bilibili,jkapi"`
控制这个顺序，想换回 jkapi 优先就写 `"jkapi,bilibili"`，只写一个就只问那个。

B 站这一路：搜到视频 → 立刻换音频直链 → 换不出来（番剧 / 大会员 / 锁区）就自动
继续问 jkapi，不会因为 B 站没货就整个失败。文件名用的是**你点的歌名**（`晴天-喵喵翻唱.mp3`），
不是 B 站那种标题（否则会变成「【Hi-Res无损音质】｜《晴天》- 周杰伦 -‘故事的小黄花’-喵喵翻唱.mp3」）。

jkapi 这一路：按 `qq → kg → kw → wy` 四个平台试（每个平台 2 种关键词写法），
**并发的**——第一轮打首选平台，命中歌手就直接用，没命中才并行打其余平台。
单次请求超时压到 8 秒（jkapi 正常 1 秒就回，超时基本等于挂了），所以最坏 ≈16 秒给结论，
不会像以前那样某个平台卡住、整次搜索拖到两分钟。
两边都会做**相关性校验**，宁可说没搜到，也不拿一首不相关的歌去翻唱。

> B 站搜索：先试 `wbi/search/type`（带 `buvid3` cookie），这个接口偶尔会「code=0 但 0 条结果」，
> 这时会自动换回 `search/type` 再要一次（实测能拿到 20 条）。两个都空才算没搜到。
>
> 搜索词**不拼「翻唱 伴奏」后缀**（2026-11-20 改）：RVC 要有人声的原曲，加了这种后缀
> 会把纯伴奏、翻唱视频排前面（实测挑到「小石Disco—歌曲伴奏」，人声都没了）。
> 现在会对标题里的 `伴奏 / instrumental / 纯音乐 / 无人声 / karaoke / 消音 / 翻唱 /
> cover / reaction / 教程` 扣 4 分，对 `原唱 / official / mv / 完整版 / 无损` 加 2 分；
> 还会看**时长**：2 分钟到 8 分钟的 +2（可能是整首歌），不到 1 分钟或超过 10 分钟的 -3
> （片段、直播回放都不适合换音色）。
>
> **B 站给的是 BV 号，Pro 后端吃不下**（它会直接回
> `直链必须以 http:// 或 https:// 开头！`，2026-11-20 群里实测撞到）。
> 所以插件会自己把 BV 换成音频直链：`x/web-interface/view` 拿 cid →
> `x/player/playurl?fnval=16` 取 DASH 音轨（码率最高的那条）→ 带
> `Referer: https://www.bilibili.com/` 下载（B 站 CDN 不带 Referer 直接 403）。
> 换不出来（番剧 / 大会员 / 视频被锁）会明确告诉你「只在 B 站找到视频，但没取到音频」。
> 老版 8 参数后端本来就认 BV 号，走原路不变。

拿到链接后还有一道**音源体检**：下载完立刻用 ffmpeg 真解 1.5 秒，解不出来就说明是加密音源
（冷门歌常被给到 `kw-er.kuwo.cn` 的加密 mp3），这时会自动换下一个平台，
再不行就拿搜到的歌手名拼「歌名 歌手」重搜一遍（比如 `云·原神` 搜不到，
`云原神 鹿喑` 就能找到 QQ 音乐的可播版本）。全都不行才会回你「这几个平台的音源都放不出来」。

---

## 四、两种后端都兼容（这个坑踩过）

- **原版（8 参数）**：第一个参数只认「网易云 id / 网易云链接 / B 站 BV 号」。
  喂 mp3 直链会走到 `split('id=')[1]` 然后 IndexError。
- **Pro / 整合包版（19 参数）**：第一个参数直接吃音频直链。

所以插件启动时会先 `GET /gradio_api/info` 读 `/convert` 的参数表：

- 有 `f0_method` / `adaptive` / `a_capella` → 判为 Pro，直接喂 jkapi 直链；
- 只有 8 个参数 → 判为原版，自动改用 B 站搜索拿 **BV 号** 再提交。

`翻唱状态` 里能直接看到判成了哪一种。

---

## 五、参数说明（`config.yaml`）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `music_platform` | `qq` | **别改成 `wy`**：网易云源实测大量返回翻唱版 / beat 素材 |
| `key_shift` | `0` | 变调（半音）。男声唱女声歌可以 `+5` 左右 |
| `adaptive_shift` | `true` | 自适应变调，按你的音域自动算，比手调准 |
| `f0_method` | `rmvpe` | 音高提取算法，最稳 |
| `reverb` | `4` | 混响强度，越小越干 |
| `uvr_choice` | `""` | 留空=用后端默认分离模型 |
| `split_duet` | `false` | 对唱曲分男女声。**很吃显存**，11GB 别开 |
| `max_concurrent` | `1` | 全局同时翻唱几首。12GB 别调大 |
| `queue_limit` | `3` | 同一会话最多排几首 |
| `per_user_cooldown` | `120` | 同一人两次点歌间隔（秒） |
| `daily_limit` | `20` | 每人每天上限 |
| `preview_secs` | `45` | 语音条多长（QQ 单条一般 ≤60s） |
| `send_full_file` | `true` | 再补一份完整 mp3 |
| `voice_segments` | `1` | 最多发几条语音，多了刷屏 |
| `ffmpeg_path` | `""` | 留空则自动找 PATH / 插件 `bin\` / `_run\ffmpeg\` / **RVC 整合包自带的 ffmpeg** |
| `allowed_users` / `allowed_groups` | `[]` | 留空=不限 |

---

## 六、出问题了看哪里

| 现象 | 原因 / 处理 |
| --- | --- |
| `翻唱后端没起来` | 双击桌面「AI翻唱后端」图标；或端口不对（改 `rvc_base_url`） |
| `没搜到这首歌` | 提示里括号内会写原因：`jkapi: 只找到不相关的歌（X - Y）` 说明搜到的不是你点的；`超时/连接失败` 是接口抽风，过几十秒再试；`bilibili: 412` 是 B 站风控 |
| `后端是原版…没搜到对应的 B 站视频` | 后端只认 BV 号，但 B 站搜索没找到。换歌名或升级整合包 |
| 发出来是文件不是语音条 | 没找到 ffmpeg（`翻唱状态` 里能看到路径），装完重启即可 |
| `convert` 报 `not in the list of choices` | Gradio 下拉框不接受空串，插件已自动回落到第一个候选；出现说明后端加了新选项 |
| 同一首歌换过音源后，成品还是**旧的长度/旧的人声** | 两侧都按「上传文件名」做缓存：删掉 `plugins\rvc_cover\data\cache\<歌名>.mp3`，以及后端 `RVCSVC-API-Pro\output\MSST-BS-RoFormer\<歌名>*`、`RVC20260718\TEMP\<歌名>*`，再点一次 |
| 提示「只在 B 站找到视频，但没取到音频」 | 那条视频要大会员 / 是番剧 / 已失效；插件会自动降码率再试，全不行就换 jkapi。也可以直接 `翻唱链接 <mp3 直链>` |
| 翻唱出来不像原唱 | `music_platform` 是不是被改成 `wy` 了（会搜到翻唱版再翻唱） |
| 提示「这几个平台的音源都放不出来」 | 搜到的都是**加密音源**（常见于冷门歌的酷我 `kw-er.kuwo.cn` 链接：后缀是 mp3、内容加过密，ffmpeg 直接 `Header missing`）。插件会自己换平台、再拿「歌名 + 歌手」重搜；全都不行就是真没有能用的源——换首歌，或直接 `翻唱链接 <mp3 直链>` |
| 后端报 `直链必须以 http:// 或 https:// 开头！` | 2026-11-20 之前的 bug：B 站兜底只给 BV 号却被当成直链提交。现在会把 BV 换成音频直链（见第三节），若仍看到这句请确认插件已是最新版本 |
| 后端报 `Decoding failed / ffmpeg returned error code: 1` | 加密音源。现在插件**先把音频自己解码校验一遍**，这种文件不会再送进后端 |
| 提示「只在 B 站找到视频，但没取到音频」 | 那条视频取不到音轨（番剧 / 大会员 / 被锁区）。换个视频或换歌名 |
| 后端报 OOM | `split_duet` 关掉、`max_concurrent` 保持 1 |

后端自己的日志在后端解压目录里；插件的日志在 `NcatBot/_run/ncatbot.log`，
搜索 `[翻唱]` 就能看到每一步。

---

## 七、本地测试（没有显卡也能跑）

```powershell
C:\Python314\python.exe <repo>\_run\test_rvc_local.py          # 77 项：音源清洗 / 音源顺序 / 时长评分 / 相关性 / BV换直链 / 签名探测 / SSE / 指令解析 / 文件名
C:\Python314\python.exe <repo>\_run\test_rvc_flow.py           # 19 项：整条流程（mock 后端，含本地缓存+上传+引用音源）
C:\Python314\python.exe <repo>\_run\test_rvc_live.py           # 10 项：真后端端到端（要开着 7860）
C:\Python314\python.exe <repo>\_run\test_rvc_live.py 雨爱       # 换一首歌跑，argv 传歌名
C:\Python314\python.exe <repo>\_run\test_source_guard.py        # 5 项：加密音源必须被拒、正常 mp3 必须过
C:\Python314\python.exe <repo>\_run\test_source_fallback.py     # 8 项：真网络验证「云·原神」能自动换到可播源
C:\Python314\python.exe <repo>\_run\test_cmd_parse.py           # 24 项：指令必须带空格（含「翻唱了个啥」回归）
C:\Python314\python.exe <repo>\_run\test_quoted_source.py       # 31 项：引用 mp3/语音 → 翻唱（含 file_id 换链接）
C:\Python314\python.exe <repo>\_run\probe_quoted_download.py    # 真机：QQ 群文件直链能不能下下来 + 解码
```

前两个脚本会起一个**假的 Gradio 后端**，所以不装 RVC 也能验证插件逻辑；
第三个是本机真跑，报告分别在 `_run\rvc-report.txt`、`_run\rvc-flow-report.txt`、
`_run\rvc-live-report.txt`。

---

## 八、实测耗时（RTX 5070 Ti Laptop 12GB，`heidanningning.pth`）

| 场景 | 耗时 |
| --- | --- |
| 5 分钟整首歌，**第一次**（含模型冷加载） | ~8 分钟 ❌ 已优化掉 |
| 5 分钟整首歌，热后端 | **80 秒** |
| 同一首再点一次（命中本地音源缓存 + 后端 UVR 缓存） | **26 秒** |
| 换一首从没翻过的歌（要重做 UVR 分离），如「雨爱」 | 第一次 **101 秒**，再点 **33 秒** |
| 90 秒片段 | 20 秒 |

> 第一次跑会慢，是因为要往显存里加载 hubert / rmvpe / 分离模型，之后就好了。
> 插件会先把音频下到 `data/cache/<歌名>.mp3` 再上传给后端——后端拿**上传文件名**
> 当 UVR 缓存 key，所以同一个歌名第二次能直接跳过人声分离。

搜歌本身（jkapi 正常时）约 **1 秒**；jkapi 抽风时会退到 B 站，最坏 ≈16 秒给结论。

---

## 九、启动 / 停止（整栈）

```powershell
<repo>\start-bot.cmd              # 翻唱后端 + SnowLuma + QQ 注入 + OneBot + NcatBot
<repo>\start-bot.cmd -NoRvc       # 只聊天，不起翻唱后端
<repo>\stop-bot.ps1               # 停机器人（后端保持热着，下次翻唱快）
<repo>\stop-bot.ps1 -StopRvc      # 连翻唱后端一起关
```

完整运维说明见 `<repo>\交接文档.md`。