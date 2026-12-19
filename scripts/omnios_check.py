import sys
import time

sys.path.insert(0, r"C:\Users\Administrator\Desktop\AIselfagent")

from app import dualbrowser as db

r = db.launch("http://127.0.0.1:8780/", show=False)
print("launch ok:", r.get("ok"), "headless:", r.get("headless"))
time.sleep(3)

c = db._cdp()


def js(e):
    return c.js(e)


checks = [
    ("title", "document.title"),
    ("图标数", 'document.querySelectorAll(".icon").length'),
    ("已注册应用", "Object.keys(window.OS?OS.APPS:{}).join(',')"),
    ("任务栏", '!!document.querySelector("#tasks")'),
    ("时钟", 'document.querySelector("#clkTime").textContent'),
    ("日期", 'document.querySelector("#clkDate").textContent'),
    ("开始菜单存在", '!!document.querySelector("#startMenu")'),
    ("AI 面板", '!!document.querySelector("#aiPanel")'),
    ("bindWin 已补", "typeof (window.OS&&OS.bindWin)"),
    ("CSS 生效(背景)", 'getComputedStyle(document.body).backgroundColor'),
]
for label, expr in checks:
    print(f"{label:14s}: {js(expr)}")

# 真开一个窗口，验证 bindWin / openApp 有没有断
print("--- openApp('files') ---")
print(js("(function(){try{var r=OS.openApp('files');return r?('win#'+r.id):'null'}catch(e){return 'ERR '+e.message}})()"))
time.sleep(1)
print("窗口数        :", js('document.querySelectorAll(".win").length'))
print("窗口标题      :", js('(document.querySelector(".win-title")||{}).textContent'))
print("窗口内 body   :", js('(document.querySelector(".win-body")||{}).innerHTML.length'))
print("任务栏任务数  :", js('document.querySelectorAll("#tasks .task").length'))
print("--- openApp('agent') ---")
print(js("(function(){try{var r=OS.openApp('agent');return r?('win#'+r.id):'null'}catch(e){return 'ERR '+e.message}})()"))
time.sleep(2)
print("agent 状态字  :", js('(document.querySelector(".agent-status")||document.querySelector(".win-body")).textContent.slice(0,120)'))

print("--- 截图 ---")
res = db.shot(r"C:\Users\Administrator\Desktop\AIselfagent\logs\omnios_desktop.jpg")
print({k: v for k, v in res.items() if k != "data"})
