---
name: RTK 省 Token
description: 把终端输出在送进模型之前压一遍，去掉进度条/空行/重复，省掉约八成上下文 token。
tags: token, shell, context, efficiency, rtk
category: meta
triggers: 省token,上下文太大,输出太长,rtk,压缩输出,日志太多
---

# RTK 省 Token

一次装包、一次构建、一次测试，终端能吐几百行，模型真正需要的往往只有三行。把剩下的塞进上下文，既费钱又把关键信息埋了。

## 原则：过滤要在「命令后面」做，不是在提示词里求模型忽略

`请忽略无关输出` 这种话没用 —— token 已经付过了。要在**管道里**就把噪音切掉。

## 常用过滤（照抄即可）

```bash
# 只看错误与失败，去掉一切进度条
cmd 2>&1 | grep -iE "error|failed|exception|traceback|✗|✘" | head -40

# 构建：只留最后的摘要
npm run build 2>&1 | tail -30

# 装包：只留 added/changed 和 ERR
npm i 2>&1 | grep -E "added|changed|ERR!|error" | head -20

# 测试：先要计数，再要失败详情
pytest -q 2>&1 | tail -25

# 大文件里找线索：命中行 + 行号，不要整段
grep -n "关键词" file.log | head -50

# 去重（重复的堆栈只留一份）
sort -u | head -60
```

## 判断标准
- 看不到「成功还是失败」→ 过滤过头了，把摘要行加回来
- 一次输出超过 150 行还在往上下文里塞 → 没过滤，重来
- 报错被截掉了中间那段 → 改成 `grep -A5 -B5` 只截关键词周围

## 硬规矩
- 长输出先落盘再看片段：`cmd > out.log 2>&1`，然后 `tail` / `grep` 读
- 同一个命令不要在会话里跑三次以上；第三次就该换检查方式（读日志文件、读状态文件）
- 汇报时贴**原文关键行**（带错误码/行号），不要转述成「报了个错」
