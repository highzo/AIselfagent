---
name: 浏览器自动化
description: 自动打开网页、点击、填表、上传、验证结果；遇到框架页、影子 DOM、弹窗、等待时机这些坑时按 REFERENCE.md 排。
tags: browser, playwright, scraping, automation, cdp
category: automation
triggers: 网页,抓取,爬,点一下,登录页,自动操作,截图,点击,填表,上传,发布到,浏览器,browser
priority: normal
---

# 浏览器自动化

自动化失败 90% 不是"点不到"，是**你以为你在操作页面，其实你在操作壳**。

## 铁律三条

1. **先看页面到底有什么，再决定点哪**。动手前先打印：URL、正文长度、输入框个数、file input 个数、可见按钮文字。正文长度 11 个字的页面不是"没加载完"，是「表单在 iframe 里」。
2. **点了必须验，验不到等于没点**。每一步之后重新读状态（URL 变了？文字变了？按钮从 disabled 变 enabled？）。只发 click 不验结果，等于在猜。
3. **可见性判断别用 `offsetParent`**。它对 `position:fixed` 恒为 null，会把真按钮判成隐藏。用 `el.getClientRects().length`。

## 常见坑（详细对策见 REFERENCE.md）

| 现象 | 真因 |
|---|---|
| 填了输入框但页面是空的 | `execCommand` 在窗口无焦点时静默失效；或选中的是隐藏的同名元素 |
| 找不到按钮 | 按钮在 iframe / closed shadow DOM / 首屏外（要先滚动） |
| 点击落在错的地方 | 坐标算了 iframe 偏移没算滚动；或用 `el.click()` 点了被遮挡的元素 |
| 一直卡在等待 | 等的条件永远不会成立（比如等"发布"但按钮写的是"发表"） |
| 提交后报失败但实际成功了 | 页面换了，旧的 frame 句柄失效，取值一直是 null |
| 弹窗挡住所有操作 | 新手引导 / 二次确认框没人点 |

## 输出要求
- 每次操作记一行日志：动作、目标文字、坐标、结果。出问题时靠这行日志定位，不靠回放。
- 失败的截图比失败的异常有用。
- 别用固定 `sleep` 当等待；轮询"条件成立"并设上限。

## 用 browser_use 自证（做完 UI 活必须走一遍）

`browser_use` 现在能断言了，不用靠"点一下没报错"猜：

| 动作 | 干嘛 | 例子 |
|---|---|---|
| `eval` | 跑 JS 取返回值 | `expr=document.querySelectorAll('.row').length` |
| `wait` | 等条件成立 | `expr=!!document.querySelector('#done') timeout=10` |
| `assert` | 一次跑一组断言 | `checks=[{"name":"多了一行","expr":"document.querySelectorAll('.row').length","expect":4}]` |
| `console` | 收页面报错/未捕获异常 | 每次 eval 完顺手看一眼 |
| `exists` | 元素在不在、可不可见、什么字 | `selector=.mdl-mask` |
| `click` + `wait` | 点完直接等结果，不 sleep | `selector=#go wait=!!document.querySelector('#out')` |

标准收尾四步：**真实 click → assert 关键状态 → eval 取业务数字 → console 必须空**。
`assert` 里带 `expect` 的断言取到值就定论，不会空等到超时；不带 `expect` 的会一直等它变真。

## 坑：eval 返回空不代表成功

页面里的 Promise reject 现在会直接把错误抛回来（`Error: xxx`），看到就改，别当"没返回值"。
如果真拿到 `null`，再 `action=console` 复核 —— 有些错误只在控制台里。
