---
name: Improve Codebase Architecture
description: 英文名入口，等同「架构体检」：找出结构性隐患并给出按优先级可执行的改造清单。
tags: architecture, refactor, codebase, review, improve
category: engineering
triggers: improve codebase architecture,improve architecture,架构优化,重构建议,代码库体检
---

# Improve Codebase Architecture

这份是英文入口，**正文不重复写**：完整清单与判据在 `skills/architecture-review/SKILL.md`（含 `REFERENCE.md` 的分层检查项）。要做这件事时先读那份，再动手。

## 一句话流程
1. 读目录树 + 入口文件，画出「谁依赖谁」
2. 找三类问题：循环依赖、职责糊成一团的超大文件、以及改一处要动五处的耦合点
3. 每条落到「文件:行 → 会造成什么 → 怎么改 → 改完怎么验」
4. 按「会不会继续恶化」排序，不是按改动大小

## 输出
一份清单，第一条必须是今天就能改完的；不要给「建议重构」这种没有落点的结论。

## 验收
清单里每一条都能被另一个人直接执行，不需要回来问「你指的是哪块」。
