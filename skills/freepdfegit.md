---
name: freepdfegit
title: freepdfegit（本地 PDF 编辑器）维护手册
tags: [pdf, electron, 前端, 桌面应用, e2e, 自证]
---

# freepdfegit 维护手册

`C:\Users\Administrator\Desktop\freepdfegit` —— 本地 PDF 阅读 / 编辑 / 转换 / 识别工具。
Electron 33 外壳 + 纯手写前端 + 零依赖 Node 本地服务。产物 `release/`（安装版 exe + 免安装 zip）。

## 架构（改之前先认清这六层）

```
index.html          主页功能面板 + 编辑器骨架（两个视图靠 body.doc-open 切换）
app.js              阅读渲染（PDF.js）、批注、撤销、buildPdf、保存
src/kit.js          弹窗 / ZIP 写入器 / DOCX 生成 / 中文字体 / 另存为
src/content.js      解析原文 run → 就地改字浮层 → 导出时盖底+重画
src/exporting.js    图片 / Word / TXT / 网页 / 压缩 / AES-256 加密
src/ocr.js          扫描识别（本机服务转发视觉模型）
src/tools.js        工具箱 + 主页动作表 ACTIONS（对话框都在这）
src/ui.js           视图切换、菜单、动作绑定
src/e2e.js          ?e2e=1 时的验收钩子 window.__fp（只在带参数时生效）
server.js           静态 + /api/save + /api/font + /api/ocr（只听 127.0.0.1）
main.js             Electron 主进程（随机端口起 server，preload 暴露另存为）
```

## 六条不能踩的线

1. **中文写进 PDF 必须先 `doc.registerFontkit(fontkit)`**。漏了不会报错，字直接画不出来，
   只会看到一块空白底色 —— 这个坑踩过一次，排在第一位。
2. **`buildPdf()` 是唯一出口**。页面顺序、旋转、批注、正文改动、页码水印全都在这条线上叠加；
   导出图片 / Word / 压缩都调它，别另写渲染。
3. **坐标一律用 PDF 用户空间（左下原点、y 向上）**，用 `viewport.convertToPdfPoint` 换算。
   屏幕坐标只活在 DOM 层。
4. **打包后的 `__dirname` 在 app.asar 里是只读的**，输出目录必须是 `app.getPath('documents')`，
   否则整个应用起不来（表现为窗口都不出现）。
5. **`.ttc` 字体集合 pdf-lib 吃不了**，只认 `.ttf`。系统里优先 `simhei.ttf`。
6. **新功能必须「逻辑与界面分离」**：真正干活的写成 `FPE.tools.<函数>(入参…)`，返回结构化结果
   （`{ok, items:[{name, bytes, pages}], failed:[]}` 这种），对话框只负责收参数、调它、报进度。
   全塞进 `onClick` 里的功能**没法验**，也就没法证明做对了 —— 这条是上一轮“点了没报错 ≠ 做完了”的教训。

## 加一个新功能要动的地方

1. `src/tools.js` 的 `ACTIONS` 表加一条：`动作名: () => 打开对话框`；
2. `index.html` 主页加 `<button class="tile" data-act="动作名">`，或功能带加 `<button class="rb" data-act="...">`；
3. 需要写进 PDF 的话，要么挂成 `pg.annos` 新类型（在 `app.js` 的 `paintAnnos` 里加分支），
   要么写成 `pg.edits`（正文改动），要么在 `src/tools.js` 的 `applyDeco` 里按页画；
4. 需要系统能力（存盘、读字体、调外部 API）就加到 `server.js` 的路由里，前端 `fetch('/api/...')`。

## 验证方式（必须真跑，不接受“代码看起来对”）

### 起服务

```
run_shell: cd C:\Users\Administrator\Desktop\freepdfegit && node server.js --port=8912 --no-browser
```

`--no-browser` 才不会弹窗口；端口被占会自己换一个，以输出里的地址为准。

### 打开带验收钩子的页面（三步，别省）

```
browser_use action=open  url=http://127.0.0.1:8912/?e2e=1
browser_use action=wait  expr=!!window.__fp          timeout=15
browser_use action=assert checks=[{"name":"钩子在","expr":"!!window.__fp"}]
```

`__fp` 只在 `?e2e=1` 时存在。能给的东西：

| 调用 | 干什么 |
|---|---|
| `__fp.open(b64, 'x.pdf')` | 塞一份 PDF 进去（不弹选择框），返回 state |
| `__fp.merge(b64, 'y.pdf')` | 追加一份，模拟合并 |
| `__fp.tile('watermark')` | 等价于点那个功能入口（走 ACTIONS） |
| `__fp.call('batchWatermark', items, opts)` | 直接调 `FPE.tools` 上的函数 |
| `__fp.exportB64()` | 取回当前文档导出后的字节（base64） |
| `__fp.textOf(b64)` | 读回文字层 → `{pages, texts[]}` |
| `__fp.pageCountOf(b64)` | 只数页数 |
| `__fp.state()` | `{file, pages, sources, annos, edits, deco, modal}` |
| `__fp.modals()` | 当前开着哪些弹窗、里面什么字 |

### 断言模板（照抄改数字）

```
browser_use action=assert checks=[
  {"name":"文档 3 页","expr":"__fp.state().pages","expect":3},
  {"name":"水印参数记住了","expr":"JSON.stringify(FPE.tools.deco.wm||null)"}]
browser_use action=console          # 必须没有 err
```

导出 → 回读，一条表达式就能判：

```
browser_use action=eval expr="(async()=>{const b=await __fp.exportB64();
  const t=await __fp.textOf(b);
  return {bytes:b.length, pages:t.pages, hits:t.texts.map(x=>x.split('内部资料').length-1)};})()"
```

判据：**每页 hits 等于你配的处数**（`tile:true` 是每页 3 处）。搜不到就是没写进内容层，
只是画了张图 —— 那种“看着有、复制不出来”的，不算做完。

### 没有测试文件？页面里造一份

```
browser_use action=eval expr="(async()=>{const b=await __fp.makeSample(3);return (await __fp.open(b,'s.pdf')).pages;})()"
```

`makeSample(n)` 用标准字体写英文，**别给它传中文**（Helvetica 编码不了，会抛 WinAnsi 错）。
要测中文就传真实 PDF 的 base64。

### 点弹窗里的按钮

用 `eval` 找到那个按钮按文字点，比按像素坐标稳：

```
browser_use action=eval expr="(()=>{const m=document.querySelector('.mdl-mask');
  m.querySelector('.tabbar button[data-t=\"wm\"]').click();
  m.querySelector('#wmT').value='内部资料'; m.querySelector('#wmTile').checked=true;
  [...m.querySelectorAll('.mdl-foot button')].find(x=>x.textContent.includes('应用')).click();
  return 'ok';})()"
```

但这只能证明函数链通。**还必须有一步是真实点击**：先 `action=click selector=[data-act=watermark]`，
再 `action=assert` 断言 `.mdl-mask` 出现 —— 否则用户点不到入口也算“通过”。

### 三个坑

- `evaluate` 遇到 Promise reject 会直接报错（不会再吞成 null）。真吞成 null 了也要 `action=console` 复核。
- 每次 `browser_use open` 都是一次导航，**会把已打开的文档清掉**。顺序固定：open 页面 → 造/塞文件 → 操作 → 导出 → 读回，一条链走完，别中途再 open。
- 无头浏览器里弹 `FPE.modal` 的按钮点不到像素时，用 `__fp.tile()` / `__fp.call()` 走函数；
  但要**再单独验一次真实 UI**（`click` + `exists` 断言弹窗出现），否则等于只测了函数没测界面。

## 打包

```bash
taskkill /IM freepdfegit.exe /F          # 先关掉，否则 emptyDir 报错
mv release/win-unpacked release/_oldN     # 上一版目录重命名，别让 builder 撞上
npx electron-builder --win nsis zip
```

- `package.json` 的 `build.electronDist` 指向 `node_modules/electron/dist`，避免二次下载；
- 产物在 `release/`：`freepdfegit-1.3.0-安装版.exe`、`freepdfegit-1.3.0-win.zip`；
- 打完必须解压 zip 实跑一次，确认服务能起、静态资源都在包里（`src/e2e.js` 也要在）。

## 已知边界（别承诺做不到的事）

- 就地改字是**覆盖式**：视觉上原文没了，但原文仍在内容流里，复制/搜索还能搜到旧字。
  要彻底去掉，走「导出图片版」或先打印成图片。
- 不支持整段重排（一个词变长把整段挤开）。
- 电子签名请求、CA 证书签发需要服务器/资质，本地版只做手写签名与状态查看。
- OCR 要联网（视觉模型），离线环境只能抽已有文字层。
