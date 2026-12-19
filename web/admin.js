/* 管理台前端：没有框架，所有状态就这几行。
   鉴权只靠 HttpOnly cookie，页面里拿不到 token —— XSS 也偷不走会话。 */
(function () {
  const $ = (s) => document.querySelector(s);
  const el = (tag, cls, txt) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (txt !== undefined) n.textContent = txt;
    return n;
  };

  let me = null;
  let skills = [];
  let editing = null;

  // ---------------------------------------------------------------- 通信
  async function api(path, opt) {
    opt = opt || {};
    const init = {
      method: opt.method || "GET",
      credentials: "same-origin",
      headers: { "X-Admin": "1" },
    };
    if (opt.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opt.body);
    }
    let res, data;
    try {
      res = await fetch(path, init);
      data = await res.json().catch(() => ({}));
    } catch (e) {
      return { ok: false, status: 0, data: { error: "网络断了：" + e.message } };
    }
    if (res.status === 401) showGate("login");
    if (res.status === 428) showGate("pw");
    return { ok: res.ok, status: res.status, data: data };
  }

  function toast(msg, bad) {
    const t = $("#toast");
    t.textContent = msg;
    t.className = "on" + (bad ? " bad" : "");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { t.className = ""; }, 3200);
  }

  const fmtBytes = (n) => {
    n = Number(n || 0);
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1073741824).toFixed(2) + " GB";
  };
  const fmtDur = (s) => {
    s = Math.max(0, Number(s || 0));
    if (s < 60) return Math.round(s) + " 秒";
    if (s < 3600) return Math.round(s / 60) + " 分钟";
    if (s < 86400) return (s / 3600).toFixed(1) + " 小时";
    return (s / 86400).toFixed(1) + " 天";
  };
  const fmtTime = (t) => {
    if (!t) return "—";
    const d = new Date((Number(t) || 0) * 1000);
    const p = (x) => String(x).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };

  // ---------------------------------------------------------------- 门
  function showGate(which) {
    $("#gate").classList.remove("hidden");
    $("#shell").classList.add("hidden");
    $("#loginForm").classList.toggle("hidden", which !== "login");
    $("#pwForm").classList.toggle("hidden", which !== "pw");
    if (which === "pw") {
      $("#gateTitle").textContent = "先改密码";
      $("#gateSub").textContent = "内置密码只能进一次门";
      $("#pwOld").value = $("#lgPass").value || "";
    } else {
      $("#gateTitle").textContent = "管理台";
      $("#gateSub").textContent = "AIselfagent · 技能市场与运行状态";
    }
    $("#lgErr").textContent = "";
    $("#pwErr").textContent = "";
  }

  function showShell() {
    $("#gate").classList.add("hidden");
    $("#shell").classList.remove("hidden");
    $("#whoami").textContent = (me && me.user) || "highzo";
    loadAll();
  }

  // ---------------------------------------------------------------- 登录
  $("#loginForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("#lgBtn");
    btn.disabled = true;
    btn.textContent = "在进…";
    const r = await api("/api/admin/login", {
      method: "POST",
      body: { user: $("#lgUser").value.trim(), password: $("#lgPass").value },
    });
    btn.disabled = false;
    btn.textContent = "进后台";
    if (!r.ok) {
      $("#lgErr").textContent = r.data.error || ("进不去（" + r.status + "）");
      return;
    }
    me = r.data;
    $("#lgPass").value = "";
    if (r.data.must_change) showGate("pw");
    else showShell();
  });

  async function changePassword(oldPw, newPw, newPw2, errBox, btn, doneText) {
    if (newPw !== newPw2) {
      errBox.textContent = "两次输入的新密码不一样。";
      return false;
    }
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "在改…";
    const r = await api("/api/admin/password", {
      method: "POST",
      body: { old: oldPw, new: newPw },
    });
    btn.disabled = false;
    btn.textContent = doneText || label;
    if (!r.ok) {
      errBox.textContent = r.data.error || "改不了，再试一次。";
      return false;
    }
    me = { user: r.data.user, must_change: false };
    errBox.textContent = "";
    toast("密码改好了，其它设备上的登录已失效");
    return true;
  }

  $("#pwForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const ok = await changePassword($("#pwOld").value, $("#pwNew").value,
      $("#pwNew2").value, $("#pwErr"), $("#pwBtn"), "改密码并进入");
    if (ok) {
      $("#pwNew").value = "";
      $("#pwNew2").value = "";
      showShell();
    }
  });

  $("#btnOut").addEventListener("click", async () => {
    await api("/api/admin/logout", { method: "POST" });
    me = null;
    showGate("login");
  });

  // ---------------------------------------------------------------- 改密弹层
  const openPw = () => { $("#pwMask").classList.remove("hidden"); $("#mOld").focus(); };
  const closePw = () => {
    $("#pwMask").classList.add("hidden");
    $("#mOld").value = $("#mNew").value = $("#mNew2").value = "";
    $("#mErr").textContent = "";
  };
  $("#btnPw").addEventListener("click", openPw);
  $("#mCancel").addEventListener("click", closePw);
  $("#mSave").addEventListener("click", async () => {
    const ok = await changePassword($("#mOld").value, $("#mNew").value,
      $("#mNew2").value, $("#mErr"), $("#mSave"), "保存");
    if (ok) closePw();
  });
  $("#pwMask").addEventListener("click", (e) => { if (e.target.id === "pwMask") closePw(); });

  // ---------------------------------------------------------------- 概况
  async function loadOverview() {
    const r = await api("/api/admin/overview");
    if (!r.ok) return;
    const d = r.data;
    const s = d.skills || {};
    $("#ovTime").textContent = d.server_time || "";
    const kpis = [
      ["技能", s.skills || 0, "条在架"],
      ["点赞", s.likes || 0, "累计"],
      ["安装", s.uses || 0, "次数"],
      ["本周新增", s.new_week || 0, "条"],
      ["运行", fmtDur(d.uptime), "本次进程"],
    ];
    const box = $("#kpis");
    box.innerHTML = "";
    kpis.forEach(([k, v, sub]) => {
      const c = el("div", "kpi");
      c.appendChild(el("span", "", k));
      c.appendChild(el("b", "", String(v)));
      c.appendChild(el("small", "", sub));
      box.appendChild(c);
    });

    const kv = (host, pairs) => {
      host.innerHTML = "";
      pairs.forEach(([k, v]) => {
        host.appendChild(el("dt", "", k));
        host.appendChild(el("dd", "", v));
      });
    };
    kv($("#ovMachine"), [
      ["版本", d.version],
      ["运行时长", fmtDur(d.uptime)],
      ["数据库", fmtBytes(d.db && d.db.size)],
      ["data 目录", fmtBytes(d.data_size)],
      ["磁盘剩余", d.disk && d.disk.free !== undefined
        ? fmtBytes(d.disk.free) + " / 已用 " + d.disk.used_pct + "%" : "—"],
      ["后台会话", (d.sessions || 0) + " 个"],
    ]);
    const p = d.providers || {};
    $("#ovModelNote").textContent = p.cooling && p.cooling.length ? "有家在冷却" : "都正常";
    const act = p.active || {};
    const pairs = [
      ["当前默认", (act.id || "—") + (act.model ? " · " + act.model : "")],
      ["配了 key 的家", (p.with_key || 0) + " / " + (p.total || 0)],
      ["正在冷却", (p.cooling || []).length ? String(p.cooling.length) : "0"],
    ];
    (p.cooling || []).forEach((c) => {
      pairs.push([c.name || "?", (c.reason || "限流") + "，还剩 " + fmtDur(c.left)]);
    });
    kv($("#ovModel"), pairs);
  }

  // ---------------------------------------------------------------- 技能表
  function skillRow(it) {
    const tr = el("tr");
    if (it.hidden) tr.className = "off";

    const td1 = el("td");
    td1.appendChild(el("div", "name", it.name));
    td1.appendChild(el("div", "mut", it.summary));
    const repo = el("div", "repo");
    repo.textContent = it.repo;
    td1.appendChild(repo);
    if (it.author) td1.appendChild(el("div", "mut", "作者 " + it.author));
    tr.appendChild(td1);

    const num = (v) => {
      const td = el("td", "num");
      td.textContent = String(v == null ? 0 : v);
      return td;
    };
    tr.appendChild(num(it.likes));
    tr.appendChild(num(it.uses));
    tr.appendChild(num(it.users));
    tr.appendChild(num(it.views));

    const tdSt = el("td");
    const b = el("span", "badge" + (it.hidden ? " off2" : ""), it.hidden ? "已下架" : "在架");
    tdSt.appendChild(b);
    const h = el("div", "mut", it.host || "");
    tdSt.appendChild(h);
    tr.appendChild(tdSt);

    const tdAct = el("td");
    const acts = el("div", "acts");
    const mk = (label, cls, fn) => {
      const btn = el("button", "btn sm " + (cls || ""), label);
      btn.addEventListener("click", fn);
      acts.appendChild(btn);
    };
    mk("编辑", "", () => openEdit(it));
    mk(it.hidden ? "上架" : "下架", "", () => act(it, it.hidden ? "show" : "hide"));
    mk("清零", "", () => {
      if (confirm(`把「${it.name}」的赞、安装、人数、浏览全部归零？\n用于刷量。作者仓库不受影响。`))
        act(it, "reset");
    });
    mk("删除", "danger", () => {
      if (confirm(`彻底删掉「${it.name}」？\n只删我们这条登记，作者仓库不动。删了不能恢复。`))
        act(it, "delete");
    });
    tdAct.appendChild(acts);
    tr.appendChild(tdAct);
    return tr;
  }

  async function loadSkills() {
    const q = encodeURIComponent($("#q").value.trim());
    const r = await api("/api/admin/skills?limit=200&q=" + q);
    if (!r.ok) return;
    skills = r.data.items || [];
    const body = $("#skillRows");
    body.innerHTML = "";
    skills.forEach((it) => body.appendChild(skillRow(it)));
    $("#skillCount").textContent = "共 " + (r.data.total || 0) + " 条";
    $("#skillEmpty").classList.toggle("hidden", skills.length > 0);
  }

  async function act(it, action) {
    const r = await api("/api/admin/skill", {
      method: "POST",
      body: { id: it.id, action: action },
    });
    if (!r.ok) return toast(r.data.error || "没成功", true);
    const words = { hide: "已下架", show: "已上架", delete: "已删除",
      reset: "计数已清零", update: "已保存" };
    toast(words[action] || "好了");
    loadSkills();
    loadOverview();
  }

  // ---------------------------------------------------------------- 编辑
  function openEdit(it) {
    editing = it;
    $("#edName").value = it.name || "";
    $("#edSummary").value = it.summary || "";
    $("#edTags").value = (it.tag_list || []).join(", ");
    $("#edHomepage").value = it.homepage || "";
    $("#edErr").textContent = "";
    $("#edMask").classList.remove("hidden");
    $("#edName").focus();
  }
  const closeEdit = () => { $("#edMask").classList.add("hidden"); editing = null; };
  $("#edCancel").addEventListener("click", closeEdit);
  $("#edMask").addEventListener("click", (e) => { if (e.target.id === "edMask") closeEdit(); });
  $("#edSave").addEventListener("click", async () => {
    if (!editing) return;
    const fields = {
      name: $("#edName").value.trim(),
      summary: $("#edSummary").value.trim(),
      tags: $("#edTags").value.trim(),
      homepage: $("#edHomepage").value.trim(),
    };
    const r = await api("/api/admin/skill", {
      method: "POST",
      body: { id: editing.id, action: "update", fields: fields },
    });
    if (!r.ok) {
      $("#edErr").textContent = r.data.error || "存不了";
      return;
    }
    toast("已保存");
    closeEdit();
    loadSkills();
  });

  // ---------------------------------------------------------------- 流水
  const KIND = { submit: "提交", like: "点赞", use: "安装", view: "浏览",
    reset: "清零", login: "登录" };

  async function loadEvents() {
    const r = await api("/api/admin/events?limit=100");
    if (!r.ok) return;
    const body = $("#evRows");
    body.innerHTML = "";
    const byId = {};
    skills.forEach((s) => { byId[s.id] = s.name; });
    (r.data.items || []).forEach((e) => {
      const tr = el("tr");
      tr.appendChild(el("td", "mut", fmtTime(e.at)));
      const td = el("td");
      td.appendChild(el("span", "badge", KIND[e.kind] || e.kind));
      tr.appendChild(td);
      const name = byId[e.skill_id] || e.skill_id || "—";
      tr.appendChild(el("td", "", name));
      tr.appendChild(el("td", "mono", e.ip || "—"));
      body.appendChild(tr);
    });
    if (!(r.data.items || []).length) {
      body.innerHTML = '<tr><td colspan="4" class="empty">还没有记录。</td></tr>';
    }
  }

  async function loadAudit() {
    const r = await api("/api/admin/audit?limit=60");
    if (!r.ok) return;
    const body = $("#auRows");
    body.innerHTML = "";
    const items = r.data.items || [];
    items.forEach((a) => {
      const tr = el("tr");
      tr.appendChild(el("td", "mut", fmtTime(a.at)));
      tr.appendChild(el("td", "mono", a.action || ""));
      tr.appendChild(el("td", "mut", a.detail || ""));
      tr.appendChild(el("td", "mono", a.ip || "—"));
      body.appendChild(tr);
    });
    if (!items.length) body.innerHTML = '<tr><td colspan="4" class="empty">还没有操作。</td></tr>';
  }

  // ---------------------------------------------------------------- tab / 事件
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.remove("on"));
      t.classList.add("on");
      ["skills", "events", "audit"].forEach((k) => {
        $("#tab-" + k).classList.toggle("hidden", k !== t.dataset.tab);
      });
      if (t.dataset.tab === "events") { loadSkills().then(loadEvents); }
      if (t.dataset.tab === "audit") loadAudit();
    });
  });

  let qTimer = null;
  $("#q").addEventListener("input", () => {
    clearTimeout(qTimer);
    qTimer = setTimeout(loadSkills, 260);
  });
  $("#btnReload").addEventListener("click", loadSkills);
  $("#btnEvReload").addEventListener("click", loadEvents);
  $("#btnAuReload").addEventListener("click", loadAudit);

  function loadAll() {
    loadOverview();
    loadSkills();
  }

  // ---------------------------------------------------------------- 启动
  (async function boot() {
    const r = await api("/api/admin/me");
    if (!r.ok) { showGate("login"); return; }
    me = r.data;
    if (r.data.must_change) showGate("pw");
    else showShell();
  })();
})();
