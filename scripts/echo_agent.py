# -*- coding: utf-8 -*-
"""验收用的假「命令行智能体」：把收到的任务原样打出来。

故意做得很笨 —— 验收要看的是「任务有没有被塞进命令行」，不是它多聪明。
"""
import sys

task = " ".join(sys.argv[1:])
print("cli: " + task)
