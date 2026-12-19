---
name: Univer 办公套件
description: 用 Univer（开源 Office SDK）做文档/表格/演示/PDF 的网页办公能力，替代自研表格与文档编辑器。
tags: office, univer, spreadsheet, docs, slides, pdf, open-source
category: product
triggers: 表格编辑器,在线文档,office,univer,协同编辑,幻灯片,Excel组件,办公套件
---

# Univer 办公套件

Univer（`github.com/univerjs`）是把 Excel / Word / 幻灯片 / PDF 一起做进网页的开源 SDK。它的价值不是「又一个表格」，是**一套内核同时管四种文档**：同一套单元格模型、公式引擎、协同层，办公场景里最费时间的部分它已经写完了。

## 什么时候用它
- 要做一个能在浏览器里编辑表格/文档的产品，而不是只做展示
- 需要公式、格式刷、合并单元格、冻结窗格这些「表格基础设施」
- 多人在线协同是需求之一（Univer 自己的协同层，不用从零拼 CRDT）
- 团队愿意跑 Node 服务做文档存储

## 不适合
- 只需要「把 xlsx 读出来渲染成静态表」——用 SheetJS 更轻
- 只要导出 PDF —— 那是排版问题，不是办公套件问题
- 单文件离线小工具 —— Univer 的依赖体量不适合塞进一个 HTML

## 起手式

```
npm create univer@latest      # 官方脚手架，选 preset
```

预设三选一：
- `@univerjs/preset-sheets-core` —— 表格
- `@univerjs/preset-docs-core` —— 文档
- `@univerjs/preset-slides-core` —— 幻灯片

最小挂载：

```js
import { createUniver, LocaleType, merge } from '@univerjs/presets'
import { UniverSheetsCorePreset } from '@univerjs/preset-sheets-core'
import coreEnUS from '@univerjs/preset-sheets-core/locales/en-US'

const { univerAPI } = createUniver({
  locale: LocaleType.EN_US,
  locales: { [LocaleType.EN_US]: merge({}, coreEnUS) },
  presets: [UniverSheetsCorePreset({ container: 'app' })],
})
univerAPI.createWorkbook({})
```

## 落地要点
- **容器必须有确定高度**，否则画布是 0 × 0，看起来「什么都没渲染」
- 中文界面要加 `@univerjs/preset-sheets-core/locales/zh-CN`
- 导入导出走 `@univerjs/preset-sheets-core` 的 facade（xlsx），不要自己解 zip
- 协同：官方有 `@univerjs-pro/*` 的协同服务；自建就照它的 snapshot + mutation 协议做

## 验收
浏览器打开能编辑、能保存、刷新后数据还在、导出的 xlsx 用 Excel 打开不报修复。
