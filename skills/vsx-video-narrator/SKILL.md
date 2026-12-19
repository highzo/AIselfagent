---
name: 影视解说成片流水线
description: 改「视频剪影解说」这个项目时用：看片→写解说词→配音→合成成片→发抖音/快手/视频号/小红书。含已知的 13 个坑、37 种风格（含「原剧输出」不出稿模式）和验证方法。
tags: video, tts, narration, publish, douyin, kuaishou, ffmpeg, electron, uni-app
category: media
triggers: 视频剪影,解说,解说词,配音,音色,tts,合成,成片,发布,抖音,快手,视频号,小红书,ffmpeg,剪影,电影解说,原剧解说,原剧输出,风格,抢话
priority: normal
---

# 影视解说成片流水线

项目在两个目录，改错地方等于白改：

| 目录 | 是什么 | 关键文件 |
|---|---|---|
| `Desktop\视频剪影解说` | 后端引擎，纯 Node，默认 8787 | `server.js`（大而全）、`find.js`（找片下载）、`styles.js`（风格表） |
| `Desktop\视频剪影解说-App` | 前端 uni-app + Electron 壳 | `pages/work/work.vue`、`pages/publish/publish.vue`、`desktop/publisher.js`（发布）、`common/fmt.js`、`common/store.js` |

引擎被 App 拉起（两个目录都要在），也可以单独 `node server.js` 调试。改了引擎代码**必须重启进程**才生效。

## 一、先分清「改了什么」和「真跑的是什么」

90% 的误判来自这里：用户跑的是 `release-1120\VSX-1.0.0-win-x64.exe`（旧包），你在改源码，两边行为根本不是一回事。

改完必须：
1. `node --check` 过一遍（只证明语法没错，不证明能用）
2. 引擎改动 → 重启后 curl 接口实测
3. 前后端联动的改动 → `npm run build:win` 打包，让用户换新包

## 二、十三个已经踩过的坑

### 1. 便携版的 ffmpeg 会凭空消失
portable 包自解压到 `%TEMP%\<随机码>\`，启动器退出时删掉整个临时目录；引擎是 detached 子进程还活着，手里的 ffmpeg 路径已经悬空。现象：**「生成配音失败」「合成成片失败」，界面没线索**。

更阴的是 `/api/health` 仍回 `ffmpeg: true`（那只是启动那一刻找到过），前端照常放行，点下去才 ENOENT。

修法：`ensureFF()` 每次用前确认文件还在；`run()` 遇 ENOENT 换路径重跑；`main.js` 的 `persistFfmpeg()` 把 ffmpeg 复制到 `%APPDATA%\vsx-app\bin\ffmpeg` 长期用。

### 2. 音色只有女声 = Python 没被找到
`edge-tts` 提供 24 档中文音色（含 12 档男声、东北/陕西/粤语/台湾）。它靠 `python -m edge_tts` 调用，而 Electron 的 PATH 里往往没有 Python —— 用户装了也用不上，列表只剩系统自带的「慧慧（女）」。

`_pyCandidates()` 必须扫全：官方安装器、`py`、conda、`%USERPROFILE%\.workbuddy\binaries\python\versions\*`、uv、注册表。**只查 `python`/`python3` 一定不够。**

### 3. 音色预设写错 = 列表一半是哑的
微软 zh 系列真实只有 14 个 base voice：晓晓/晓伊/云健/云希/云夏/云扬/小北(东北)/小妮(陕西)/曉曼/曉佳/雲龍/曉臻/曉雨/雲哲。

`edgeVoiceList()` 会拿 `--list-voices` 的真实名单再过滤一次，双保险。正则**不能写死三段式** `zh-CN-XXX` —— 方言是 `zh-CN-liaoning-XiaobeiNeural`，多一段。

### 4. 文件名把 `find-<时间戳>-` 一路带到成片上
下载落盘叫 `find-1794572018462-香港电影~ 笑傲江湖2：东方不败.mp4`。这个名字会跟到素材库、成片、发布标题。

- 下载完成后 `find.js` 的 `adoptName()` 改名（**只能在下完之后改**，下载中 `matchPrefix` 要靠它找文件）
- 成片命名用 `common/fmt.js` 的 `cleanName()`：去前缀、书名号优先、砍掉「终于更新啦！来看看吧！」这类尾巴、限 36 字
- **老文件不要批量改名**：`data/parts/*.json` 和 `data/find-done.json` 都以文件名为引用，改了会让已切好的分节全部失联。只在显示层用 `cleanName`

### 5. 抖音的静态提示被当成「正在上传」
页面里那句「点击发布后，如作品还在上传中，请勿关闭页面…」一直在 DOM 里。用 `/上传中/` 判断 → `uploading` 恒为真 → 16M 的文件 6 秒传完了、表单都渲染了，程序还傻等到 15 分钟超时。

判断前先把引导话术剔掉，表单信号要连续两轮才认。

### 6. 发布后 90 秒就判失败
抖音 3 分钟的视频转码要好几分钟，页面右下角一直挂着「正在发布」。只等 90 秒必然误判成「点了没发出去」，用户就跑去手动重发，平台上出现两条。

改成：只要页面还在「正在发布」就一轮轮顺延（硬上限 6 分钟）；确实进过「正在发布」但没等到成功的，回报 `{ok:true, pending:true}`，前端显示「已提交」，别谎报成功也别报失败。

### 7. 成功路径不写日志 = 冤枉一次成功
快手明明发成功了（视频管理里能看到），日志只有 `--- publish end`，于是被判成失败，白查一轮。**成功、异常都要落一行日志。**

### 8. 抖音封面：能设上，但要多做一步
2026-11-13 把这条路走通了，之前「点完成纹丝不动」的判断是**错的**。真实结构：

- 「设置封面」只是小节标题，能开编辑器的是卡片里「选择封面」
- 编辑器里的黑色「上传封面」按钮才是正经上传口。它的 input 是动态创建的，
  盲塞 `input[type=file]` 不触发 React 的 onChange —— 要用
  `Page.setInterceptFileChooserDialog` 截获 `Page.fileChooserOpened` 拿到
  `backendNodeId`，再 `DOM.setFileInputFiles`
- 点「完成」大约 3~6 秒后，横封面**已经生效**，平台会弹「设置竖封面获更多流量 /
  暂不设置 / 设置竖封面」引导框。这是**成功信号**，不是失败
- 不关这个引导框，它是一层全屏遮罩，后面连发布键都点不到 —— 用户看到的是
  「封面没设上 + 点了发布没反应」，其实是同一个东西。见到就点「暂不设置」
- 封面图分辨率必须 **> 672×420**，否则弹「分辨率过低」并被静默拒绝。
  `/api/cover?ratio=4:3` 直接输出 1080×810，不要用原始抽帧

成功判定别看「弹窗关没关」（关了也可能是取消），要回发布页数卡片：
占位「选择封面」变少，或卡片里出现 `background-image: url(...)`。

### 8b. 标题里带 # 会被视频号判「特殊字符」拒发
`publishPlan()` 以前给抖音/快手标题拼 ` #电影解说`，用户把同一份文案发视频号就被打回。
现在：标题只留片名+序号，`cleanTitle()` 把 `# @ * ~ $ % & = / \ | < > { } [ ] " '` 和 emoji
全部换成空格并压掉首尾标点；话题统一走 `tags`，只出现在简介里。
前端 `publish.vue` 输入框失焦时也洗一遍（`common/fmt.js` 的 `cleanTitle`），
`publisher.js` 的 `normalizeTitle` 是发布前最后一道。

### 8c. Kokoro 本地配音（断网可用）
`voice/models/` 下 `kokoro-v1.0.onnx`(325MB) + `voices-v1.0.bin`(4MB)，`voice/kokoro_worker.py` 常驻。
中文必须走 misaki 的 `ZHG2P` 再 `is_phonemes=True`：直接用 kokoro-onnx 的 `lang='cmn'`（espeak）
能出声，但音素集不是训练那套，调门全错、像外国人说话。`lang='zh'` 会直接抛
`language "zh" is not supported by the espeak backend`。

- 8 个 base voice（4 男 4 女）靠 speed + ffmpeg `asetrate` 音高拉出 14 档
- worker 常驻是必须的：模型加载 1.7s + jieba 0.7s，每段重开就是白等
- 装了 `kokoro-onnx` 后 `pip install "misaki[zh]"` 要 **19MB 的 jieba**，
  走默认 PyPI 会 20kB/s 超时，用 `-i https://mirrors.aliyun.com/pypi/simple/`
- 音色表里 `engine` 排序：`edge(2) > koko(1) > sapi(0)`，Kokoro 只做第二选择

### 9. 解说词「生成成功但其实空的」
`parseScenes` 失败时直接返回 `scenes: []` → 前端 `hasScenes` 为假 → 配音/成片按钮全灰，用户在页面上看到一坨 JSON 花括号，以为「格式不对」。

闸门按顺序：解析失败重问一次 → 首尾都检查覆盖度（只查结尾会让「11 段全挤在最后 25 秒」蒙混过关）→ 字数不够扩写（`max_tokens` 要给 4096，2400 会从中间截断）→ 字数超了先压缩再硬截。

字数基准：系统语音实测 **3.9~4.0 字/秒**，不是 2.2 —— 这是把「字数」换算成「配音时长」的唯一常数。
但**指标不是「铺满画面」**：2026-11-18 起按 `pDur × 1.0~1.7` 算（只讲三成），
详见「四点七」。写多了不是废话多，是把原片的人声顶掉了。

## 三、发布链路怎么调试

`desktop/publisher.js` 用 `webContents.debugger` + CDP（`DOM.setFileInputFiles` / `Input.dispatchMouseEvent` / `Input.insertText`），`persist:vsx-login-*` 分区存登录态。

- 单平台真机跑：`desktop/_run-real.mjs <douyin|kuaishou|wechat|xhs> <视频绝对路径> <标题>`
- 只验封面：`out\probeapp2\index.js`（用 `electron.exe out/probeapp2 <视频> <封面jpg>` 跑）——
  不点发布，只走「开编辑器 → 上传 → 完成 → 关引导框」这一段，40 秒出结果
- 探 DOM 结构：`out\probeapp3`（命中测试 + React fiber onClick）、`out\probeapp5`（延时连点）
- **跑 electron 测试脚本必须 `env -u ELECTRON_RUN_AS_NODE`**：工作台环境里这个变量是 1，
  会让 electron.exe 以纯 Node 模式启动，报 `Cannot read properties of undefined (reading 'setPath')`
- 登录态探测：`desktop/_status-now.cjs`
- 查作品列表：`desktop/_check-manage.mjs douyin`
- 日志：`%APPDATA%\vsx-app\publish.log`；截图：`%APPDATA%\vsx-app\shots\`
- 调试开关：`VSX_SKIP_COVER=1` 跳过封面

几个硬约束：
- 视频号表单在 iframe 里（`/micro/content/post/create`），主文档只有 11 字，要 `pickDoc()` + `frameOffset()`
- `contenteditable=""` 是空字符串，`[contenteditable="true"]` 匹配不到
- 隐藏窗口必须 `backgroundThrottling: false`，否则 SPA 的 iframe 迟迟不挂载
- `loadURL` resolve ≠ 页面就绪（抖音刚 load 完正文只有 6 字），要轮询等 `waitReady`
- 点发布按钮用打分（尺寸/标签/role/类名/背景色），按「谁最靠下」会点中快手 24×19 的小标签

## 四、标题规则

`common/fmt.js` 的 `filmTitle(name, index)` → `三体 03`。去 `find-` 前缀、取书名号片名、抠节号。

各平台字数上限（引擎 `TITLE_MAX`）：小红书 20 / 视频号 16 / 抖音 30 / 快手 28 / YouTube 90。**小红书 20 字是硬顶**，超了直接发不出去。

**2026-11-18 用户把规则说死了：标题「除了文字和数字其他不能有」。**
上一版还留着 `《》【】、。：；` 这些「平台都认」的符号，照样被卡 —— 各平台判定标准不公开还会变，
所以 `cleanTitle()` 现在是白名单：只留汉字（含 `〇`）、字母、数字、空格，其余一律换空格。

```js
.replace(/[^\u4e00-\u9fa5\u3007a-zA-Z0-9 ]/g, ' ')
```

`《三体》01｜一口气看完 #电影解说` → `三体 01 一口气看完 电影解说`。
三处各洗一遍（后端 `server.js`、前端 `common/fmt.js`、发布前 `desktop/publisher.js` 的 `normalizeTitle`），
**任何一处没同步，用户手改过的标题就会带符号发出去。**

## 四点四、文案（描述）有硬字数上限，超了整条发不出去

用户原话：「描述字数必须控制，不然快手那里有字数限制」。

快手官方写 500 字符，但它是唯一一个「描述一长、整条发不出去」的平台，实际留的余量要按最紧的算：

| 平台 | 描述 + 话题合计上限（`DESC_MAX`） |
|---|---|
| 快手 | 150 |
| 抖音 / 微信视频号 | 200 |
| 小红书 | 300 |
| TikTok | 150 |
| YouTube | 800 |

两个细节，缺一个就白改：

1. **先扣话题再算描述**：平台算的是「描述 + #话题」总长。`publishPlan()` 里
   `descMax = DESC_MAX - tags.join(' ').length - 2`，只盯描述本身必然超。
2. **按整句截，不要 slice**：`clipDesc()` 按 `。！？；` 累加，到 62% 额度再收手。
   切出「他没想到去福州的路竟然那么」这种断头话，比短十几个字难看得多。
   截到 62% 就停是刻意的 —— 描述短一点不影响，读着通顺才有人点。

前端 `publish.vue` 的 textarea 绑 `:maxlength="plan.descMax"` 并显示 `n/上限`；
`publisher.js` 里 `clipForPlatform()` 是发布前最后一道，**必须放在「标题补进描述」之后**
（快手没有独立标题框，程序会把标题拼到描述开头，标题也占额度）。

## 四点五、配音有三条腿，别只盯着一条

| engine | 音色数 | 依赖 | 什么时候用 |
|---|---|---|---|
| `edge` | 26 档（男 12 / 女 14，含东北/陕西/粤语/台湾） | Python + `edge-tts` + 联网 | 默认，音质最好 |
| `koko` | 14 档（男 7 / 女 7，名字带「本地」） | 模型 325MB + `kokoro-onnx` + `misaki[zh]` | 断网、或者用户嫌在线音色不够 |
| `sapi` | 9 档 | Windows 自带 SAPI | 前两个都挂了的兜底 |

voice id 格式：`engine|voice|rate或speed|pitch`，如 `koko|zm_yunjian|0.95|1`。
`/api/tts` 里 koko 失败会自动退同性别 edge，再退 sapi，返回里 `fallback` 字段写明原因。

## 四点六、原片不能跟解说抢话（音频混音的唯一正解）

用户原话：「原片说话时候我们配音居然去抢话，应该原片说话时候别说话」。

**先别急着去优化「找静音缝」—— 那条路在这个项目上走不通。** 实测过：
- 《三体》（一口气看完类素材）180 秒里 `silencedetect` 只找到 7 段、各 0.5 秒；
- 《笑傲江湖》前 120 秒只有 4 段；
- 上了 `webrtcvad`（装了 `webrtcvad-wheels`）判「有人说话」占比 **99%**，
  mode 0~3、加 `highpass=250,lowpass=3400` 带通，全都是 91%~100%。
  它把满铺的配乐当成人声了。所以「VAD 找空隙」在这类片子上是死路。
- 没有真缝隙时，`detectQuietGaps` 会退回「全片最轻的 25%」当落点 ——
  那还是人在说话的地方，解说必然压在对白上。

**真正的根因是电平，不是位置。** 把用户那条成片拆开量：
原片 `-11.8dB` → 成片里被压到 `-23.4dB`，而解说自己就是 `-23.2dB`。
两条声音一样响，人耳分不出主次 —— 这就叫抢话。只压原片不够，还得把解说抬起来。

**改法是侧链压缩（sidechain compress）**，ffmpeg 自带，不用装任何东西：

```
[0:a]${duck}${bgDelay}aformat=sample_rates=44100:channel_layouts=stereo[org];
[1:a]${tempo}${voiceGain}${duck}${vTail},aformat=...,asplit=2[voM][voSC];
[org][voSC]sidechaincompress=threshold=0.002:ratio=20:attack=20:release=500:knee=4:level_sc=6:mix=1[bg];
[bg][voM]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0
```

参数每一个都有实测依据，别乱调：

| 参数 | 值 | 为什么 |
|---|---|---|
| `level_sc` | 6 | 默认 1 时解说只能把原片压 8dB，对白还在底下跟读；6 能压 28dB |
| `threshold` | 0.002 | 0.02 只压 15dB，不够；0.002 才是 28dB |
| `ratio` | 20 | 已是 ffmpeg 上限，想更深只能靠 threshold 和 level_sc |
| `attack` | 20ms | 短了切得生硬，长了第一个字被原片盖住 |
| `release` | 500ms | 短了在解说句之间一顿一顿抽吸，长了下一句压不下去 |
| `knee` | 4 | 软膝，压缩过渡不刺耳 |

解说侧还要 `volume=1.4,alimiter=limit=0.95:attack=5:release=60:level=0`：
语音峰均比有 20dB，直接加音量会削波，得用限幅器兜峰值。
**`alimiter` 的 `level` 必须显式写 0** —— 默认是 1，它会把输出自动归一到 limit，
加上去的 3dB 会被它自己吃掉。

实测结果（《三体》）：原片 `-12.1dB` → 压后 `-40.7dB`，解说 `-20.2dB`，差 20dB。
《笑傲江湖》：原片 `-27.8` → `-42.9`。

**验收方法**（不许只看「合成成功」）：

```bash
ffmpeg -v info -ss 3 -t 8 -i 成片.mp4 -af volumedetect -f null - 2>&1 | grep mean_volume
ffmpeg -v info -ss 3 -t 8 -i 原片.mp4 -af volumedetect -f null - 2>&1 | grep mean_volume
```
两句都要量，且要量在「解说正在说话」的那几秒上。只看整片平均会得出错误结论 ——
避让模式下原片 90% 时间原音，平均下来跟原片几乎一样，看着像没改。

已知取舍：`gap` 模式塞不满一半会退回整段铺（`voiceFit` 改成 `full`），
这在这类「一口气看完」素材上是常态 —— 它们根本没有缝隙。不要再想办法硬塞。

## 四点七、光调音量不够：密度才是「抢话」的根（2026-11-18）

用户第二次提同一句话：「解说还是自顾自抢话，可以话少要经典」。

音量那条改完实测差 20dB，他还是觉得抢。因为**根因不止响度，还有密度**：
旧指标要求解说占片长 65%~95%（2.4~3.5 字/秒），等于原片一张嘴、解说也一直在说。
两条人声同一时间都在输出，压到 -40dB 也只是「小声地抢」。

改法分两层，缺一层都不成：

**① 稿子少写**：`minChars/wantChars/maxChars = pDur × 1.0/1.35/1.7`（原来是 2.4/3.0/3.5）。
180 秒的节只写 240 字，约 65 秒配音。prompt 里写死三条：
段数 2~5 段、每段只 1~2 句每句 12~20 字、「原片里的人正在说话时你闭嘴」，
再加一句自检「读完像剧情简介一样一句接一句，就是写多了，删掉一半」。

**② 落点撒开**：`buildSparseNarration()`（server.js，在 `composeJob` 里自动跑，
**不看前端传的 voiceFit**）。只要配音时长在片长的 15%~78% 之间就启用：

1. 用 `silencedetect=noise=-38dB:d=0.22` 把配音切成句（TTS 句间必有停顿，这是天然切点）；
   `-32dB` 会把短停顿吞掉，切出来一大段，别用；
2. `留白 = (片长 - 配音总长) / (句数 + 1)`，下限 1.5 秒，**不设上限** ——
   话越少留白越长，这正是「话少要经典」的听感；
3. 每句用 `-ss/-t` 单独取出来，`adelay` 到落点，跟 `anullsrc` 全长底轨 `amix`；
4. 字幕按「每句时长占字数比」重切稿子（`splitTextByDurs`）—— 音频切句和文字切句
   不可能逐字对齐，但语速均匀，够用。

实测（70 秒配音 / 120 秒画面）：撒成 28 个点，句间 2.3~2.5 秒纯原片，
用 `silencedetect` 反查稀疏音轨能看见规整的「有声 2 秒 / 静音 2.3 秒」交替。
真实新稿（60 秒配音 / 180 秒画面）留白约 9 秒，每 14 秒说一句 5 秒的话。

**别再走的两条回头路**：
- 想用 `atempo` 把短配音拉长填满画面 —— 会把留白也拉长，语速变慢听着更怪；
- 想把稀疏音轨交给 `tempo` 逻辑压缩 —— 落点会整体前移，撒开就白撒了（代码里已 `tempo = 1` 锁住）。

## 四点八、新增「原剧解说」风格：只讲原剧，不加东西（2026-11-18）

用户原话：「做一个原剧解说选择……这样就解说原剧，不加其他的，里面角色是谁就解说谁，
里面干嘛就干嘛」。截图指的是 02 卡片里的「风格（共 N 种）」那一片。

实现要点（改动跨三个文件，缺一处就会出现「界面选了原剧解说、稿子还是悬念腔」）：

1. `styles.js` 顶部加 `{ id: 'plain', name: '原剧解说', plain: true, ... }`，并进前端常用格。
   ⚠️ 2026-11-18 第三轮起「原剧输出」（`id:'raw'`，见四点十）插在了它前面，
   所以**它不再是 `STYLES[0]`**；`styleOf()` 的回落已改成 `find(s => s.plain)`，
   别再把「没传 style 就是原剧解说」这件事寄托在数组顺序上。
   `plain: true` 是原剧解说的标记位，提示词构造靠它分叉。
2. `server.js` 里写作规则拆成 `head`（JSON 格式/段数/字数硬指标）+ `plainRule` / `voiceRule`。
   **两套内容规则是互斥的**：人设风格明确要求「只在转折处点一句、不要复述画面」，
   原剧解说恰恰要求逐幕讲画面 —— 共用一段 rules 必然有一边是错的。
   三个入口都要分支：按节写（`/api/script` 长片）、整片写（老前端整条视频）、`expandScript()` 扩写。
3. 前端 `common/fmt.js` 的 `STYLES` / `STYLE_COMMON`、`common/store.js` 默认值、
   `pages/work/work.vue` 的 `COMMON_STYLES` 都要同步；**风格列表本身是 `/api/styles` 下发的**，
   所以旧包也能看到新风格（只是不在常用格里、默认值仍是旧的）。

原剧解说的三条硬约束（都在提示词里，且第一条另有代码兜底）：

- **讲人，不讲镜头**：不许出现「镜头」「画面」「特写」「定格」「转场」「字幕显示」。
  光靠提示词不够 —— 小模型只拿到 4 帧截图，用摄影机口吻描述是最省力的路径，
  实测禁了以后仍会写「镜头切至城墙下」。所以加了 `stripCameraTalk()`：
  按标点切小句，含禁词的整句丢掉，扩写后再洗一遍（扩写是照原文补的，会把脏话带回来）。
- **不写作文**：「衣摆翻飞」「剑尖划出一道寒光」「杀机四起」这类修辞要改成大白话动作句。
- **称呼只用画面能指认的**：`castHint(body, plain)` 在 plain 下把 `小帅/小美` 这类占位外号
  当没填（前端默认值就是这两个），用户真填名字才生效。

验收方式：`POST /api/script {style:'plain', partIndex:1}`，用真实分节跑，
检查输出里有没有「镜头/画面」字样、有没有「小帅」、句子是不是「谁做了什么」。

## 四点九、原剧解说要先「查片子 + 认脸」（2026-11-18 第二轮）

用户原话：「原剧解说还得做解说之前去搜原剧大概情节、人物角色名字，不然解说牛头不对马嘴」。

现在 `/api/script` 在 `style=plain` 时多两步，都在 `server.js`：

**① `filmProfile()` —— 写稿前查这部片**
`cleanFilmName()` 先把片名洗干净（`find-` 时间戳、`香港电影~` 这类前缀、《》、`一口气看完`、
`60集全`、补零节号）。**只削「01」这种补零节号，别动「变形金刚 3」里的 3**，这条踩过。
然后 `webSnippets()` 抓必应（`cn.bing.com/search`，`<li class="b_algo">` 正则取摘要，8 秒超时，
失败一律返回空串）→ 交给模型整理成 `{film, year, characters[{name,who}], plot[], notes}`。
角色少于 3 个就换检索词重问一轮（实测拿到原著小说资料时模型会交空数组）。
结果缓存 `data/films/<sha1>.json`，带 `v: 3`，**改资料格式必须升 v**，否则旧缓存一直喂错东西。

**② `identifyFrames()` —— 先用画面认人**
只靠片名查资料必定翻车：实测一条《三体》素材，资料按 2023 电视剧查，画面其实是别人剪的解说视频，
模型把第一集一个年轻女人叫成「程心」（后面几季才出场）。所以抽 6 帧（0.15/0.3/0.45/0.6/0.75/0.9）
单独问一次：`{title, certain[], guess[], subtitles[], beats[]}`，然后 `onScreenHint()` 只把
**certain + 字幕里点到名的角色** 当白名单 —— 名单之外一律身份称呼。

三个已知坑，都已在提示词里写死：

- **演员名不是角色名**：查资料时模型会把「林正英」写进 characters（来自演职员表），
  一叫就全错。资料提示词明确禁演员名，使用规则再禁一遍；
- **跨季角色**：整部剧的人物表混着后面几季才出场的人，所以候选还要按「plot 里出现过」过滤；
- **certain 门槛要高**：远景、背影、人很小的一律不许进 certain，宁可空的（空数组不扣分，认错人整段报废）。

**素材本身的特性（很重要）**：用户上传的常常是 B 站那种剪好的解说视频，画面上烧着原片字幕和
片尾职员表。好处是 `subtitles` 能拿到最准的剧情；坏处是模型会照着念字（「白底上出现黑色毛笔字」
「武术指导名单…程小东」）。对策是两道：提示词禁止拿「字幕/字」当主语，代码里 `stripCameraTalk()`
把「字幕|职员表|演职员|名单|毛笔字|书法|字迹|片名」的整句也一并丢掉。

**还有一条最可靠的人工路径**：用户知道是谁时，直接在「角色称呼」里填真名（「叶文洁」「史强」），
`castHint` 在 plain 下会原样用，比任何推断都准。

**验收**：`POST /api/script {style:'plain', partIndex:1}`，看返回里的 `film` 和 `onScreen`
（认人明细已回传，不再靠猜日志），再对着抽帧（`ffmpeg -ss <t> ... -frames:v 1`）核对名字对不对。

## 四点十、「原剧输出」：整档不出稿，只植广告（2026-11-18 第三轮）

用户原话：「风格原剧解说前面还要增加一个原剧输出选择，选择这个就可以直接去合成，
跳过解说和合成语音环节，就是把广告植入就可以，直接合成后发布」。

它**不是一种写法，是「不写」**。所以三件事都不能少：

**① 风格表**：`styles.js` 里 `{ id:'raw', name:'原剧输出', raw:true }`，排在 `STYLES[0]`
（在「原剧解说」前面）。它没有 `sys`、没有 `voiceTags` —— 这一档不经过大模型。
`styleOf()` 的回落目标同步改成 `find(s => s.plain)`：**不能再用 `STYLES[0]`**，
否则任何一次没带 style 的请求都会变成「不写稿」，用户会以为模型坏了。
前端 `common/fmt.js` 的 `STYLES` / `STYLE_COMMON` 各加一条，id 必须一字不差。

**② `/api/script` 直接拒**：`styleOf(style).raw` → 400「原剧输出不写解说词」。
前端已经把 02 的出稿按钮藏了，但老包、脚本直连还会打过来 —— 让它花 20 秒写一份
没人要的稿子，比当场拒掉更糟。

**③ `/api/compose` 的事**：`const RAW = body.raw === true || body.style === 'raw'`，
然后 `voiceName`、`mp3Name` 都置空、`rawCues` 置 `[]`。
**必须用 `body.raw` 显式传，不要靠 style 猜** —— 老前端很容易把上一轮的 mp3/scenes 一起带上来。
置空之后配音、字幕、避让、稀疏铺排几条分支自然全跳过，剩下的就是「原片 + 广告卡/横幅 + 去水印」。

**④ 前端（`pages/work/work.vue`）用一个 `isRaw` 判断，别到处写 `S.style === 'raw'`**，
它同时控制：02 卡标题文案、角色称呼字段、出稿按钮、03 整张卡、四步进度里的中间两点、
`canCompose`（`S.file && (isRaw || hasScenes)`）。

⚠️ **2026-11-20 第四轮起，分段列表不再归 `isRaw` 管了** —— 原剧输出也要按节切，
见四点十一。`isRaw` 现在只管「没有稿、没有配音」这件事。

`doCompose` 里 raw 时 `mp3Name` 传空、`scenes` 传空、**但 `clip` 要传**（见四点十一）。
outName：有分节用 `_第NN节_原片.mp4`，没分节才用 `_原片.mp4`
（**`_成片.mp4` 是解说版的位置，同名会把解说版覆盖掉**）。
出片成功后给一个「去发布」按钮（`uni.switchTab('/pages/publish/publish')`）。

**⑤ 发布文案**：`publishPlan()` 收到 `raw:true` 时换一组话题（`#完整原片 #原声 #经典影视`，
还挂 `#电影解说` 就是标题党），描述给 `完整原片，原声全部保留，没有加解说。`
—— 不能留「（还没有解说词，先去制作页生成）」，那看着像半成品。
YouTube 的 `完整原片` 后缀要判重，否则拼出「人在囧途 原片 完整原片」。

**验收**：`POST /api/compose {raw:true, mp3Name:'<随便一个存在的 mp3>', scenes:[{...}]}`
成片时长必须等于 `片长 + 广告卡秒数`（多出来说明配音被混进去了），
抽 2 秒的帧应该是广告卡、20 秒的帧只有原片自带字幕。

## 四点十一、原剧输出也必须按节切（2026-11-20 第四轮，已完成）

用户原话：「选择原剧输出时候，他就不剪切成为很多段直接整部剧了，这个不行呢，
我们还是要剪切很多段去发的。」

上一轮（四点十）把「不切节」写成了规矩，**这是错的**。用户要的是「一条片子切几段分别发」，
跟写不写解说词无关。50 分钟的片子合成一条 `_原片.mp4`，发不出去也传不上。

### 现在的样子（复现过）

`out/` 里同时躺着 `隋唐英雄.mp4_原片.mp4`（整条 4 小时）和 `隋唐英雄.mp4_第02~06节.mp4`（解说分节）。
`doCompose` 里 raw 分支 `clip: !raw && ...` 直接把它干掉，`outName` 写死 `_原片.mp4`。

### 要改成

1. **分段列表对 raw 也显示**：`v-if="!isRaw && S.parts.length > 1"` → 去掉 `!isRaw`。
   `S.parts` 本来就存在（`ensureParts()` 选片时就切了，不受风格影响），只是被 UI 藏了。
2. **`partStateText(p)` 要 raw-aware**：raw 没有稿，显示「未写稿 · 0 字」是错的。
   raw 时文案只有两档：`done → 已成片`，其余 `→ 未合成`。
3. **`doCompose` 传 clip**：`clip: !raw && S.partIndex && p ? {...}` → `clip: S.partIndex && p ? {...} : undefined`。
   服务端 `composeJob()` 的 clip 逻辑跟 RAW 无关，两件事可以并存（已实测：
   `POST /api/compose {raw:true, clip:{start:0,end:4}}` → `seconds:4, done`）。
4. **outName 带节号**：`raw ? base + '_原片.mp4'` 改成
   `raw ? base + (S.partIndex ? '_第' + pad2(S.partIndex) + '节_原片.mp4' : '_原片.mp4')`。
   不带节号 → 第 2 节把第 1 节覆盖掉，用户下下来只有最后一段。
5. **出片后写回分节**：`startPoll` 的 done 分支里 `if (!isRaw.value && S.partIndex)` → 去掉 `!isRaw.value`，
   否则列表永远显示「未合成」，用户不知道该发哪一段。
6. **raw 也要能一键全出**：`batchGenerate()` 是「逐节写稿」，raw 没有稿。
   raw 时那个按钮要变成「一键合成全部原片」，**串行**逐节 `api.compose` + 轮询到 done 再提交下一节。
   并发提交 5 节 = 5 个 ffmpeg 同时抢 CPU，全都慢十倍还可能 OOM。
7. **短片不变**：`S.parts.length <= 1`（片长 ≤ 210 秒不切）时，raw 仍然整条出片，outName 仍是 `_原片.mp4`。

### 会撞上一个联动坑：`selectPart` 的批量保护

`selectPart()` 开头原本是 `if (S.batch && S.batch.running) return` —— 它是给「一键生成全部解说」
防误点用的。但「一键合成全部原片」也是靠 `selectPart(i)` 切节的，这个保护会让三节**全按第 1 节切**，
成片名还都叫 `_第01节_原片.mp4`（互相覆盖，最后只剩一份，用户发出去的只有第一段）。

改法：批量期允许切节，只跳过回写上一节草稿。

```js
const inBatch = !!(S.batch && S.batch.running)
if (!inBatch && S.partIndex && S.partIndex !== i) await saveCurrentPart()
```

`batchGenerate()` 不调 `selectPart`（它自己循环 `api.script` + `savePart`），所以放宽对解说没影响。

### 验收实测（2026-11-20）

9 条干跑断言 + 1 条真合成，21 项全过。真合成用 `uploads/t.mp4`（6 秒）切两节：

- `out` = `t.mp4_第01节_原片.mp4`，ffprobe 实测 **3.000000 秒**（原片 6 秒 → 确实只出了一节）
- `parts[0].state = done`、`parts[1].state = pending`（没有把两节都标成完成）
- 批量三节请求体：`clip` 依次 0-180 / 180-360 / 360-540，`outName` 第01/02/03 各一份

### 不许动

- 服务端 `server.js` —— 已实测支持 raw+clip，没有要改的
- `styles.js` / `common/fmt.js` 的 raw 定义
- `publish.vue`（它读 `S.out`，一节一条本来就对）
- `pages/work/work.vue` 末尾的 `installE2E()` 钩子块（见四点十二），函数名是外部契约

## 四点十二、`?e2e=1` 验收钩子（改 UI 必用）

「界面对不对」看不见，但「提交给引擎的请求体」骗不了人。`pages/work/work.vue` 末尾挂了一个钩子，
只在 URL 带 `?e2e=1` 时生效，正式包无影响：

```js
__vsx.setState({ file:'x.mp4', dur:540, style:'raw', partIndex:3 })
__vsx.fakeParts(3, 540)       // 造 3 节，不跑 ffmpeg
__vsx.dryCompose()            // 干跑：返回真正会 POST 的请求体（不发出去）
__vsx.dryBatch('一键合成')     // 干跑「一键合成全部」，返回数组
__vsx.state()                 // { isRaw, partIndex, out, parts:[{i,state,out}] }
__vsx.buttons()               // 可见按钮文案
__vsx.clickText('合成第 3 节')  // 按文字点真实 UI
__vsx.settle()                // 等干跑落地
```

干跑会**截断 `api.compose`**，不跑 ffmpeg（否则验一次要几分钟）。`clip` / `outName` 全在返回体里。

### 三个会骗过自己的坑

1. **`dryBatch` 不能等固定时长。** 串行合成的节奏取决于 job 轮询间隔，等 4 秒会只截到前两节，
   看着像「功能少提交了一节」。要等到 `S.batch.running` 变 false 且 composes 非空。
2. **浏览器会复用同一个标签页。** URL 没变就不重载，上一轮真跑留下的 `__vsx.dry = false`
   会被带过来 —— 干跑直接变成真发请求，或者干脆不提交。验收脚本开头一律先 `__vsx.dry = true`。
3. **`setState` 后要等一个渲染 tick。** Vue computed 更新到 DOM 不是同步的，
   紧接着 `buttons()` 会读到上一帧的文案（partIndex=2 却显示「第 3 节」）。等 80-150ms 再读。

### 起验收环境

```bash
# 1. 引擎（改引擎才需要重启）
cd Desktop/视频剪影解说 && node server.js          # 8787
# 2. 前端
cd Desktop/视频剪影解说-App && npm run build:h5
cd dist/build/h5 && python -m http.server 8913 --bind 127.0.0.1
# 3. 打开（hash 路由，页面要带 #/pages/work/work）
http://127.0.0.1:8913/?e2e=1#/pages/work/work
```

引擎地址：H5 下 `guessBase()` 会用 `location.origin`，8913 上没有引擎。
验收脚本先 `localStorage.setItem('vsx.engine','http://127.0.0.1:8787')` 再刷新，
或者在浏览器里直接 `__vsx.setState()` 摆状态（推荐，根本不需要连引擎）。

## 五、改完怎么算成功

不许拿「代码改完、语法通过」当交付。至少做到：

- 引擎：重启 + curl 实测，把接口真实返回贴出来
- 发布：真机跑一次，去作品的「作品管理」里数条数
- 前端：`npm run build:win` 出包，明确告诉用户「你现在跑的是哪个包」
