---
name: 技能匹配
description: 接到任务先判断该用哪个技能，再执行。
tags: skills, routing
category: meta
triggers: 有没有技能,怎么干,该用什么,方法,有没有现成
---

# 技能匹配

## 步骤
1. 提取任务关键词与领域（编码 / 设计 / 写作 / 数据 / 逆向 / 自动化）
2. 在技能库中匹配 1–2 个最相关的
3. 读取技能正文，按其流程执行
4. 若没有匹配技能，按通用最佳实践，并考虑沉淀为新技能

## 判断表
- 要写代码 / 改 bug → karpathy-guidelines, tdd, code-review
- 需求不清 → grill-me, spec-kit
- 要做界面 → ui-ux-pro-max, diagram-design
- 要查资料 → web-research
- 要操作网页/电脑 → browser-automation, agent-s-computer-use
- 要分析数据 → data-analysis
- 要沉淀经验 → hindsight-memory, self-improving

## 规则
- 不要同时加载一堆技能，2 个足够
- 技能冲突时，以用户显式要求为准
