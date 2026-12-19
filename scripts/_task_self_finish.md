宿主重启了（我修了一个系统 bug：`http_request` 访问 127.0.0.1 时走了系统代理，被拦成 502 upstream connect failed）。现在本机地址直连，不要再被那个 502 骗。

已知情况，直接采信，不用重新查：
- `workspace/omnios/self/selfdata.py` 写好了（223 行），`workspace/omnios/serve.py` 加了 `/api/self` 和 `/api/self/persona` 两个路由，都编译通过。
- 我刚用 curl 验过 `GET http://127.0.0.1:8780/api/self`，返回：
  `{name, persona:"", tone:"", values:"", mood:"专注", energy:82, doing:"...", face:"focus", pose:"upright", pos:[0,1.0], heading:0, ok:true, robot_available:true}`
  —— 接口这条已经成了，包括从 8770 拿到真实位置。

接下来只做这几件事，不要再回头读大文件：

1. **修一个笔误**：`selfdata.py` 末尾 `if __name__ == "==":` 应为 `if __name__ == "__main__":`。

2. **`persona` 现在是空的**。你在 selfdata.py 里写了 `fill_defaults_if_empty()`，但要确认它真的被调用：
   `/api/self` 第一次被访问时，如果 soul_id 三列全空，就填上默认的 honest。填完再返回。

3. **写 `workspace/omnios/self/avatar.js`**（这是唯一还缺的大件）：
   - canvas 画 2D 小人：头、躯干、双臂、双腿、朝向指示
   - 站在俯视场景里（地面 + 网格 + 3 个障碍，位置和 `robot/sim.py` 的 OBSTACLES 一致：(0,3,0.5)、(1.5,2.0,0.4)、(-3.0,2.5,0.7)）
   - 按 `face` 画脸（focus/happy/tired/confused/calm/neutral 六种）
   - 按 `pose` 改姿态（upright/leaning/hunched/crouch）
   - 头顶气泡显示 `doing`（超过 18 字截断）
   - **把当前 face / pose 写到 canvas 元素的 `data-face` / `data-pose` 属性上** —— 这是验收断言用的，必须写
   - 每 3 秒轮询一次 `/api/self` 刷新

4. **接进桌面**：`workspace/omnios/desktop/js/apps/` 下加一个应用，用 `OS.register('self', {...})`，图标文字「我」。
   参考同目录 `misc.js` 里现成的 `OS.register` 写法（照抄结构，别自己发明）。

5. **自测**：写 `workspace/omnios/self/self_test.py`，跑完打印三条证据：
   - 改 mood → face 变（贴两个值）
   - energy 设 10 → pose 是 hunched 或 crouch
   - 切 preset → `soul.brief()` 里「你的性格：」那行换了内容

6. **最后贴出**：切人设前后 `soul.brief()` 里那一行的实际文字。

不要改动 `app/` 下的任何文件，也不要动 `robot/`。
