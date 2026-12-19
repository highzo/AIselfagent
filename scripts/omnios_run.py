import sys
import time

sys.path.insert(0, r"C:\Users\Administrator\Desktop\AIselfagent")

from app import dualbrowser as db

TASK = "用 robot 工具：先 reset，再 walk 2 步，再朝 head_yaw 转 30 度，然后用一句话告诉我现在的位置和眼前最近的东西。"

r = db.launch("http://127.0.0.1:8780/", show=False)
print("launch:", r.get("ok"))
time.sleep(3)
c = db._cdp()


def js(e):
    return c.js(e)


print("开智能体窗口:", js("(function(){var w=OS.openApp('agent');return w?w.id:'null'})()"))
time.sleep(1.5)
print("状态行:", js('document.querySelector(".ag-status").textContent'))

print("派任务:", js("""(function(){
  var ta = document.querySelector('.ag-in');
  ta.value = %r;
  ta.dispatchEvent(new Event('input', {bubbles:true}));
  document.querySelector('.ag-send').click();
  return 'sent';
})()""" % TASK))

# 等出现「完成」行，或日志连续 40 秒不变且已过 60 秒，最长 4 分钟
last, stable = "", 0
for i in range(48):
    time.sleep(5)
    log = js("(document.querySelector('.ag-log')||{}).textContent || ''")
    if log != last:
        stable = 0
        last = log
        print(f"[{5 * (i + 1):3d}s] 尾部：{log[-110:]!r}")
    else:
        stable += 1
    if '· 完成' in log:
        print(f"--- 收到完成标记（{5 * (i + 1)}s）---")
        break
    if (i + 1) * 5 >= 60 and stable >= 8:
        print(f"--- 40s 无新增，认为跑完 ---")
        break

print("\n=== 窗口最终内容 ===")
print(js("(document.querySelector('.ag-log')||{}).textContent"))
print("\n=== 结构化行（工具调用是否渲染出来）===")
print(js("""Array.prototype.map.call(
  document.querySelectorAll('.ag-row'),
  function(r){return r.className.replace('ag-row ','')+' | '+r.textContent.slice(0,70)}
).join('\\n')"""))

res = db.shot(r"C:\Users\Administrator\Desktop\AIselfagent\logs\omnios_agent_run.jpg")
print("\n截图:", {k: v for k, v in res.items() if k != "data"})


def sess():
    return js("(function(){return 'n/a'})()")
