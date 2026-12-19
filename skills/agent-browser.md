---
name: Agent Browser
description: 英文名入口，等同「浏览器自动化」：让智能体自己开网页、点击、填表、上传、截图验证。
tags: browser, agent, automation, cdp, click
category: automation
triggers: agent browser,agent-browser,打开网页点,自动填表,自动登录,截图验证
---

# Agent Browser

英文入口，**完整坑位在**`skills/browser-automation/SKILL.md` 与同目录 `REFERENCE.md`。动手前先读那份。

## 最小可用循环
1. `browser_open` 打开目标地址（前端渲染的页面必须用它，`web_fetch` 拿不到内容）
2. 先等元素出现再点，不要 sleep 固定秒数就点
3. 每步之后截图或读一次 DOM 状态，确认真的变了
4. 关键动作（提交、发布、支付）前停下来核对一遍表单内容

## 常见翻车
- 点到了壳（iframe / shadow DOM）而不是页面里的按钮
- 页面已跳转但还在读旧的 DOM
- 弹窗遮挡导致点击落到遮罩上

## 验收
截图里能看到预期结果（列表多了一条、状态变成已提交），而不是只看代码没报错。
