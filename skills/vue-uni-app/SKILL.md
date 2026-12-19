---
name: uni-app / Vue 前端规范
description: 写或审 uni-app、Vue3、小程序页面时按此清单走；覆盖生命周期陷阱、条件编译、rpx、列表性能与多端差异。
tags: vue, uni-app, frontend, mini-program, cross-platform
category: engineering
triggers: uni-app,uniapp,vue,小程序,页面,v-if,onShow,pages.json,rpx,跨端,h5,打包,vue3
---

# uni-app / Vue 前端规范

uni-app 的坑大多不在语法，在「你以为它在跑浏览器，其实它在跑小程序的逻辑层」。

## 一、生命周期（最容易出事）
- `onLoad` 只在**页面创建**时跑一次；`onShow` 每次显形都跑。
- **tabBar 切页不触发 `onUnload`**，只触发 `onHide`/`onShow`。所以定时器、监听、socket 要在 `onHide` 里清，在 `onShow` 里重建。
- 组件里的 `onMounted`/`onUnmounted` 在页面被 tab 切走时**不会触发**。
- 需要「回到页面就刷新」的，一律放 `onShow`，不要放 `onLoad`。
- App 端 `onBackPress` 能拦返回；小程序端拦不住，别设计依赖它的流程。

## 二、响应式
- `ref` 用于基本类型和整体替换；`reactive` 用于对象但**不能整体重新赋值**（会丢响应）。
- `computed` 里只做计算，不发请求、不改状态——它会被重复触发。
- `watch` 的异步任务要在 `onUnmounted`/`onHide` 里取消（`AbortController` 或标志位），否则切页后回来 setData 到已销毁的页面。
- 不要用 `$forceUpdate` 掩盖"数据没触发更新"的真实原因。

## 三、模板
- `v-if` 和 `v-for` 不要同层（Vue3 里 v-if 优先级更高，会拿不到 item）。
- 列表必须给稳定 `key`，用 id 不用 index。
- 小程序端**没有 DOM**：不要用 `document`、`window`、`querySelector`。要节点信息用 `uni.createSelectorQuery()`。
- 长列表用 `scroll-view` + 分页/虚拟列表，不要一次渲染 500 条。
- 图片统一加 `mode` 和固定宽高，避免布局抖动。

## 四、样式
- 尺寸用 `rpx`（750 设计稿直接抄数值）；字体用 `px` 更稳。
- 需要穿透组件样式的用 `:deep()`，不要 `!important` 堆。
- 小程序不支持部分选择器（通配、属性选择器受限），写完真机看一眼。
- 条件编译处理多端差异：
  ```
  /* #ifdef APP-PLUS */ … /* #endif */
  /* #ifndef H5 */ … /* #endif */
  ```

## 五、跨端差异速查
| 事项 | H5 | 小程序 | App |
|---|---|---|---|
| DOM 操作 | 可以 | 不行 | 不行 |
| 本地存储 | localStorage | uni.setStorage | 同小程序 |
| 文件选择 | input file | uni.chooseFile/chooseImage | plus API |
| 外链跳转 | location | 需业务域名白名单 | plus.runtime.openURL |
| 长按/右键 | 可以 | 受限 | 可以 |

## 六、交付前
- `pages.json` 里新增页面**必须注册**，否则跳转静默失败。
- 打包后核对产物：解包 asar 或看 `dist/` 里目标文件在不在，别只看源码改对了。
- 改完至少要跑一次真实点击路径（不是只看编译通过）。
- 涉及后端/发布流程的，同步检查 `build-project` 的验收清单。
