# 浏览器自动化硬骨头

按"症状 → 怎么确认 → 怎么改"排。每条都是真实踩过的。

## 1. 页面是壳，表单在 iframe
**症状**：URL 对，但页面正文只有十来个字，`input[type=file]` 是 0。
**确认**：打印 `document.body.innerText.length` 和 iframe 列表；逐个 frame 里查 file input。
```js
[...document.querySelectorAll('iframe')].map(f => f.src)
```
**改法**：定位到真正承载表单的 frame，之后所有取值/点击都对它执行；点击坐标要**加上 iframe 在页面里的偏移**。CDP 的 `DOM.getDocument` 看不到 iframe，塞文件要用 `Runtime.evaluate` 取 objectId 再 `DOM.setFileInputFiles`。

## 2. closed shadow DOM 里的按钮
**症状**：`querySelector('xhs-publish-btn')` 能拿到宿主，但 `.shadowRoot` 是 null，按钮文字取不到、点不到。
**确认**：宿主元素有 `getClientRects()`，但内部 `innerHTML` 为空。
**改法**：读宿主暴露的属性（`submit-text` / `submit-disabled`）判断状态，再用**鼠标坐标**点：取宿主 `getBoundingClientRect()`，按实测比例（两按钮居中时主按钮常在 0.6 左右）点，点完立刻验证。比例不对就换几个再试，别只试一次。

## 3. 填了但没写进去
**症状**：`execCommand('insertText')` 返回 true，页面还是占位符。
**真因**：① 窗口/标签没有焦点时它静默失败；② 选中的是隐藏的备用编辑器；③ 富文本组件只认真实键盘事件。
**改法**：先真实点击让元素聚焦 → 全选清空 → 用 CDP `Input.insertText` 或 `Input.dispatchKeyEvent` 逐字输入 → **回读 innerText 校验**，读不到就换下一种方式。
**选择器**：`contenteditable=""`（空字符串）是合法的"可编辑"，`[contenteditable="true"]` 匹配不到它。用 `[contenteditable]` 再自己过滤。

## 4. 可见性判断
```js
if (!el.getClientRects().length) continue;   // 对
if (!el.offsetParent) continue;              // 对 fixed 恒为 null，会误杀
```
另外：元素可能在首屏之外，`getBoundingClientRect().top` 大于视口高度时先 `scrollIntoView`。

## 5. 按钮一直是 disabled
**症状**：找得到按钮，但 `disabled` 或 `aria-disabled="true"`，点不动。
**确认**：打印按钮的 `disabled`、`className`、以及**必填字段是否为空**。
**真因**：多数是某个必填项没填上（描述、标题、分类），不是按钮坏了。先回去补必填项。
**注意**：很多前端把"禁用"做成 class（`is-disabled`）+ 事件里判断，DOM 上没有 `disabled` 属性 —— 这种只能试点，点完看有没有反应。

## 6. 点击被遮挡
**症状**：坐标对，但点到了浮层。
**真因**：输入触发的话题联想 / 下拉候选 / 新手引导。**改法**：点之前按 `Escape` + `blur()` 收掉浮层；引导框用文字匹配点掉（"下一步/知道了/跳过"）。
**顺序**：先筛"叶子节点"（没有子元素也带同样文字），再按位置排序（底部优先）。否则会点到侧边栏里同名的导航项。

## 7. 等不到条件
**症状**：轮询超时。
**真因**：等错了字（"发布" vs "发表"）、等错了元素（主文档 vs iframe）、条件太严。
**改法**：等待条件写成"任意一个成立即可"，并且把当前状态打进日志，超时后能看出卡在哪一步。

## 8. 提交成功却判失败
**症状**：后台能看到内容，程序报失败。
**真因**：提交后页面跳转/换 iframe，旧句柄失效，取值永远 null；或成功判定的正则写错（`\/` 在模板字符串里被吃掉 → "Invalid regular expression flags"）。
**改法**：
- 顶层 URL 变化是最硬的证据，优先用字符串 `indexOf` 判断，不用正则。
- 取值返回 null 时**重新定位文档**再继续等，不要死等旧句柄。
- 加一条"兜底特征"：发完回到空白上传页、列表页出现这条内容，都算成功。

## 9. 二次确认
提交后常弹模态框（"直接发表 / 声明原创"、"是否保存草稿"）。不点它，流程永远停在弹窗上。
**改法**：在等待循环里反复尝试点确认键，点到了就继续等结果。**自动流程不要替用户勾"原创/授权/同意条款"这类有法律后果的选项**，选最保守的那个。

## 10. 登录态判断
**不要**用"有没有 cookie"判登录（任何埋点 cookie 都会骗过它），也**不要**用"打开一眼"判。
**改法**：真打开目标页，看「URL 是否在登录页」「正文长度」「有没有上传框/表单」。判完缓存几分钟，别每个请求都开一次页面。
