---
name: 配 Matt Pocock 工作流
description: 一次性把 Matt Pocock 那套 TypeScript 工作法配成技能：类型优先、小步提交、测试先行、错误不吞。
tags: typescript, workflow, setup, matt-pocock, ts
category: engineering
triggers: matt pocock,ts工作流,typescript规范,类型体操,配置技能,setup skills
---

# 配 Matt Pocock 工作流

Matt Pocock 的核心不是某个工具，是四条被反复验证的习惯。装环境是次要的，先让这四条进到每次写 TS 的默认动作里。

## 四条习惯（照做，不是照抄口号）

1. **类型先写，实现后补**
   先写 `type` / `interface` / 函数签名，让编辑器先把错标出来，再填实现。实现写完类型还在报错，就是实现错了。

2. **类型里不留 `any`**
   真不知道就写 `unknown` + 收窄。`any` 会把后面所有检查关掉，等于把 TypeScript 降级成 JS。

3. **小步提交，一步一个能过的状态**
   每步都要能 `tsc --noEmit` 通过、能跑。攒一大坨再提交，出错时定位成本翻十倍。

4. **错误不吞**
   `catch` 里要么处理、要么加信息往上抛，不许 `catch {}`。空 catch 是把 bug 埋进地里。

## 环境（按需，缺什么装什么）

```
npm i -D typescript @types/node tsx vitest
npx tsc --init   # strict: true, noUncheckedIndexedAccess: true
```

- 校验：`npx tsc --noEmit`
- 跑测试：`npx vitest run`
- 单文件直跑：`npx tsx file.ts`

## 写代码时的自检
- 这个函数的参数能不能只靠类型就看出怎么用？不能就重命名或拆开
- 有没有 `as` 强转在掩盖真实类型？有就改成收窄
- 边界（`undefined` / 空数组 / 空字符串）在类型里体现了吗

## 验收
`tsc --noEmit` 零报错 + 测试通过 + 没有新增 `any` / 空 `catch`。
