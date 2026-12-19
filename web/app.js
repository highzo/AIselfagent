/* AIselfagent — frontend */
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

const state = {
  settings: null, providers: [], skills: [], sessions: [], stats: {},
  hardware: null, trainingEnv: null, currentSession: null,
  mode: "agent", panel: null, poll: null,
  permission: "write", permissionLevels: [],
  workspace: null, docs: null,
  chats: new Map(),     // 会话号 → 这条会话的运行态（自己的对话 DOM、草稿、附件、流）
  running: new Set(),   // 后端正在跑的会话
  draft: null,          // 还没建号的新对话
  chat: null,           // 当前正在看的那条
  scenes: [],           // 任务场景（办公/编程/系统搭建…）
  experts: [],          // 专家库
  scene: null,          // 当前选的场景 id；null = 通用
  groups: [],           // 项目组（多会话圆桌）
  groupChat: null,      // 正在看的群聊 {id,name,members,...}
  i18n: null,           // {code, catalog, locales, source, country}
  soul: null,           // 人格摘要（名字 / 现在的我 / 统计）
  soulData: null,       // 人格面板的完整数据（打开面板时才拉）
  soulPass: sessionStorage.getItem("soulPass") || "",
  soulTab: "who",       // 人格面板当前那一页
};

/* ------------------------------------------------------------------ utils */
function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function el(html) { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; }
function toast(msg, isErr = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast show" + (isErr ? " err" : "");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => (t.className = "toast"), 2600);
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast("已复制"); }
  catch { const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove(); toast("已复制"); }
}
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false && data.error) {
    // 把状态码和整个响应体挂到 error 上：有的拒绝不是"出错"，是"这台机器不该干这事"
    // （比如云端打开分身面板），前端要据此给出不一样的界面，而不是一句红字。
    const err = new Error(data.error || ("HTTP " + res.status));
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

/* --------------------------------------------------------------- i18n */
// 语言从哪来：设置里点过就用它，否则后端按 IP 归属地判，再否则浏览器语言。
// 前端只做两件事：把 data-i18n 的静态文案换掉；把动态文案用 t() 取。
function t(key, fallback = "") {
  const c = (state.i18n && state.i18n.catalog) || {};
  return c[key] || fallback || key;
}
const LANG_SHORT = { "zh-CN": "中", "zh-TW": "繁", en: "EN", ja: "日", ko: "한", es: "ES",
  pt: "PT", fr: "FR", de: "DE", ru: "RU", ar: "AR", vi: "VI" };

function applyI18n() {
  const code = (state.i18n && state.i18n.code) || "zh-CN";
  document.documentElement.lang = code;
  document.documentElement.dir = state.i18n && state.i18n.rtl ? "rtl" : "ltr";
  $$("[data-i18n]").forEach((n) => {
    const v = t(n.dataset.i18n, n.textContent);
    if (v && v !== n.textContent) n.textContent = v;
  });
  $$("[data-i18n-ph]").forEach((n) => {
    const v = t(n.dataset.i18nPh, n.placeholder);
    if (v) n.placeholder = v;
  });
  $$("[data-i18n-title]").forEach((n) => {
    const v = t(n.dataset.i18nTitle, n.title);
    if (v) n.title = v;
  });
  $$("#modeSwitch button").forEach((b) => {
    const key = "mode." + b.dataset.mode;
    b.textContent = t(key, b.textContent);
  });
  if ($("#langCode")) $("#langCode").textContent = LANG_SHORT[code] || code.slice(0, 2).toUpperCase();
  if ($("#skillCount")) $("#skillCount").textContent = t("c.skills", "技能");
  if ($("#sceneChipName") && !state.scene) $("#sceneChipName").textContent = t("scene.none", "通用任务");
  renderPermLabel();
  renderSessions();
  if (state.scenes.length) { renderScenePick(); renderSceneNow(); }
}

async function refreshI18n(force) {
  try {
    const d = await api("/api/i18n" + (force ? "?refresh=1" : ""));
    const changed = !state.i18n || d.code !== state.i18n.code;
    state.i18n = d;
    if (changed) applyI18n();
    if ($("#lmGeo")) renderLangMenu();
  } catch (e) { /* 离线也能用：保留 bootstrap 给的那份 */ }
}

function toggleLangMenu() {
  const m = $("#langMenu");
  if (!m.classList.contains("hidden")) { m.classList.add("hidden"); return; }
  renderLangMenu();
  m.classList.remove("hidden");
}

function renderLangMenu() {
  const d = state.i18n || {};
  const box = $("#langList");
  if (!box) return;
  const geo = $("#lmGeo");
  if (geo) {
    const where = d.country || "";
    const src = d.source === "setting" ? "已手动选定"
      : d.source === "ip" ? `按 IP 判断：${where || "未知"}${d.ip ? " · " + d.ip : ""}`
      : d.source === "browser" ? "按浏览器语言"
      : "默认（没法判断 IP，也没给语言）";
    geo.textContent = src;
  }
  box.innerHTML = "";
  const auto = el(`<div class="lang-row ${d.source !== "setting" ? "on" : ""}" data-code="auto">
      <span class="lr-n">自动</span><span class="lr-s">跟着 IP / 浏览器走</span>
      <span class="lr-c">${d.source === "setting" ? "" : "✓"}</span></div>`);
  box.appendChild(auto);
  for (const l of d.locales || []) {
    const row = el(`<div class="lang-row ${d.code === l.code && d.source === "setting" ? "on" : ""}" data-code="${l.code}">
        <span class="lr-n">${esc(l.native)}</span><span class="lr-s">${esc(l.en)}</span>
        <span class="lr-c">${d.source === "setting" && d.code === l.code ? "✓" : ""}</span></div>`);
    box.appendChild(row);
  }
  box.onclick = async (e) => {
    const row = e.target.closest(".lang-row");
    if (!row) return;
    try {
      const r = await api("/api/i18n/set", { method: "POST", body: { lang: row.dataset.code } });
      state.i18n = r;
      state.settings.lang = row.dataset.code;
      applyI18n();
      renderLangMenu();
      toast(r.code === "zh-CN" ? "已切换为简体中文" : "Language: " + (r.native || r.code));
    } catch (err) { toast(err.message, true); }
  };
}

/* ------------------------------------------------------------ 现在的我 */
async function refreshBody() {
  try {
    const d = await api("/api/embody");
    const b = d.body || {};
    if ($("#bodyDoing")) {
      $("#bodyDoing").textContent = b.working ? b.doing : t("soul.idle", "待命");
      $("#bodyMood").textContent = b.mood ? `${b.mood} · ${b.energy}` : "";
      $("#bodyDot").className = "bl-dot " + (b.working ? "on" : b.energy < 35 ? "low" : "");
      $("#bodyLine").title = `${b.where || ""} · ${b.doing || ""} · ${b.mood || ""} · ${b.energy || 0}/100`;
    }
  } catch (e) { /* 服务没起来就算了，别在侧栏弹错 */ }
}


/* --------------------------------------------------------------- markdown */
function inline(s) {
  s = esc(s);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m0, alt, url) =>
    /\.(mp4|webm|mov)(\?|#|$)/i.test(url)
      ? `<video class="gen-video" src="${url}" controls playsinline preload="metadata"></video>`
      : `<img class="gen-img" src="${url}" alt="${alt}" loading="lazy" referrerpolicy="no-referrer">`);
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return s;
}
function renderTextBlock(src) {
  const lines = src.split("\n");
  let html = "", i = 0;
  const isBlockStart = (l) => /^(#{1,3}\s|>\s?|\s*[-*+]\s|\s*\d+[.)]\s|---\s*$)/.test(l);
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*$/.test(line)) { i++; continue; }
    let m;
    if ((m = line.match(/^(#{1,3})\s+(.*)$/))) { html += `<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`; i++; continue; }
    if (/^(---|\*\*\*)\s*$/.test(line)) { html += "<hr>"; i++; continue; }
    if (/^>\s?/.test(line)) {
      const buf = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) { buf.push(lines[i].replace(/^>\s?/, "")); i++; }
      html += `<blockquote>${inline(buf.join(" "))}</blockquote>`; continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*[-*+]\s+/, "")); i++; }
      html += `<ul>${items.map((x) => `<li>${inline(x)}</li>`).join("")}</ul>`; continue;
    }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*\d+[.)]\s+/, "")); i++; }
      html += `<ol>${items.map((x) => `<li>${inline(x)}</li>`).join("")}</ol>`; continue;
    }
    const buf = [];
    while (i < lines.length && !/^\s*$/.test(lines[i]) && !isBlockStart(lines[i])) { buf.push(lines[i]); i++; }
    html += `<p>${inline(buf.join("<br>"))}</p>`;
  }
  return html;
}
function renderMarkdown(text) {
  const parts = [];
  const re = /```([a-zA-Z0-9_+\-]*)\n?([\s\S]*?)```/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push({ t: "text", v: text.slice(last, m.index) });
    parts.push({ t: "code", v: m[2].replace(/\n$/, "") });
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push({ t: "text", v: text.slice(last) });
  return parts.map((p) =>
    p.t === "code"
      ? `<pre><button class="copy" data-code="${encodeURIComponent(p.v)}">复制</button><code>${esc(p.v)}</code></pre>`
      : renderTextBlock(p.v)
  ).join("");
}

/* ------------------------------------------------------------------- boot */
async function init() {
  bindStatic();
  bindBrowser();
  bindFilePanel();
  try {
    const b = await api("/api/bootstrap");
    applyBootstrap(b);
  } catch (e) {
    toast("无法连接本地服务：" + e.message, true);
    return;
  }
  applyI18n();
  renderModelPicker();
  // 支持 /?scene=coding 直接带着场景打开（收藏成书签就等于「一键进入某个工作台」）
  const qScene = new URLSearchParams(location.search).get("scene");
  if (qScene && state.scenes.some((s) => s.id === qScene)) state.scene = qScene;
  renderScenePick();
  renderGroups();
  ensureChat();
  const qGroup = new URLSearchParams(location.search).get("group");
  if (qGroup && state.groups.some((g) => g.id === qGroup)) openGroup(qGroup);
  // /?panel=soul 直接打开某一页（收藏起来等于「一键进人格」）
  const qPanel = new URLSearchParams(location.search).get("panel");
  if (qPanel && PANEL_META[qPanel]) setTimeout(() => openPanel(qPanel, true), 80);
  renderSessions();
  updateSkillChip();
  if (!state.providers.some((p) => p.configured)) {
    $("#welcomeNote").textContent = t("welcome.note");
  }
  // 首屏不等网络（bootstrap 只读缓存）。这里补一次真实的 IP 解析：
  // 如果按 IP 该换语言，用户会看到界面在一秒内切过去，而不是白等三秒。
  refreshI18n();
  refreshBody();
  setInterval(refreshBody, 20000);
}

function applyBootstrap(b) {
  state.settings = b.settings;
  state.providers = b.providers;
  state.skills = b.skills;
  state.sessions = b.sessions || [];
  state.scenes = b.scenes || [];
  state.experts = b.experts || [];
  state.groups = b.groups || [];
  state.stats = b.stats || {};
  state.hardware = b.hardware;
  state.trainingEnv = b.training_env;
  state.workspace = b.workspace || { path: b.settings.workspace_root, recent: [] };
  state.permission = (b.permission && b.permission.current) || b.settings.permission || "write";
  state.permissionLevels = (b.permission && b.permission.levels) || [];
  state.docs = b.docs || null;
  state.mode = b.settings.mode || "agent";
  state.i18n = b.i18n || null;
  state.soul = b.soul || null;
  $$("#modeSwitch button").forEach((x) => x.classList.toggle("active", x.dataset.mode === state.mode));
  renderStats();
  renderWorkspaceLabel();
  renderPermLabel();
  applyBrand();
  applyI18n();
}

function renderStats() {
  const s = state.stats || {};
  $("#miniStats").innerHTML = `<span>对话 ${s.sessions ?? 0}</span><span>消息 ${s.messages ?? 0}</span><span>记忆 ${s.notes ?? 0}</span>`;
}

function bindStatic() {
  $("#newChat").onclick = newChat;
  $("#newGroup").onclick = openGroupModal;
  $("#sceneChip").onclick = (e) => { e.stopPropagation(); openSceneMenu(); };
  $("#sendBtn").onclick = onSend;
  $("#stopBtn").onclick = () => { const c = state.chat; if (c) stopChat(c); };
  // 技能库是「逛」的地方：一万多条要分类、要翻页、要看谁是谁。
  // 塞进右侧浮层里只能看两三行，所以它单独整页打开。
  $("#skillQuick").onclick = () => openSkillsPage();
  $("#panelClose").onclick = closePanel;
  $("#panelMask").onclick = (e) => { if (e.target.id === "panelMask") closePanel(); };
  $("#modalMask").onclick = (e) => { if (e.target.id === "modalMask") $("#modalMask").classList.add("hidden"); };
  $("#toggleSidebar").onclick = () => $("#sidebar").classList.toggle("open");
  $$("#suggests button").forEach((b) => (b.onclick = () => { $("#input").value = b.dataset.prompt; autoResize(); send(); }));
  $$(".nav-item").forEach((b) => (b.onclick = () => {
    if (b.dataset.panel === "skills") return openSkillsPage();
    openPanel(b.dataset.panel);
  }));
  $$("#modeSwitch button").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
  $("#btnAttach").onclick = () => $("#fileInput").click();
  $("#fileInput").onchange = (e) => { handleFiles(e.target.files); e.target.value = ""; };
  $("#btnShot").onclick = startShot;
  bindPasteImage();
  $("#btnWorkspace").onclick = openWorkspaceModal;
  $("#btnPerm").onclick = (e) => { e.stopPropagation(); togglePermMenu(); };
  $("#permMenu").onclick = (e) => e.stopPropagation();
  bindDropZone();
  document.addEventListener("click", () => { $("#permMenu").classList.add("hidden"); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { $("#permMenu").classList.add("hidden"); }
  });
  $("#modelChip").onclick = (e) => {
    e.stopPropagation();
    if ($("#modelMenu").classList.contains("hidden")) openModelMenu(); else closeModelMenu();
  };
  $("#modelMenu").onclick = (e) => e.stopPropagation();
  $("#modelSearch").oninput = (e) => renderModelList(e.target.value);
  $("#modelSearch").onkeydown = (e) => {
    if (e.key === "Escape") { closeModelMenu(); $("#input").focus(); }
    if (e.key === "Enter") {
      e.preventDefault();
      const first = $("#modelList .mm-item");
      if (first) first.click();
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      const first = $("#modelList .mm-item");
      if (first) { first.focus(); }
    }
  };
  $("#modelList").onkeydown = (e) => {
    const items = $$("#modelList .mm-item");
    const i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown" && i > -1 && items[i + 1]) { e.preventDefault(); items[i + 1].focus(); }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      if (i <= 0) $("#modelSearch").focus(); else items[i - 1].focus();
    }
    if (e.key === "Escape") { closeModelMenu(); $("#input").focus(); }
  };
  $("#mmManage").onclick = () => { closeModelMenu(); openPanel("models", true); };
  $("#mmRefresh").onclick = async (e) => {
    e.stopPropagation();
    const pid = state.settings.active_provider;
    if (!pid) { toast("还没有选择模型"); return; }
    const btn = $("#mmRefresh");
    btn.disabled = true; btn.textContent = "刷新中…";
    try { await refreshProviderModels(pid); }
    catch (err) { toast(err.message, true); }
    btn.disabled = false; btn.textContent = "刷新模型";
  };
  document.addEventListener("click", () => { if (!$("#modelMenu").classList.contains("hidden")) closeModelMenu(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("#modelMenu").classList.contains("hidden")) { closeModelMenu(); $("#input").focus(); }
  });
  const input = $("#input");
  input.addEventListener("input", () => {
    autoResize();
    if (state.chat) state.chat.draft = input.value;   // 草稿记住在各自会话里
    syncComposer();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); onSend(); }
  });
  document.addEventListener("click", (e) => {
    const cp = e.target.closest(".copy");
    if (cp) { copyText(decodeURIComponent(cp.dataset.code || "")); }
  });
}

function autoResize() {
  const t = $("#input");
  t.style.height = "auto";
  t.style.height = Math.min(t.scrollHeight, 220) + "px";
}

/* ------------------------------------------------------------ model / mode */
/* 混合模式：不是「某一家」，而是「把所有家串成一条线」。
 * 判断只看 routing_strategy —— 光看 active_provider 不够，因为用户可能
 * 手动点了某家模型，provider 变了但 strategy 忘了改，两边就会打架。 */
function hybridOn() {
  return state.settings.routing_strategy === "hybrid";
}
function hybridStats() {
  /* 这里必须和后台 providers._failover_order 的口径一致，否则界面报的数字
   * 和真正轮到的候选对不上。后台不进池子的：本机 ollama / LM Studio（没起就
   * 连不上）、本机训练的小模型（顶上来只会胡说）、生图生视频模型、没配钥匙的家。 */
  let provs = 0, models = 0, keys = 0;
  const media = /(image|video|embed|tts|whisper|rerank|ocr|speech)/i;
  for (const p of state.providers || []) {
    if (!p.configured) continue;
    const ad = p.adapter || "";
    if (ad === "ollama" || ad === "localtrain" || p.id === "lmstudio") continue;
    if (!Number(p.key_count || 0)) continue;
    // 口径要和后台 providers._chat_models_of 一致：后台优先用「设置里配的
    // models 整张表」，chat_models 只用来把不确定的排到后面。这里反过来的话，
    // OpenRouter 这种配了 8 个免费模型的家会被显示成 4 个，和实际轮到的候选对不上。
    const list = (p.models && p.models.length ? p.models : p.chat_models) || [];
    const chat = list.filter((m) => !media.test(String((m && m.id) || m)));
    if (!chat.length) continue;
    provs += 1;
    models += chat.length;
    keys += Number(p.key_count || 1);
  }
  return { provs, models, keys };
}
function currentProvider() {
  if (hybridOn()) return null;
  return state.providers.find((p) => p.id === state.settings.active_provider) || null;
}
function modelLabel() {
  if (hybridOn()) {
    const st = hybridStats();
    return `混合模式 · ${st.provs} 家 ${st.models} 个模型`;
  }
  const p = currentProvider();
  const m = state.settings.active_model || "";
  if (!p) return m || "选择模型";
  const shown = (p.model_labels && p.model_labels[m]) || m;
  return shown ? `${p.name} · ${shown}` : p.name;
}
function renderModelChip() {
  const p = currentProvider();
  const hy = hybridOn();
  $("#modelChipName").textContent =
    hy || state.settings.active_provider ? modelLabel() : "选择模型";
  $("#modelDot").className = "mc-dot" + (hy || (p && p.configured) ? " on" : "");
  const st = hy ? hybridStats() : null;
  $("#modelChip").title = hy
    ? `混合模式：${st.provs} 家 / ${st.models} 个模型 / ${st.keys} 把钥匙，一个不行自动换下一个`
    : p
      ? `${p.name} · ${state.settings.active_model}${p.configured ? "" : "（未配置密钥）"}`
      : "选择模型";
  $("#mmCount").textContent = `${state.providers.filter((x) => x.configured).length}/${state.providers.length} 家已配置`;
}
let mmExpanded = new Set();          // 展开了「全部模型」的提供商 id

function renderModelList(query = "") {
  const list = $("#modelList");
  const q = query.trim().toLowerCase();
  list.innerHTML = "";
  let shown = 0;
  let hiddenProviders = 0;

  /* 混合模式固定置顶。它不是某一家，是「把所有家串起来」，
   * 所以不能放进任何 provider 分组里 —— 放进去就会被「这家没配 Key」一起藏掉。 */
  const st = hybridStats();
  if (st.provs >= 1 && (!q || "混合模式自动接力hybrid".includes(q))) {
    const on = hybridOn();
    const h = el(`<button class="mm-hybrid ${on ? "on" : ""}" type="button">
        <span class="mh-ic">⚡</span>
        <span class="mh-tx">
          <span class="mh-t">混合模式</span>
          <span class="mh-d">${st.provs} 家 · ${st.models} 个模型 · ${st.keys} 把钥匙，一家不行自动换下一家</span>
        </span>
        <svg class="mi-check" viewBox="0 0 24 24" fill="none"><path d="M5 13l4 4L19 7" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </button>`);
    h.onclick = () => setHybrid();
    list.appendChild(h);
    shown += 1;
  }

  for (const p of state.providers) {
    if (!p.configured) { hiddenProviders += 1; continue; }
    const hitProvider = !!q && p.name.toLowerCase().includes(q);
    const all = (p.models || [])
      .map((m) => (typeof m === "string" ? m : m.id))
      .filter(Boolean);
    const tagOf = {};
    (p.featured || []).forEach((f) => {
      const id = typeof f === "string" ? f : f.id;
      if (id) tagOf[id] = typeof f === "string" ? "" : (f.tag || "");
    });
    const featIds = (p.featured || [])
      .map((f) => (typeof f === "string" ? f : f.id))
      .filter((id) => all.includes(id));
    const pool = all.length ? all : featIds;

    let ids;
    if (q) {
      // 搜索时把这家所有模型都翻出来，精选以外的也要能搜到
      ids = pool.filter((id) => {
        const label = (p.model_labels && p.model_labels[id]) || id;
        return hitProvider || id.toLowerCase().includes(q) || label.toLowerCase().includes(q);
      });
    } else if (mmExpanded.has(p.id)) {
      ids = pool.slice();
    } else {
      ids = featIds.length ? featIds.slice() : pool.slice(0, 1);
      // 正在用的那个必须看得见，哪怕它没被选进精选
      const cur = state.settings.active_provider === p.id ? state.settings.active_model : "";
      if (cur && pool.includes(cur) && !ids.includes(cur)) ids.unshift(cur);
    }
    if (!ids.length) continue;

    const g = el(`<div class="mm-group"></div>`);
    const glabel = el(`<div class="mm-glabel"><span class="mc-dot on"></span></div>`);
    glabel.appendChild(document.createTextNode(p.name));
    // 一家可能配了十几个模型，默认只给精选几个，剩下的点「全部」再看
    if (!q && pool.length > ids.length) {
      const moreBtn = el(`<button class="mm-all" type="button">全部 ${pool.length}</button>`);
      moreBtn.onclick = (e) => {
        e.stopPropagation();
        mmExpanded.add(p.id);
        renderModelList($("#modelSearch").value);
      };
      glabel.appendChild(moreBtn);
    } else if (!q && mmExpanded.has(p.id) && pool.length > featIds.length) {
      const lessBtn = el(`<button class="mm-all" type="button">收起</button>`);
      lessBtn.onclick = (e) => {
        e.stopPropagation();
        mmExpanded.delete(p.id);
        renderModelList("");
      };
      glabel.appendChild(lessBtn);
    }
    g.appendChild(glabel);

    for (const id of ids) {
      const tag = tagOf[id] || "";
      const active = !hybridOn() && state.settings.active_provider === p.id && state.settings.active_model === id;
      const label = (p.model_labels && p.model_labels[id]) || id;
      const b = el(`<button class="mm-item ${active ? "active" : ""}">
          <span class="mi-name">${esc(label)}</span>
          ${tag ? `<span class="mi-tag ${tag === "免费" || tag.includes("免费") ? "free" : ""}">${esc(tag)}</span>` : ""}
          <svg class="mi-check" viewBox="0 0 24 24" fill="none"><path d="M5 13l4 4L19 7" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </button>`);
      b.onclick = () => setActiveModel(p.id, id);
      g.appendChild(b);
      shown += 1;
    }
    list.appendChild(g);
  }

  if (!shown) {
    list.innerHTML = `<div class="mm-empty">还没有配置任何模型的 API Key。<br />去左下角「模型与密钥」填一个就能用。</div>`;
  }
  const more = $("#mmMore");
  if (more) more.remove();
  if (hiddenProviders && !q) {
    list.appendChild(el(`<div class="mm-more" id="mmMore">还有 ${hiddenProviders} 家没配密钥，去「模型与密钥」里填 Key</div>`));
    const m = $("#mmMore");
    if (m) m.onclick = () => { closeModelMenu(); openPanel("models", true); };
  }
  if ($("#mmCount")) $("#mmCount").textContent = shown ? `${shown} 个可用` : "";
}
function renderModelPicker() {
  renderModelChip();
  if (!$("#modelMenu").classList.contains("hidden")) renderModelList($("#modelSearch").value);
}
function openModelMenu() {
  $("#modelMenu").classList.remove("hidden");
  $("#modelChip").classList.add("open");
  $("#modelSearch").value = "";
  renderModelList("");
  const active = $("#modelList .mm-item.active");
  if (active) active.scrollIntoView({ block: "nearest" });
  setTimeout(() => $("#modelSearch").focus(), 30);
}
function closeModelMenu() {
  $("#modelMenu").classList.add("hidden");
  $("#modelChip").classList.remove("open");
}

/* ------------------------------------------------------- composer toolbar */
const PERM_TEXT = { read: "只读", write: "可改文件", full: "完全授权" };
function sep() {
  const p = (state.workspace && state.workspace.path) || "";
  return p.includes("\\") || /^[A-Za-z]:/.test(p) ? "\\" : "/";
}
function fmtSize(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + "B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + "KB";
  return (n / 1024 / 1024).toFixed(1) + "MB";
}
function wsName(path) {
  if (!path) return "工作区";
  const parts = String(path).replace(/\\/g, "/").split("/").filter(Boolean);
  return parts[parts.length - 1] || path;
}
function renderWorkspaceLabel() {
  const label = $("#wsLabel");
  const path = (state.workspace && state.workspace.path) || "";
  if (label) label.textContent = wsName(path);
  if ($("#btnWorkspace")) $("#btnWorkspace").title = "工作区：" + (path || "未设置");
}
function renderPermLabel() {
  const key = "perm." + (state.permission || "write");
  if ($("#permLabel")) {
    $("#permLabel").textContent = t(key, PERM_TEXT[state.permission] || "权限");
  }
  const btn = $("#btnPerm");
  if (btn) {
    btn.dataset.level = state.permission;
    btn.classList.toggle("warn", state.permission === "full");
  }
}
function togglePermMenu() {
  const menu = $("#permMenu");
  if (!menu.classList.contains("hidden")) { menu.classList.add("hidden"); return; }
  renderPermMenu();
  menu.classList.remove("hidden");
}
function renderPermMenu() {
  const menu = $("#permMenu");
  const levels = state.permissionLevels.length ? state.permissionLevels : [
    { id: "read", label: "只读", desc: "只能读文件和检索，不能改任何东西" },
    { id: "write", label: "可改文件", desc: "可以在工作区里新建和修改文件，不能执行命令" },
    { id: "full", label: "完全授权", desc: "可以执行命令，改动前会先说明" },
  ];
  menu.innerHTML = `<div class="pm-head">允许智能体做到哪一步</div>`;
  for (const lv of levels) {
    const item = el(`<button class="pm-item ${state.permission === lv.id ? "active" : ""}">
      <span class="pm-ico">${lv.id === "read" ? "👁" : lv.id === "write" ? "✎" : "⚡"}</span>
      <span class="pm-main"><b>${esc(lv.label)}</b><i>${esc(lv.desc || "")}</i></span>
      <svg class="pm-check" viewBox="0 0 24 24"><path d="M5 13l4 4L19 7" stroke="currentColor" stroke-width="2.6" fill="none" stroke-linecap="round"/></svg>
    </button>`);
    item.onclick = () => applyPerm(lv.id);
    menu.appendChild(item);
  }
  menu.appendChild(el(`<div class="pm-foot">权限越高越省事，也越需要信任它。它改文件时会先说要动什么。</div>`));
}
async function applyPerm(level) {
  try {
    const r = await api("/api/permissions", { method: "POST", body: { permission: level } });
    state.permission = r.current;
    renderPermLabel();
    $("#permMenu").classList.add("hidden");
    toast("权限已切到「" + (PERM_TEXT[state.permission] || state.permission) + "」");
  } catch (e) { toast(e.message, true); }
}

/* ---- attachments ---- */
function bindDropZone() {
  const zone = $(".composer-box");
  if (!zone) return;
  ["dragenter", "dragover"].forEach((t) =>
    zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.add("drop"); }));
  ["dragleave", "drop"].forEach((t) =>
    zone.addEventListener(t, (e) => {
      e.preventDefault();
      if (t === "drop" || !zone.contains(e.relatedTarget)) zone.classList.remove("drop");
    }));
  zone.addEventListener("drop", (e) => {
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) handleFiles(files);
  });
}
async function handleFiles(files) {
  const list = [...(files || [])];
  if (!list.length) return;
  for (const f of list) {
    try {
      const resp = await fetch("/api/attachments?name=" + encodeURIComponent(f.name), {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: f,
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.ok === false) throw new Error(data.error || ("HTTP " + resp.status));
      ensureChat().attachments.push(data.attachment);
    } catch (e) {
      toast("「" + f.name + "」加不进来：" + e.message, true);
    }
  }
  renderAttRow();
  const n = ensureChat().attachments.length;
  if (n) toast(`已加入 ${n} 个文件`);
}
async function attachByPath(pathVal) {
  try {
    const r = await api("/api/attachments/from-path", { method: "POST", body: { path: pathVal } });
    ensureChat().attachments.push(r.attachment);
    renderAttRow();
    toast("已加入 " + r.attachment.name);
  } catch (e) { toast(e.message, true); }
}
function attIcon(a) {
  const ext = (a.ext || "").toLowerCase();
  if (a.kind === "image") return "🖼";
  if (ext === ".pdf") return "📕";
  if ([".xlsx", ".xls", ".csv", ".tsv"].includes(ext)) return "📊";
  if ([".docx", ".doc"].includes(ext)) return "📄";
  if ([".pptx", ".ppt"].includes(ext)) return "📽";
  if ([".md", ".txt", ".log"].includes(ext)) return "📝";
  return "📃";
}
function renderAttRow() {
  const row = $("#attRow");
  if (!row) return;
  row.innerHTML = "";
  const chat = ensureChat();
  if (!chat.attachments.length) { row.classList.add("hidden"); return; }
  row.classList.remove("hidden");
  for (const a of chat.attachments) {
    const chip = el(`<span class="att-chip">
      <span class="ac-ico">${attIcon(a)}</span>
      <span class="ac-name"></span>
      <span class="ac-meta"></span>
      <button class="ac-x" title="移除">×</button>
    </span>`);
    chip.querySelector(".ac-name").textContent = a.name;
    chip.querySelector(".ac-meta").textContent =
      a.kind === "image" ? `${(a.meta && a.meta.width) || "?"}×${(a.meta && a.meta.height) || "?"}`
        : (a.chars ? a.chars + " 字" : "没读到文字");
    chip.title = a.warning || (a.kind === "image" ? "图片会传给支持视觉的模型 · 点开看大图" : "点开预览");
    chip.classList.toggle("warn", !!a.warning);
    chip.classList.add("fd-click");
    chip.onclick = () => fdOpen(a.file || a.path, a.name);
    chip.querySelector(".ac-x").onclick = (e) => {
      e.stopPropagation();
      chat.attachments = chat.attachments.filter((x) => x.id !== a.id);
      renderAttRow();
      api("/api/attachments/delete", { method: "POST", body: { id: a.id } }).catch(() => {});
    };
    row.appendChild(chip);
  }
}

/* ---- 截图：抓屏 → 拖框选 → 复制 / 保存 / 贴进对话 ---- */
let shotStream = null;
function stamp() {
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}
function shotOpen() { return document.querySelector(".shot-mask"); }
function closeShot() {
  const m = shotOpen();
  if (m) m.remove();
  if (shotStream) {
    shotStream.getTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
    shotStream = null;
  }
}

async function startShot() {
  if (shotOpen()) { closeShot(); return; }
  const md = navigator.mediaDevices;
  if (!md || !md.getDisplayMedia) {
    toast("这个浏览器不支持直接抓屏：用系统截图后按 Ctrl+V 贴进来", true);
    return;
  }
  let stream;
  try {
    stream = await md.getDisplayMedia({ video: { frameRate: 30 }, audio: false });
  } catch (e) {
    const name = (e && e.name) || "";
    if (name === "NotAllowedError" || name === "AbortError") return;  // 用户自己取消的
    toast("抓屏失败：" + ((e && e.message) || name || e), true);
    return;
  }
  shotMount(stream);
}

/* 拿到画面之后的部分单独拆出来：浮层、框选、复制、保存都在这里 */
function shotMount(stream) {
  shotStream = stream;
  const mask = el(`<div class="shot-mask">
    <div class="shot-frame">
      <div class="shot-stage" id="shotStage">
        <video autoplay muted playsinline></video>
        <div class="shot-sel" id="shotSel">
          <span class="shot-size" id="shotSize"></span>
          <i class="shot-h" data-h="nw"></i><i class="shot-h" data-h="n"></i><i class="shot-h" data-h="ne"></i>
          <i class="shot-h" data-h="e"></i><i class="shot-h" data-h="se"></i><i class="shot-h" data-h="s"></i>
          <i class="shot-h" data-h="sw"></i><i class="shot-h" data-h="w"></i>
        </div>
      </div>
      <div class="shot-bar">
        <span class="shot-tip" id="shotTip">在画面上拖一个框 · 双击 / Enter 复制</span>
        <button class="sbtn" id="shotCancel">取消</button>
        <button class="sbtn" id="shotCopy">复制</button>
        <button class="sbtn" id="shotSave">另存为…</button>
        <button class="sbtn primary" id="shotUse">插入对话</button>
      </div>
    </div>
  </div>`);
  document.body.appendChild(mask);
  document.body.classList.add("shot-open");
  // 把焦点从输入框拿走，不然 Enter 会一边复制一边把草稿发出去
  try { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); } catch (e) {}

  const stage = mask.querySelector("#shotStage");
  const video = mask.querySelector("video");
  const selEl = mask.querySelector("#shotSel");
  const sizeEl = mask.querySelector("#shotSize");
  let sel = null;           // {x,y,w,h} 相对 stage 的 CSS 像素
  let drag = null;

  try { video.srcObject = stream; } catch (e) {}
  try {
    const pr = video.play();
    if (pr && pr.catch) pr.catch(() => {});
  } catch (e) {}

  const track = stream.getVideoTracks()[0];
  if (track) track.onended = closeShot;   // 用户点了浏览器的「停止共享」

  // 视频在 stage 里按 contain 显示，拿到它真正占的那块矩形
  function videoBox() {
    const sb = stage.getBoundingClientRect();
    const box = video.getBoundingClientRect();
    const vw = video.videoWidth || box.width || 16;
    const vh = video.videoHeight || box.height || 9;
    const s = Math.min(box.width / vw, box.height / vh) || 1;
    const w = vw * s, h = vh * s;
    return {
      x: box.left - sb.left + (box.width - w) / 2,
      y: box.top - sb.top + (box.height - h) / 2,
      w, h, s,
    };
  }

  function paint() {
    if (!sel) return;
    selEl.style.left = sel.x + "px";
    selEl.style.top = sel.y + "px";
    selEl.style.width = sel.w + "px";
    selEl.style.height = sel.h + "px";
    const vb = videoBox();
    sizeEl.textContent = `${Math.round(sel.w / vb.s)} × ${Math.round(sel.h / vb.s)}`;
  }

  function setSel(x, y, w, h) {
    const vb = videoBox();
    const minW = 12, minH = 12;
    w = Math.max(minW, Math.min(w, vb.w));
    h = Math.max(minH, Math.min(h, vb.h));
    x = Math.min(Math.max(x, vb.x), vb.x + vb.w - w);
    y = Math.min(Math.max(y, vb.y), vb.y + vb.h - h);
    sel = { x, y, w, h };
    paint();
  }

  // 初始就把整块画面框上，想改哪里再拖
  function selectAll() {
    const vb = videoBox();
    if (vb.w < 2 || vb.h < 2) return;
    sel = { x: vb.x, y: vb.y, w: vb.w, h: vb.h };
    paint();
  }
  if (video.readyState >= 2) selectAll();
  video.onloadedmetadata = selectAll;

  stage.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const sb = stage.getBoundingClientRect();
    const px = e.clientX - sb.left, py = e.clientY - sb.top;
    const h = e.target && e.target.dataset ? e.target.dataset.h : "";
    const inside = sel && px >= sel.x && px <= sel.x + sel.w && py >= sel.y && py <= sel.y + sel.h;
    // 框还铺满整屏的时候，按下去应该是重新拉一个框，不是把整屏拖着走
    const vb = videoBox();
    const full = sel && Math.abs(sel.w - vb.w) < 2 && Math.abs(sel.h - vb.h) < 2;
    if (h) drag = { mode: "resize", h, sx: e.clientX, sy: e.clientY, o: { ...sel } };
    else if (inside && !full) { drag = { mode: "move", sx: e.clientX, sy: e.clientY, o: { ...sel } }; selEl.classList.add("moving"); }
    else { drag = { mode: "new", sx: e.clientX, sy: e.clientY }; setSel(px, py, 12, 12); }
    try { stage.setPointerCapture(e.pointerId); } catch (err) {}
    e.preventDefault();
  });

  stage.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const sb = stage.getBoundingClientRect();
    const px = e.clientX - sb.left, py = e.clientY - sb.top;
    const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
    if (drag.mode === "new") {
      const sx = drag.sx - sb.left, sy = drag.sy - sb.top;
      setSel(Math.min(sx, px), Math.min(sy, py), Math.abs(px - sx), Math.abs(py - sy));
    } else if (drag.mode === "move") {
      setSel(drag.o.x + dx, drag.o.y + dy, drag.o.w, drag.o.h);
    } else {
      const o = drag.o;
      let x = o.x, y = o.y, w = o.w, hh = o.h;
      if (drag.h.includes("w")) { x = o.x + dx; w = o.w - dx; }
      if (drag.h.includes("e")) { w = o.w + dx; }
      if (drag.h.includes("n")) { y = o.y + dy; hh = o.h - dy; }
      if (drag.h.includes("s")) { hh = o.h + dy; }
      if (w < 12) { w = 12; if (drag.h.includes("w")) x = o.x + o.w - 12; }
      if (hh < 12) { hh = 12; if (drag.h.includes("n")) y = o.y + o.h - 12; }
      setSel(x, y, w, hh);
    }
  });

  const endDrag = () => {
    if (!drag) return;
    const fresh = drag.mode === "new";
    drag = null;
    selEl.classList.remove("moving");
    if (fresh && sel && (sel.w <= 13 || sel.h <= 13)) selectAll();   // 只是点了一下，别把框弄没了
  };
  stage.addEventListener("pointerup", endDrag);
  stage.addEventListener("pointercancel", endDrag);

  // 选区 → 原始像素的 canvas
  function crop() {
    const vb = videoBox();
    const vw = video.videoWidth || 0, vh = video.videoHeight || 0;
    if (!vw || !vh || !sel) throw new Error("还没拿到画面");
    const sx = Math.max(0, Math.min(vw - 1, Math.round((sel.x - vb.x) / vb.s)));
    const sy = Math.max(0, Math.min(vh - 1, Math.round((sel.y - vb.y) / vb.s)));
    const sw = Math.max(1, Math.min(vw - sx, Math.round(sel.w / vb.s)));
    const sh = Math.max(1, Math.min(vh - sy, Math.round(sel.h / vb.s)));
    const c = document.createElement("canvas");
    c.width = sw; c.height = sh;
    c.getContext("2d").drawImage(video, sx, sy, sw, sh, 0, 0, sw, sh);
    return c;
  }
  function blobOf(c) {
    return new Promise((res) => c.toBlob((b) => res(b), "image/png"));
  }
  async function takeShot() {
    const c = crop();
    const b = await blobOf(c);
    if (!b) throw new Error("截图失败，换个窗口再试");
    return new File([b], `截图-${stamp()}.png`, { type: "image/png" });
  }

  const tip = mask.querySelector("#shotTip");
  const btnCopy = mask.querySelector("#shotCopy");
  const btnSave = mask.querySelector("#shotSave");
  const btnUse = mask.querySelector("#shotUse");
  const busy = (on) => { [btnCopy, btnSave, btnUse].forEach((b) => (b.disabled = on)); };

  async function copyShot() {
    if (!navigator.clipboard || !window.ClipboardItem) {
      toast("这个浏览器不支持直接复制图片，用「另存为」吧", true);
      return;
    }
    busy(true);
    try {
      const f = await takeShot();
      await navigator.clipboard.write([new ClipboardItem({ "image/png": f })]);
      closeShot();
      toast("已复制到剪贴板，去微信 / QQ / 文档里 Ctrl+V 就行");
    } catch (e) {
      busy(false);
      const n = (e && e.name) || "";
      if (n === "NotAllowedError") toast("浏览器没给剪贴板权限：点一下页面再试，或用「另存为」", true);
      else toast("复制失败：" + ((e && e.message) || n || e), true);
    }
  }

  async function saveShot() {
    busy(true);
    try {
      const f = await takeShot();
      if (window.showSaveFilePicker) {
        try {
          const handle = await window.showSaveFilePicker({
            suggestedName: f.name,
            types: [{ description: "PNG 图片", accept: { "image/png": [".png"] } }],
          });
          const w = await handle.createWritable();
          await w.write(f);
          await w.close();
          closeShot();
          toast("已保存");
          return;
        } catch (e) {
          if (e && e.name === "AbortError") { busy(false); return; }   // 自己取消了
        }
      }
      const a = document.createElement("a");
      a.href = URL.createObjectURL(f);
      a.download = f.name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      closeShot();
      toast("已保存到下载目录");
    } catch (e) {
      busy(false);
      toast("保存失败：" + ((e && e.message) || e), true);
    }
  }

  async function useShot() {
    busy(true);
    try {
      const f = await takeShot();
      closeShot();
      await handleFiles([f]);
      const i = $("#input");
      if (i) i.focus();
    } catch (e) {
      busy(false);
      toast("截图失败：" + ((e && e.message) || e), true);
    }
  }

  mask.querySelector("#shotCancel").onclick = closeShot;
  btnCopy.onclick = copyShot;
  btnSave.onclick = saveShot;
  btnUse.onclick = useShot;
  stage.addEventListener("dblclick", () => { if (sel) copyShot(); });
  mask.onclick = (e) => { if (e.target === mask) closeShot(); };

  const onKey = (e) => {
    if (e.key === "Escape") { e.preventDefault(); closeShot(); }
    else if (e.key === "Enter") { e.preventDefault(); copyShot(); }
  };
  document.addEventListener("keydown", onKey, true);   // 捕获阶段，先于输入框的 Enter 发送

  tip.textContent = "在画面上拖一个框 · 双击 / Enter 复制";
  // 浮层一关就把键盘监听收掉，别让 Esc / Enter 在别处也生效
  const mo = new MutationObserver(() => {
    if (!document.body.contains(mask)) {
      document.removeEventListener("keydown", onKey, true);
      document.body.classList.remove("shot-open");
      mo.disconnect();
    }
  });
  mo.observe(document.body, { childList: true });
}


/* ---- 粘贴图片：从剪贴板（微信/QQ/系统截图）直接贴进来 ---- */
function bindPasteImage() {
  document.addEventListener("paste", (e) => {
    const items = (e.clipboardData && e.clipboardData.items) || [];
    const pics = [...items].filter((it) => it.kind === "file" && /^image\//.test(it.type || ""));
    if (!pics.length) return;
    e.preventDefault();
    const files = [];
    pics.forEach((it, i) => {
      const f = it.getAsFile();
      if (!f) return;
      const ext = (f.type.split("/")[1] || "png").replace("jpeg", "jpg");
      files.push(new File([f], `粘贴图片-${stamp()}-${i + 1}.${ext}`, { type: f.type }));
    });
    if (files.length) handleFiles(files);
  });
}

/* ---- workspace picker ---- */
async function openWorkspaceModal() {
  const box = $("#modalBox");
  box.className = "modal ws-box";
  box.innerHTML = `<h3>工作区</h3>
    <p class="sub">智能体读写文件都在这个目录里。选一个你真正干活的文件夹，也可以在这里挑文件加进对话。</p>
    <div class="ws-bar">
      <button class="btn btn-sm" id="wsUp">↑ 上一级</button>
      <input class="input" id="wsPathInput" placeholder="粘贴路径，回车跳转" />
    </div>
    <div class="ws-list" id="wsList"></div>
    <div class="modal-foot">
      <button class="btn" id="wsCancel">取消</button>
      <button class="btn btn-accent" id="wsPick">用这个文件夹</button>
    </div>`;
  $("#modalMask").classList.remove("hidden");

  let cur = (state.workspace && state.workspace.path) || "";
  const load = async (p) => {
    const list = $("#wsList");
    list.innerHTML = `<div class="gh-state"><span class="spin"></span>读取中…</div>`;
    let d;
    try { d = await api("/api/workspace/browse?path=" + encodeURIComponent(p || "")); }
    catch (e) { list.innerHTML = `<div class="gh-state">打不开：${esc(e.message)}</div>`; return; }
    cur = d.path || p;
    $("#wsPathInput").value = cur;
    list.innerHTML = "";
    if (d.drives && d.drives.length) {
      const dr = el(`<div class="ws-drives"></div>`);
      for (const dv of d.drives) {
        const b = el(`<button class="chip">${esc(dv)}</button>`);
        b.onclick = () => load(dv);
        dr.appendChild(b);
      }
      list.appendChild(dr);
    }
    if (d.parent) {
      const up = el(`<div class="ws-row"><span class="ws-ico">↩</span><span class="ws-name">返回上一级</span></div>`);
      up.onclick = () => load(d.parent);
      list.appendChild(up);
    }
    for (const name of d.dirs || []) {
      const rowEl = el(`<div class="ws-row dir"><span class="ws-ico">📁</span><span class="ws-name"></span></div>`);
      rowEl.querySelector(".ws-name").textContent = name;
      rowEl.onclick = () => load((cur || "").replace(/[\\/]+$/, "") + sep() + name);
      list.appendChild(rowEl);
    }
    for (const f of (d.files || []).slice(0, 80)) {
      const rowEl = el(`<div class="ws-row file"><span class="ws-ico">${attIcon({ ext: f.ext, kind: "" })}</span>
        <span class="ws-name"></span><span class="ws-size"></span><span class="ws-add">加入</span></div>`);
      rowEl.querySelector(".ws-name").textContent = f.name;
      rowEl.querySelector(".ws-size").textContent = fmtSize(f.size);
      const full = (cur || "").replace(/[\\/]+$/, "") + sep() + f.name;
      rowEl.querySelector(".ws-add").onclick = (e) => { e.stopPropagation(); attachByPath(full); };
      rowEl.onclick = () => { fdOpen(full); $("#modalMask").classList.add("hidden"); };
      list.appendChild(rowEl);
    }
    if (!(d.dirs || []).length && !(d.files || []).length) {
      list.appendChild(el(`<div class="gh-state">这个文件夹是空的</div>`));
    }
  };

  $("#wsCancel").onclick = () => $("#modalMask").classList.add("hidden");
  $("#wsUp").onclick = () => load((cur || "").replace(/[\\/]+$/, "") + sep() + "..");
  $("#wsPathInput").onkeydown = (e) => { if (e.key === "Enter") load(e.target.value.trim()); };
  $("#wsPick").onclick = async () => {
    try {
      const r = await api("/api/workspace", { method: "POST", body: { path: cur } });
      state.workspace = { path: r.path, recent: r.recent,
                          fallback_from: r.fallback ? (r.fallback_from || "") : "" };
      state.settings.workspace_root = r.path;
      renderWorkspaceLabel();
      $("#modalMask").classList.add("hidden");
      // 整盘会被换成默认目录 —— 必须当面说，否则用户会去 C:// 根下找文件
      if (r.fallback) toast(r.reason || ("整盘不能当工作区，已换成 " + r.path), true);
      else toast("工作区已切到 " + wsName(r.path));
    } catch (e) { toast(e.message, true); }
  };
  load(cur);
}
async function refreshProviderModels(providerId, silent = false) {
  const r = await api("/api/providers/fetch-models", { method: "POST", body: { provider_id: providerId } });
  state.providers = r.providers;
  renderModelPicker();
  if (!silent) toast(r.note || `已同步 ${r.models.length} 个可用模型`);
  return r;
}
async function setActiveModel(provider, model) {
  closeModelMenu();
  try {
    // 手动点了具体模型 = 明确表态「就用这一家」，把混合模式关掉。
    // 不关的话，界面上显示的是「混合模式」，实际主力是某一家，两边对不上。
    const r = await api("/api/settings", { method: "POST", body: {
      active_provider: provider, active_model: model, routing_strategy: "primary" } });
    state.settings = r.settings;
    renderModelPicker();
    const prov = state.providers.find((p) => p.id === provider);
    if (prov && !prov.configured) toast("该模型还没配密钥，去「模型与密钥」填入");
    else toast(`已切换到 ${model}`);
  } catch (e) { toast(e.message, true); }
}
async function setHybrid() {
  closeModelMenu();
  const st = hybridStats();
  try {
    const r = await api("/api/settings", { method: "POST", body: {
      active_provider: "hybrid", active_model: "auto", routing_strategy: "hybrid" } });
    state.settings = r.settings;
    renderModelPicker();
    toast(`混合模式已开：${st.provs} 家 ${st.models} 个模型 ${st.keys} 把钥匙，一个不行自动换下一个`);
  } catch (e) { toast(e.message, true); }
}
async function setMode(mode) {
  state.mode = mode;
  $$("#modeSwitch button").forEach((x) => x.classList.toggle("active", x.dataset.mode === mode));
  try { await api("/api/settings", { method: "POST", body: { mode } }); } catch (e) {}
}

/* ---------------------------------------------------------------- scenes */
/* 场景 = 这一行的作业纪律。选了它，系统提示里会多一整套流程、专家和验收清单，
   而且不占技能那 14000 字预算 —— 只注入当前这一个。 */
function sceneById(id) { return state.scenes.find((s) => s.id === id) || null; }
function isZh() { return String((state.i18n && state.i18n.code) || "zh-CN").startsWith("zh"); }

function renderScenePick() {
  const grid = $("#sceneGrid");
  if (!grid) return;
  grid.innerHTML = "";
  for (const s of state.scenes) {
    // 场景名/一句话说明走语言包；语言包里没有就退回后端那份中文
    const nm = t("scene." + s.id, s.name);
    const ds = t("scene." + s.id + ".d", s.desc);
    const b = el(`<button class="scene-btn ${state.scene === s.id ? "on" : ""}" data-id="${esc(s.id)}">
        <span class="sb-ico">${s.icon}</span>
        <span class="sb-txt"><b>${esc(nm)}</b><i>${esc(ds)}</i></span>
      </button>`);
    b.onclick = () => setScene(state.scene === s.id ? null : s.id);
    grid.appendChild(b);
  }
  renderSceneNow();
  renderSceneChip();
}

function renderSceneNow() {
  const box = $("#sceneNow");
  const sug = $("#suggests");
  const s = sceneById(state.scene);
  if (!box) return;
  // 选了场景就把「多模型 / 工具执行」那排标签收起来：位置留给起手任务和专家
  const caps = document.querySelector(".caps");
  if (caps) caps.classList.toggle("hidden", !!s);
  const welcome = $("#welcome");
  if (welcome) welcome.classList.toggle("has-scene", !!s);
  if (!s) {
    box.classList.add("hidden");
    box.innerHTML = "";
    // 通用示例只有中文；非中文界面不摆中文按钮，把位置还给场景网格
    if (sug) sug.classList.toggle("hidden", isZh());
    return;
  }
  const ex = (s.experts || []).map((id) => state.experts.find((e) => e.id === id)).filter(Boolean);
  box.classList.remove("hidden");
  box.innerHTML = `<div class="sn-top">
      <span class="sn-ico">${s.icon}</span>
      <div class="sn-t"><b>${esc(t("scene." + s.id, s.name))}</b><span>${esc(t("scene." + s.id + ".d", s.desc))}</span></div>
      <button class="sn-x" title="换回通用任务">${esc(t("scene.back", "换回通用"))}</button>
    </div>
    <div class="sn-starters"></div>
    ${ex.length ? `<div class="sn-exp">${esc(t("scene.experts", "出场专家"))}：${ex.map((e) => `${e.icon}${esc(e.name)}`).join(" · ")}
      <span>复杂任务开工前会先开一次评审会</span></div>` : ""}`;
  const wrap = box.querySelector(".sn-starters");
  const starters = isZh() ? (s.starters || []) : (s.starters_en || s.starters || []);
  for (const line of starters) {
    const b = el(`<button class="sn-go"><span></span><em>→</em></button>`);
    b.querySelector("span").textContent = line;
    b.onclick = () => { $("#input").value = line; autoResize(); $("#input").focus(); };
    wrap.appendChild(b);
  }
  box.querySelector(".sn-x").onclick = () => setScene(null);
  if (sug) sug.classList.add("hidden");
}

function renderSceneChip() {
  const chip = $("#sceneChip"), name = $("#sceneChipName");
  if (!chip) return;
  const s = sceneById(state.scene);
  chip.classList.toggle("on", !!s);
  name.textContent = s ? `${s.icon} ${t("scene." + s.id, s.name)}` : t("scene.none", "通用任务");
  chip.title = s
    ? `当前场景：${t("scene." + s.id, s.name)}。点一下可以换，也可以换回通用。`
    : "切换任务场景：不同场景用不同的作业方式和验收标准";
}

async function setScene(id, silent = false) {
  state.scene = id || null;
  renderScenePick();
  const s = sceneById(state.scene);
  if (state.chat && state.chat.id) {
    try {
      await api(`/api/sessions/${state.chat.id}/meta`, { method: "POST", body: { scene: state.scene || "" } });
      const row = state.sessions.find((x) => x.id === state.chat.id);
      if (row) row.scene = state.scene;
    } catch (e) { /* 老会话写不进去也不挡着干活 */ }
  }
  if (!silent) toast(s ? `已切到「${s.name}」：按这一行的规矩来` : "已切回通用任务");
}

function openSceneMenu() {
  const box = $("#modalBox");
  box.className = "modal scene-modal";
  box.innerHTML = `<h3>选择任务场景</h3>
    <p class="sub">选完之后，我按这一行的流程干活、按它的清单验收；随时可以换。</p>
    <div class="scene-grid sm" id="smGrid"></div>
    <div class="modal-foot">
      <button class="btn" id="smClear">通用任务</button>
      <button class="btn btn-accent" id="smClose">知道了</button>
    </div>`;
  const grid = box.querySelector("#smGrid");
  for (const s of state.scenes) {
    const b = el(`<button class="scene-btn sm ${state.scene === s.id ? "on" : ""}" data-id="${esc(s.id)}">
        <span class="sb-ico">${s.icon}</span>
        <span class="sb-txt"><b>${esc(s.name)}</b><i>${esc(s.desc)}</i></span>
      </button>`);
    b.onclick = async () => {
      await setScene(state.scene === s.id ? null : s.id);
      $("#modalMask").classList.add("hidden");
    };
    grid.appendChild(b);
  }
  box.querySelector("#smClear").onclick = async () => {
    await setScene(null);
    $("#modalMask").classList.add("hidden");
  };
  box.querySelector("#smClose").onclick = () => $("#modalMask").classList.add("hidden");
  $("#modalMask").classList.remove("hidden");
}

/* ----------------------------------------------------------------- sessions */
/* 每个会话一条自己的线程：自己的 DOM、自己的流、自己的草稿和附件。
   切会话只是换一条出来看，另一条该跑还在跑。 */
function newChatRuntime() {
  return {
    id: null,                       // 服务端会话号；新对话时先空着
    thread: el(`<div class="thread"></div>`),
    streaming: false, abort: null, run: null, loading: null,
    draft: "", attachments: [], stopped: false,
  };
}
function ensureChat() {
  if (state.chat) return state.chat;
  const c = state.draft || newChatRuntime();
  state.draft = c;
  activateChat(c);
  return c;
}
function chatOf(id) { return id ? state.chats.get(id) || null : null; }

function activateChat(chat) {
  if (!chat) return;
  if (state.chat && state.chat !== chat) state.chat.draft = $("#input").value;
  state.chat = chat;
  state.groupChat = null;      // 从群聊切回单会话：把群聊视图摘掉
  state.currentSession = chat.id || null;
  $("#messages").replaceChildren(chat.thread);
  $("#welcome").classList.toggle("hidden", chat.thread.children.length > 0);
  $("#input").value = chat.draft || "";
  autoResize();
  renderAttRow();
  renderSessions();
  renderGroups();
  syncComposer();
  scrollBottom();
}

function renderSessions() {
  const cur = state.sessions.find((s) => s.id === state.currentSession);
  setTopbarTitle(cur ? (cur.title || "对话") : "新对话");
  const wrap = $("#sessions");
  wrap.innerHTML = "";
  if (!state.sessions.length) { wrap.innerHTML = `<div class="empty" style="padding:18px 6px">还没有对话</div>`; return; }
  for (const s of state.sessions) {
    const c = chatOf(s.id);
    const busy = !!(c && c.streaming) || !!state.running.has(s.id);
    const sc = sceneById(s.scene);
    const d = el(`<div class="session ${s.id === state.currentSession && !state.groupChat ? "active" : ""} ${busy ? "busy" : ""}" data-id="${s.id}">
        <span class="run" title="这个会话还在干活"></span>${sc ? `<span class="sc" title="${esc(sc.name)}">${sc.icon}</span>` : ""}<span class="t"></span><span class="gen" title="把这次会话变成技能">✦</span><span class="del" title="删除">×</span></div>`);
    d.querySelector(".t").textContent = s.alias || s.title || "对话";
    d.title = [s.alias ? (s.title || "") : "", sc ? sc.name : ""].filter(Boolean).join(" · ")
      || (s.title || "对话");
    d.oncontextmenu = (e) => { e.preventDefault(); openSessionMenu(e, s); };
    d.onclick = (e) => {
      if (e.target.classList.contains("del") || e.target.classList.contains("gen")) return;
      openSession(s.id);
    };
    d.querySelector(".gen").onclick = (e) => { e.stopPropagation(); openLearnModal(s.id, true); };
    d.querySelector(".del").onclick = (e) => { e.stopPropagation(); deleteSession(s); };
    wrap.appendChild(d);
  }
}

async function deleteSession(s) {
  if (!confirm("删除这个对话？")) return;
  const c2 = chatOf(s.id);
  if (c2 && c2.streaming) await stopChat(c2);
  state.chats.delete(s.id);
  if (state.currentSession === s.id) newChat();
  await api("/api/sessions/" + s.id, { method: "DELETE" }).catch(() => {});
  await refreshSessions();
}

/* 右键菜单：备注、拉群、删除。会话多起来以后，备注比标题好认得多 */
function openSessionMenu(e, s) {
  document.querySelectorAll(".ctx-menu").forEach((x) => x.remove());
  const m = el(`<div class="ctx-menu">
      <div class="ctx-head"></div>
      <button data-a="alias">改备注名…</button>
      <button data-a="group">拉进项目组…</button>
      <button data-a="del" class="danger">删除对话</button>
    </div>`);
  m.querySelector(".ctx-head").textContent = s.alias || s.title || "对话";
  document.body.appendChild(m);
  const w = m.offsetWidth || 186, h = m.offsetHeight || 150;
  let x = e.clientX, y = e.clientY;
  if (x + w > innerWidth - 8) x = innerWidth - w - 8;
  if (y + h > innerHeight - 8) y = innerHeight - h - 8;
  m.style.left = Math.max(8, x) + "px";
  m.style.top = Math.max(8, y) + "px";
  const close = () => { m.remove(); document.removeEventListener("click", close); };
  setTimeout(() => document.addEventListener("click", close), 0);
  m.querySelector('[data-a="alias"]').onclick = () => { close(); openAliasModal(s); };
  m.querySelector('[data-a="group"]').onclick = () => { close(); openGroupModal([s.id]); };
  m.querySelector('[data-a="del"]').onclick = () => { close(); deleteSession(s); };
}

function openAliasModal(s) {
  const box = $("#modalBox");
  box.className = "modal";
  box.innerHTML = `<h3>给这个对话加个备注</h3>
    <p class="sub">原标题「${esc(s.title || "对话")}」不会被改掉，备注只用来在侧栏里认人。</p>
    <div class="field"><label>备注名</label>
      <input class="input" id="alInput" maxlength="60" placeholder="例如：机器人固件 / 甲方周报 / 系统内核" /></div>
    <div class="modal-foot">
      <button class="btn" id="alClear">清空备注</button>
      <button class="btn" id="alCancel">取消</button>
      <button class="btn btn-accent" id="alSave">保存</button>
    </div>`;
  const inp = box.querySelector("#alInput");
  inp.value = s.alias || "";
  inp.focus();
  inp.select();
  const save = async (val) => {
    try {
      await api(`/api/sessions/${s.id}/meta`, { method: "POST", body: { alias: val } });
      s.alias = val || null;
      $("#modalMask").classList.add("hidden");
      renderSessions();
      toast(val ? "备注已保存" : "备注已清空");
    } catch (e) { toast("保存失败：" + e.message, true); }
  };
  box.querySelector("#alSave").onclick = () => save(inp.value.trim());
  box.querySelector("#alClear").onclick = () => save("");
  box.querySelector("#alCancel").onclick = () => $("#modalMask").classList.add("hidden");
  inp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); save(inp.value.trim()); } };
  $("#modalMask").classList.remove("hidden");
}
async function refreshSessions() {
  try {
    const r = await api("/api/sessions");
    state.sessions = r.sessions || [];
    state.running = new Set(r.running || []);
    renderSessions();
    const st = await api("/api/stats");
    state.stats = st; renderStats();
  } catch (e) { /* 后台静默刷新失败不打扰 */ }
}
function setTopbarTitle(title) { $("#topbarTitle").textContent = title || t("nav.new", "新对话"); }

/* ------------------------------------------------------------------ groups */
/* 项目组：几条真实会话坐一张桌子。每个成员说话时带着自己的历史，
   所以「我这边接口改成 /v1/state」是有依据的，不是编的。 */
function groupById(id) { return state.groups.find((g) => g.id === id) || null; }

function renderGroups() {
  const wrap = $("#groups"), lab = $("#groupLabel");
  if (!wrap || !lab) return;
  if (!state.groups.length) {
    wrap.classList.add("hidden");
    lab.classList.add("hidden");
    wrap.innerHTML = "";
    return;
  }
  lab.classList.remove("hidden");
  wrap.classList.remove("hidden");
  wrap.innerHTML = "";
  for (const g of state.groups) {
    const n = (g.members || []).length;
    const d = el(`<div class="group-item ${state.groupChat && state.groupChat.id === g.id ? "active" : ""}" data-id="${g.id}">
        <span class="gi-ico">◍</span><span class="t"></span><span class="n">${n}</span></div>`);
    d.querySelector(".t").textContent = g.name || "项目组";
    d.title = [g.topic || "", (g.members || []).map((m) => m.name).join(" · ")].filter(Boolean).join("\n");
    d.onclick = () => openGroup(g.id);
    d.oncontextmenu = (e) => {
      e.preventDefault();
      if (confirm(`解散「${g.name}」？群聊记录会一起删掉，各自的会话不受影响。`)) deleteGroup(g.id);
    };
    wrap.appendChild(d);
  }
}

async function deleteGroup(gid) {
  await api("/api/groups/" + gid, { method: "DELETE" }).catch(() => {});
  state.groups = state.groups.filter((g) => g.id !== gid);
  if (state.groupChat && state.groupChat.id === gid) newChat();
  renderGroups();
  toast("项目组已解散");
}

function appendGroupMsg(speaker, role, text, dispatch) {
  const gc = state.groupChat;
  const isYou = speaker === "你";
  const node = el(`<div class="msg gm ${isYou ? "me" : ""}">
      <div class="avatar gm-av"></div>
      <div class="body">
        <div class="who"><span class="nm"></span>${role ? '<span class="rl"></span>' : ""}</div>
        <div class="bubble"><div class="bubble-text"></div><div class="gp-dispatch"></div></div>
      </div>
    </div>`);
  const nm = node.querySelector(".nm");
  nm.textContent = speaker || "成员";
  node.querySelector(".gm-av").textContent = (speaker || "? ").slice(0, 1);
  if (role) node.querySelector(".rl").textContent = role;
  const body = node.querySelector(".bubble-text");
  gc.thread.appendChild(node);
  const api2 = {
    node,
    raw: "",
    add(piece) {
      api2.raw += piece;
      body.innerHTML = renderMarkdown(api2.raw);
      scrollBottom();
    },
    done() {
      body.innerHTML = renderMarkdown(api2.raw);
      node.classList.add("settled");
    },
    dispatch(list) {
      const box = node.querySelector(".gp-dispatch");
      box.innerHTML = "";
      if (!list || !list.length) return;
      const hd = el(`<div class="gp-dh">主持人给出了分工，可以一键派回各自的会话</div>`);
      box.appendChild(hd);
      for (const d of list) {
        const b = el(`<button class="gp-task"><b></b><span></span></button>`);
        b.querySelector("b").textContent = "派回 " + d.name;
        b.querySelector("span").textContent = d.task;
        b.onclick = () => dispatchBack(d);
        box.appendChild(b);
      }
    },
  };
  if (text) api2.add(text);
  if (dispatch) api2.dispatch(dispatch);
  scrollBottom();
  return api2;
}

async function dispatchBack(d) {
  const sess = state.sessions.find((x) => x.id === d.sid);
  if (!sess) return toast("这个会话已经被删了", true);
  await openSession(d.sid);
  const inp = $("#input");
  inp.value = `项目组刚定下的分工：${d.task}\n\n按你这边负责的部分执行；如果动了接口或数据结构，改完在群里说一句变了什么。`;
  autoResize();
  inp.focus();
  toast("已填进输入框，确认无误再发");
}

async function openGroup(gid) {
  const g = groupById(gid);
  if (!g) return;
  const gc = {
    id: gid, name: g.name, members: g.members || [], streaming: false,
    thread: el(`<div class="thread group-thread"></div>`),
  };
  state.groupChat = gc;
  state.chat = null;
  state.currentSession = null;
  $("#welcome").classList.add("hidden");
  $("#messages").replaceChildren(gc.thread);
  setTopbarTitle(g.name || "项目组");
  renderSessions();
  renderGroups();
  renderSceneChip();
  syncComposer();

  const bar = el(`<div class="gp-head"></div>`);
  bar.innerHTML = `<span class="gp-t">${esc(g.topic || "圆桌讨论：各自说进展，互相提要求，最后收敛成分工")}</span>
    <span class="gp-m">${(g.members || []).map((m) => `${esc(m.name)}${m.role ? `<i>${esc(m.role)}</i>` : ""}`).join("")}</span>`;
  gc.thread.appendChild(bar);

  try {
    const r = await api("/api/groups/" + gid);
    for (const m of r.messages || []) {
      const meta = m.meta || {};
      if (m.role === "user") appendGroupMsg("你", "", m.content);
      else appendGroupMsg(meta.speaker || "成员", meta.role || "", m.content, meta.dispatch);
    }
  } catch (e) { toast(e.message, true); }
  scrollBottom();
  $("#input").focus();
}

function openGroupModal(preselect = []) {
  if (state.sessions.length < 2) return toast("至少要有 2 个会话，才能把它们拉到一张桌子上", true);
  const box = $("#modalBox");
  box.className = "modal group-modal";
  box.innerHTML = `<h3>拉一个项目组</h3>
    <p class="sub">选 2–5 个会话。它们各自保留自己的上下文和代码；开会时共享进展、互相提要求，最后主持人收敛成「共识 / 接口契约 / 分工」。</p>
    <div class="grid2">
      <div class="field"><label>项目组名字</label>
        <input class="input" id="gpName" maxlength="40" placeholder="例如：OmniOS 系统 + 机器人联调" /></div>
      <div class="field"><label>这次要谈什么（可空）</label>
        <input class="input" id="gpTopic" maxlength="120" placeholder="例如：机器人要调用系统层的状态接口" /></div>
    </div>
    <div class="field"><label>成员（勾选会话；可以给每个成员写一句他负责什么）</label>
      <div class="gp-list" id="gpList"></div></div>
    <div class="modal-foot">
      <button class="btn" id="gpCancel">取消</button>
      <button class="btn btn-accent" id="gpGo">建组并开会</button>
    </div>`;
  const list = box.querySelector("#gpList");
  for (const s of state.sessions.slice(0, 40)) {
    const on = preselect.includes(s.id);
    const row = el(`<label class="gp-row ${on ? "on" : ""}">
        <input type="checkbox" value="${s.id}" ${on ? "checked" : ""} />
        <span class="gp-nm"></span>
        <input class="gp-role" maxlength="30" placeholder="他负责哪块（可空）" />
      </label>`);
    row.querySelector(".gp-nm").textContent = s.alias || s.title || "对话";
    row.querySelector("input[type=checkbox]").onchange = (e) => row.classList.toggle("on", e.target.checked);
    list.appendChild(row);
  }
  box.querySelector("#gpCancel").onclick = () => $("#modalMask").classList.add("hidden");
  box.querySelector("#gpGo").onclick = async () => {
    const members = [...list.querySelectorAll(".gp-row")].filter((r) => r.querySelector("input[type=checkbox]").checked)
      .map((r) => ({
        sid: r.querySelector("input[type=checkbox]").value,
        role: r.querySelector(".gp-role").value.trim(),
      }));
    if (members.length < 2) return toast("至少勾 2 个会话", true);
    if (members.length > 5) return toast("最多 5 个成员，人多了讨论会散", true);
    const name = box.querySelector("#gpName").value.trim() || "未命名项目组";
    const topic = box.querySelector("#gpTopic").value.trim();
    const btn = box.querySelector("#gpGo");
    btn.disabled = true;
    btn.textContent = "建组中…";
    try {
      const r = await api("/api/groups", { method: "POST", body: { name, topic, members } });
      state.groups.unshift(r.group);
      $("#modalMask").classList.add("hidden");
      renderGroups();
      await openGroup(r.group.id);
      if (topic) {
        $("#input").value = `我们来对齐一下：${topic}`;
        autoResize();
        groupSend();
      } else {
        toast("项目组建好了，说一句让它们开始讨论");
      }
    } catch (e) {
      toast("建组失败：" + e.message, true);
      btn.disabled = false;
      btn.textContent = "建组并开会";
    }
  };
  $("#modalMask").classList.remove("hidden");
}

async function groupSend() {
  const gc = state.groupChat;
  if (!gc || gc.streaming) return;
  const input = $("#input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  autoResize();
  appendGroupMsg("你", "", text);
  gc.streaming = true;
  syncComposer();
  let cur = null;
  try {
    const resp = await fetch(`/api/groups/${gc.id}/post`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
    });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    await readSSE(resp, (evt) => {
      if (evt.type === "speaker") {
        if (cur) cur.done();
        cur = appendGroupMsg(evt.name, evt.role || "");
      } else if (evt.type === "token") {
        if (!cur) cur = appendGroupMsg(evt.speaker || "成员", "");
        cur.add(evt.text);
      } else if (evt.type === "speaker_done") {
        if (cur) cur.done();
        cur = null;
      } else if (evt.type === "status") {
        toast(evt.text);
      } else if (evt.type === "error") {
        toast(evt.message, true);
      } else if (evt.type === "done") {
        if (cur) cur.done();
        if (cur && evt.dispatch && evt.dispatch.length) cur.dispatch(evt.dispatch);
      }
    });
  } catch (e) {
    toast("群聊中断：" + (e && e.message ? e.message : e), true);
  } finally {
    gc.streaming = false;
    syncComposer();
    renderGroups();
  }
}

function newChat() {
  // 老的那条：草稿留在它自己身上，跑着的继续跑，只是不再显示
  if (state.chat) state.chat.draft = $("#input").value;
  const c = newChatRuntime();
  state.groupChat = null;
  state.draft = c;
  state.chat = c;
  state.currentSession = null;
  renderGroups();
  $("#messages").replaceChildren(c.thread);
  $("#welcome").classList.remove("hidden");
  $("#input").value = "";
  autoResize();
  renderAttRow();
  renderSessions();
  syncComposer();
  $("#input").focus();
}

async function openSession(id) {
  let chat = chatOf(id);
  if (!chat) {
    chat = newChatRuntime();
    chat.id = id;
    state.chats.set(id, chat);
    chat.loading = (async () => {
      const r = await api("/api/sessions/" + id);
      for (const m of r.messages || []) renderHistoryMessage(m, chat.thread);
      try {
        const p = await api("/api/plan?session_id=" + encodeURIComponent(id));
        if (p && p.items && p.items.length) chat.thread.appendChild(buildPlanCard(p));
      } catch (e) {}
    })();
  }
  if (chat.loading) {
    try { await chat.loading; } catch (e) { toast(e.message, true); }
    chat.loading = null;
  }
  activateChat(chat);
  // 场景跟着会话走：点开一个「系统搭建」的会话，输入框上的徽标也要跟着变
  const row = state.sessions.find((x) => x.id === chat.id);
  const sc = (row && row.scene) || null;
  if (sc !== state.scene) {
    state.scene = sc;
    renderScenePick();
  }
  $("#sidebar").classList.remove("open");
}

function renderHistoryMessage(m, wrap) {
  if (m.role === "user") {
    wrap.appendChild(el(`<div class="msg user"><div class="avatar">你</div><div class="body"><div class="who">你</div><div class="bubble"></div></div></div>`));
    const b = wrap.lastElementChild.querySelector(".bubble");
    const atts = (m.meta && m.meta.attachments) || [];
    if (atts.length) {
      const box = el(`<div class="att-list"></div>`);
      for (const a of atts) {
        box.appendChild(el(`<span class="att-mini" title="${esc(a.name)}">${attIcon(a)} ${esc(a.name)}</span>`));
      }
      b.appendChild(box);
    }
    if (m.content) b.appendChild(el(`<div class="bubble-text"></div>`));
    const t = b.querySelector(".bubble-text");
    if (t) { t.textContent = m.content; scheduleLinkify(t); }
  } else if (m.role === "assistant") {
    const msg = el(`<div class="msg assistant"><div class="avatar">A</div><div class="body"><div class="who">AIselfagent</div><div class="bubble"><div class="md"></div></div></div></div>`);
    msg.querySelector(".md").innerHTML = renderMarkdown(m.content || "");
    scheduleLinkify(msg.querySelector(".md"));
    wrap.appendChild(msg);
  } else if (m.role === "tool") {
    const name = (m.meta && m.meta.name) || "tool";
    const card = toolCard(name, (m.meta && m.meta.args) || {}, m.meta && m.meta.ok);
    wrap.appendChild(card);
    const body = card.querySelector(".tool-body");
    body.textContent = m.content || "";
  }
}

/* --------------------------------------- 聊天里的路径：点一下就能打开 */
// Windows 盘符 / UNC / Linux 绝对路径。中文标点先排除，免得把「，大小 3,241 字节」也吃进路径
const PATH_RE = /(?:[A-Za-z]:[\\/]|\\\\)[^\s<>"'|?*，。；：！？、（）【】《》]+|\/(?:[^\s<>"'|?*，。；：！？、（）【】《》]+\/)[^\s<>"'|?*，。；：！？、（）【】《》]*/g;
const pathInfoCache = new Map();
const linkQueue = new Set();
let linkTimer = 0, linkBusy = false;

function trimPathTail(p) {
  // 句号、逗号、右括号这些常是句子的，不是路径的
  return String(p || "").replace(/[.,;!?)\]}>】》]+$/, "");
}

async function probePaths(list) {
  const need = list.filter((p) => !pathInfoCache.has(p));
  if (pathInfoCache.size > 3000) pathInfoCache.clear();
  for (let i = 0; i < need.length; i += 40) {
    const chunk = need.slice(i, i + 40);
    try {
      const r = await api("/api/files/probe", { method: "POST", body: { paths: chunk } });
      for (const it of r.items || []) pathInfoCache.set(it.path, it);
    } catch (e) { /* 后台没答就当它不存在，正文照常显示 */ }
    for (const p of chunk) if (!pathInfoCache.has(p)) pathInfoCache.set(p, { exists: false });
  }
  const map = new Map();
  for (const p of list) map.set(p, pathInfoCache.get(p) || { exists: false });
  return map;
}

function applyPathLinks(node, info) {
  const text = node.nodeValue || "";
  PATH_RE.lastIndex = 0;
  const frag = document.createDocumentFragment();
  let last = 0, m, changed = false;
  while ((m = PATH_RE.exec(text))) {
    const p = trimPathTail(m[0]);
    const hit = p.length >= 3 ? info.get(p) : null;
    if (!hit || !hit.exists) continue;
    const start = m.index;
    if (start > last) frag.appendChild(document.createTextNode(text.slice(last, start)));
    const a = document.createElement("a");
    a.className = "path-link" + (hit.dir ? " is-dir" : "");
    a.dataset.path = p;
    a.dataset.dir = hit.dir ? "1" : "0";
    a.title = hit.dir ? "点一下打开这个文件夹" : "点一下打开这个文件";
    a.textContent = p;
    frag.appendChild(a);
    last = start + p.length;      // 尾巴上的标点留给后面的文本
    changed = true;
  }
  if (!changed) return;
  if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
  node.parentNode.replaceChild(frag, node);
}

function scheduleLinkify(root) {
  if (!root) return;
  linkQueue.add(root);
  clearTimeout(linkTimer);
  linkTimer = setTimeout(flushLinkify, 50);   // 一次渲染里几十条消息，合并成一次探测
}

async function flushLinkify() {
  if (linkBusy) { linkTimer = setTimeout(flushLinkify, 80); return; }
  const roots = [...linkQueue];
  linkQueue.clear();
  if (!roots.length) return;
  linkBusy = true;
  try {
    const jobs = [], want = new Set();
    for (const root of roots) {
      if (!root || !root.isConnected) continue;
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const n = walker.currentNode;
        const t = n.nodeValue || "";
        if (t.length < 4) continue;
        if (n.parentElement && n.parentElement.closest("a, .path-link")) continue;
        PATH_RE.lastIndex = 0;
        let m, hit = false;
        while ((m = PATH_RE.exec(t))) {
          const p = trimPathTail(m[0]);
          if (p.length >= 3) { want.add(p); hit = true; }
        }
        if (hit) jobs.push(n);
      }
    }
    if (!jobs.length) return;
    const info = await probePaths([...want]);
    for (const n of jobs) {
      if (n.isConnected && n.parentNode) applyPathLinks(n, info);
    }
  } finally {
    linkBusy = false;
  }
}

/* --------------------------------------------------------------------- chat */
function hideWelcome() { $("#welcome").classList.add("hidden"); }
function scrollBottom() {
  const c = $("#chat");
  if (!c) return;
  const w = $("#welcome");
  // 欢迎页还在：回到顶部，别把标题顶出去（选场景后首屏要完整）
  if (w && !w.classList.contains("hidden")) { c.scrollTop = 0; return; }
  c.scrollTop = c.scrollHeight;
}

function appendUser(chat, text, atts) {
  const m = el(`<div class="msg user"><div class="avatar">你</div><div class="body"><div class="who">你</div><div class="bubble"></div></div></div>`);
  const b = m.querySelector(".bubble");
  if (atts && atts.length) {
    const box = el(`<div class="att-list"></div>`);
    for (const a of atts) box.appendChild(el(`<span class="att-mini">${attIcon(a)} ${esc(a.name)}</span>`));
    b.appendChild(box);
  }
  const t = el(`<div class="bubble-text"></div>`);
  t.textContent = text;
  b.appendChild(t);
  chat.thread.appendChild(m);
  if (state.chat === chat) scrollBottom();
}

const TOOL_LABEL = {
  web_fetch: "打开网页", browser_open: "浏览器打开", web_search: "联网搜索",
  http_request: "调接口", read_file: "读文件", read_document: "读文档",
  write_file: "写文件", list_dir: "看目录", search_files: "找文件",
  run_shell: "执行命令", memory_save: "记一笔", memory_search: "查记忆",
  plan_write: "列任务清单", todo_done: "标记步骤", verify_result: "验收结果",
  yunyunfa_publish: "发布到云云发", yunyunfa_search: "站内检索",
  yunyunfa_taxonomy: "取行业分类", skill_use: "加载技能",
  wait: "等待", song_studio: "做歌", music_finder: "搜歌",
  service_open: "打开服务", app_store: "找应用", app_publish: "发布应用",
  oracle: "算命", mailer: "管邮件", mail_setup: "配发件箱", mail_send: "发邮件",
  novel_studio: "写小说",
};
function toolLabel(name) { return TOOL_LABEL[name] || name; }
function toolSummary(name, args) {
  const a = args || {};
  if (name === "wait") {
    const s = a.seconds || a.s || a.time || 60;
    return `${s} 秒` + (a.reason ? ` · ${a.reason}` : "");
  }
  for (const k of ["url", "path", "query", "command", "step", "q", "title", "kind", "target", "id"]) {
    if (a[k]) return String(a[k]).replace(/\s+/g, " ").slice(0, 80);
  }
  const keys = Object.keys(a);
  return keys.length ? String(a[keys[0]]).slice(0, 80) : "";
}

function toolCard(name, args, ok) {
  const st = ok === undefined ? "运行中" : ok ? "完成" : "失败";
  const cls = ok === undefined ? "" : ok ? "ok" : "fail";
  const card = el(`<div class="tool-card">
    <div class="tool-head">
      <svg viewBox="0 0 24 24" class="ico" style="width:15px;height:15px;color:#726e66"><path d="M14.7 6.3a4 4 0 0 0-5.4 5.4l-5 5a1.5 1.5 0 0 0 2.1 2.1l5-5a4 4 0 0 0 5.4-5.4l-2.3 2.3-2-2 2.2-2.4z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>
      <span class="name"></span>
      <span class="args"></span>
      <span class="st ${cls}">${st}</span>
      <svg viewBox="0 0 24 24" class="chev"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
    </div>
    <div class="tool-body collapsed"></div>
  </div>`);
  card.dataset.tool = name;
  card.querySelector(".name").textContent = toolLabel(name);
  card.querySelector(".args").textContent = toolSummary(name, args);
  card.title = name;
  const head = card.querySelector(".tool-head");
  const body = card.querySelector(".tool-body");
  head.onclick = () => {
    body.classList.toggle("collapsed");
    card.classList.toggle("open", !body.classList.contains("collapsed"));
  };
  return card;
}

function planCardHTML(items) {
  const list = items.items || [];
  const done = items.done != null ? items.done : list.filter((x) => x.status === "done").length;
  const total = items.total != null ? items.total : list.length;
  const rows = list.map((it) => {
    const ok = it.status === "done";
    return `<li class="${ok ? "done" : ""}"><span class="tick">${ok ? "✓" : it.n}</span><span class="pt">${esc(it.text)}</span></li>`;
  }).join("");
  return `<div class="plan-head"><span class="plan-title">任务清单</span><span class="plan-prog ${done === total && total ? "all" : ""}">${done}/${total}</span></div><ol class="plan-list">${rows}</ol>`;
}

function buildPlanCard(items) {
  const d = el(`<div class="plan-card"></div>`);
  d.innerHTML = planCardHTML(items);
  return d;
}

function createAssistant(chat) {
  const msg = el(`<div class="msg assistant"><div class="avatar">A</div><div class="body"><div class="who">AIselfagent</div><div class="bubble"></div></div></div>`);
  const bubble = msg.querySelector(".bubble");
  chat.thread.appendChild(msg);
  const bottom = () => { if (state.chat === chat) scrollBottom(); };
  bottom();
  let textEl = null, buffer = "", raf = 0, statusEl = null, planEl = null;

  const ensureText = () => {
    if (!textEl) { textEl = el(`<div class="md"></div>`); bubble.appendChild(textEl); }
    return textEl;
  };
  const paint = () => {
    raf = 0;
    if (!textEl) return;
    textEl.innerHTML = renderMarkdown(buffer) + '<span class="cursor"></span>';
    bottom();
  };
  return {
    setStatus(text) {
      if (!statusEl) {
        statusEl = el(`<div class="thinking"><i></i><i></i><i></i><span></span></div>`);
        bubble.appendChild(statusEl);
      }
      statusEl.querySelector("span").textContent = text;
    },
    clearStatus() { if (statusEl) { statusEl.remove(); statusEl = null; } },
    token(t) {
      this.clearStatus();
      ensureText();
      buffer += t;
      if (!raf) raf = requestAnimationFrame(paint);
    },
    addTool(name, args) {
      this.clearStatus();
      // 连续的工具调用收进同一个「执行过程」块，整块可折叠；单个调用点开也能看输出
      let host = bubble.lastElementChild;
      if (!host || !host.classList.contains("steps")) {
        host = el(`<div class="steps">
          <div class="steps-head">
            <svg viewBox="0 0 24 24" class="ico" style="width:13px;height:13px;color:#726e66"><path d="M4 7h10M4 12h13M4 17h7" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>
            <span class="st-title">执行过程</span>
            <span class="st-count">0 步</span>
            <span class="st-live">进行中</span>
            <svg viewBox="0 0 24 24" class="st-caret"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="2.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </div>
          <div class="steps-body"></div>
        </div>`);
        host.querySelector(".steps-head").onclick = () => host.classList.toggle("folded");
        bubble.appendChild(host);
        host._n = 0;
      }
      const card = toolCard(name, args);
      host.querySelector(".steps-body").appendChild(card);
      host._n = (host._n || 0) + 1;
      host.querySelector(".st-count").textContent = host._n + " 步";
      textEl = null; buffer = "";
      bottom();
      bubble._queue = bubble._queue || [];
      bubble._queue.push({ name, card, done: false });
      return card;
    },
    toolResult(name, ok, output) {
      const q = bubble._queue || [];
      let item = q.find((t) => t.name === name && !t.done);
      if (!item) item = q[q.length - 1];
      if (!item) return;
      item.done = true;
      const card = item.card;
      card.querySelector(".st").className = "st " + (ok ? "ok" : "fail");
      card.querySelector(".st").textContent = ok ? "完成" : "失败";
      const body = card.querySelector(".tool-body");
      body.textContent = output || "";
      // 生图 / 生视频的结果：模型就算忘了在正文里贴，这里也先把东西摆出来
      const found = (output || "").match(/\/media\/[\w.\-]+\.(png|jpe?g|webp|gif|mp4|webm|mov)/gi) || [];
      if (found.length) {
        const box = el(`<div class="tool-media"></div>`);
        for (const u of [...new Set(found)].slice(0, 4)) {
          box.appendChild(/\\.(mp4|webm|mov)$/i.test(u)
            ? el(`<video class="gen-video" src="${u}" controls playsinline preload="metadata"></video>`)
            : el(`<img class="gen-img" src="${u}" alt="生成结果" loading="lazy">`));
        }
        body.appendChild(box);
      }
      const args = card.querySelector(".args");
      const n = (output || "").length;
      if (n > 120) args.textContent = (args.textContent || "") + " · " + n + " 字输出";
      // 成功默认收起（点一下看细节），失败自动展开（错误要直接看见）
      if (!ok) {
        body.classList.remove("collapsed");
        card.classList.add("open");
      }
      bottom();
    },
    plan(items) {
      this.clearStatus();
      if (!items) return;
      if (!planEl) {
        planEl = buildPlanCard(items);
        bubble.insertBefore(planEl, bubble.firstChild);
      } else {
        planEl.innerHTML = planCardHTML(items);
      }
      bottom();
    },
    suggest(items) {
      this.clearStatus();
      if (!items || !items.length) return;
      const box = el(`<div class="suggest"><div class="sg-title">下一步可以</div><div class="sg-row"></div></div>`);
      const row = box.querySelector(".sg-row");
      for (const t of items) {
        const b = el(`<button class="sg-chip"></button>`);
        b.textContent = t;
        b.onclick = () => {
          if (chat.streaming) return;
          if (state.chat !== chat) activateChat(chat);
          const inp = $("#input");
          inp.value = t; autoResize();
          send();
        };
        row.appendChild(b);
      }
      bubble.appendChild(box);
      bottom();
    },
    error(msg) {
      this.clearStatus();
      settleSteps(bubble, "中断");
      const e = el(`<div class="md" style="color:#b4442f"></div>`);
      e.innerHTML = renderMarkdown("**出错了：** " + msg);
      bubble.appendChild(e);
      scheduleLinkify(e);
      bottom();
    },
    stopped() {
      this.clearStatus();
      settleSteps(bubble, "已停止");
      if (!bubble.querySelector(".stopped-note")) {
        bubble.appendChild(el(`<div class="stopped-note"><span class="sq"></span>你按了停止，这一轮就停在这</div>`));
      }
      bottom();
    },
    finalize(text) {
      this.clearStatus();
      settleSteps(bubble, "已完成");
      if (!text) return;
      ensureText();
      buffer = text;
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      textEl.innerHTML = renderMarkdown(buffer);
      scheduleLinkify(textEl);
      bottom();
    },
  };
}

function settleSteps(bubble, label) {
  for (const s of bubble.querySelectorAll(".steps")) {
    const live = s.querySelector(".st-live");
    if (live) live.textContent = label;
  }
}

/* 发一句 */
function send() {
  const chat = ensureChat();
  if (chat.streaming) return null;
  const input = $("#input");
  const text = input.value.trim();
  const atts = chat.attachments.slice();
  if (!text && !atts.length) return null;
  input.value = ""; chat.draft = ""; autoResize();
  chat.attachments = []; renderAttRow();
  hideWelcome();
  appendUser(chat, text || `（发了 ${atts.length} 个文件）`, atts);
  const a = createAssistant(chat);
  chat.streaming = true;
  chat.stopped = false;
  const ctrl = new AbortController();
  chat.abort = ctrl;
  syncComposer();
  chat.run = runTurn(chat, a, text, atts, ctrl);
  return chat.run;
}

async function runTurn(chat, a, text, atts, ctrl) {
  const payload = JSON.stringify({
    session_id: chat.id, message: text, mode: state.mode,
    attachments: atts.map((x) => x.id),
    scene: state.scene || "",
  });
  const post = () => fetch("/api/chat/stream", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: payload, signal: ctrl.signal,
  });
  try {
    let resp = await post();
    // 上一轮刚被叫停、后端还在收尾：等一下再进，不用让用户再点一次
    for (let i = 0; i < 40 && resp.status === 409; i++) {
      await new Promise((r) => setTimeout(r, 300));
      resp = await post();
    }
    if (!resp.ok) throw new Error(resp.status === 409 ? "上一轮还没收尾，稍等一下再发" : "HTTP " + resp.status);
    await readSSE(resp, (evt) => {
      if (evt.session_id && !chat.id) {
        chat.id = evt.session_id;
        state.chats.set(chat.id, chat);
        if (state.draft === chat) state.draft = null;
        if (state.chat === chat) state.currentSession = chat.id;
        renderSessions();
        refreshSessions().catch(() => {});
      }
      if (evt.type === "token") a.token(evt.text);
      else if (evt.type === "status") a.setStatus(evt.text);
      else if (evt.type === "mode") { setMode(evt.mode); if (state.chat === chat) toast("已自动切到「执行」模式"); }
      else if (evt.type === "tool") {
        a.addTool(evt.name, evt.args);
        // AI 动浏览器时，把共用窗口摊开给用户看 —— 人和它看的是同一面屏幕
        if (evt.name === "browser_use") {
          bdOpen();
          bdState("AI 正在操作浏览器…", true);
        }
        if (evt.name === "doc_view" || evt.name === "doc_edit" || evt.name === "doc_create") {
          const p = evt.args && (evt.args.path || evt.args.file);
          if (p) fdOpen(p);
        }
      }
      else if (evt.type === "tool_result") {
        a.toolResult(evt.name, evt.ok, evt.output);
        if ((evt.name === "doc_edit" || evt.name === "doc_create") && !$("#fdock").classList.contains("hidden")) {
          // 你自己还改着没保存的话，先别被 AI 的结果盖掉 —— 提示一下，让人决定
          if (fd.dirty.size) {
            toast(`AI 刚改了这个文件，你还有 ${fd.dirty.size} 处没保存：先点保存，再重开看它的结果`, true);
          } else {
            fdLoad();
          }
        }
      }
      else if (evt.type === "plan") a.plan(evt.items);
      else if (evt.type === "suggest") a.suggest(evt.items);
      else if (evt.type === "error") a.error(evt.message);
      else if (evt.type === "stopped") { chat.stopped = true; a.stopped(); }
      else if (evt.type === "done") a.finalize(evt.text);
    });
  } catch (e) {
    if (e && e.name === "AbortError") {
      chat.stopped = true;
      a.stopped();
    } else {
      a.error("连接失败：" + (e && e.message ? e.message : e));
    }
  } finally {
    chat.streaming = false;
    chat.abort = null;
    if (state.chat === chat) syncComposer();
    renderSessions();
    await refreshSessions().catch(() => {});
  }
}

/* 停下这个会话正在做的事：先告诉后端，再把连接掐掉 */
async function stopChat(chat) {
  if (!chat || !chat.streaming) return;
  chat.stopped = true;
  if (chat.id) {
    api("/api/chat/stop", { method: "POST", body: { session_id: chat.id } }).catch(() => {});
  }
  if (chat.abort) { try { chat.abort.abort(); } catch (e) {} }
  try { await chat.run; } catch (e) {}
}

async function onSend() {
  if (state.groupChat) return groupSend();
  const chat = ensureChat();
  const typed = !!($("#input").value.trim() || chat.attachments.length);
  if (chat.streaming) {
    if (!typed) { await stopChat(chat); return; }   // 空着就只当「停止」
    await stopChat(chat);                            // 有话要说：先刹车，再把话发过去
  }
  send();
}

async function readSSE(resp, onEvent) {
  const reader = resp.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
      for (const line of chunk.split("\n")) {
        if (line.startsWith("data: ")) { try { onEvent(JSON.parse(line.slice(6))); } catch (e) {} }
      }
    }
  }
}

/* 输入框下方的按钮跟着「当前这条会话」的状态走，不再是一个全局灰按钮 */
function syncComposer() {
  const g = state.groupChat;
  if (g) {
    // 群聊：一次发言要等好几个成员轮流说，期间只留「停止感」的提示，不假装能打断
    $("#sendBtn").style.display = "";
    $("#sendBtn").classList.remove("interrupt");
    $("#sendBtn").querySelector(".lbl").textContent = g.streaming ? "讨论中…" : "发言";
    $("#stopBtn").classList.add("hidden");
    $("#conn").classList.toggle("busy", g.streaming);
    $("#connText").textContent = g.streaming ? "项目组在讨论…" : "就绪";
    return;
  }
  const chat = state.chat;
  const busy = !!(chat && chat.streaming);
  const typed = !!($("#input").value.trim() || (chat && chat.attachments.length));
  const sendBtn = $("#sendBtn");
  const stopBtn = $("#stopBtn");
  if (!sendBtn) return;
  sendBtn.classList.toggle("interrupt", busy);
  sendBtn.querySelector(".lbl").textContent = busy
    ? t("c.send_stop", "打断并发送") : t("c.send", "发送");
  sendBtn.style.display = busy && !typed ? "none" : "";
  stopBtn.classList.toggle("hidden", !busy);
  $("#conn").classList.toggle("busy", busy);
  $("#connText").textContent = busy ? "这个会话在干活…" : "就绪";
}

function updateSkillChip() {
  const n = state.skills.filter((s) => s.active).length;
  $("#skillCount").textContent = n ? `${t("c.skills", "技能")} ${n}` : t("c.skills", "技能");
}

/* ------------------------------------------------------------------- panels */
const PANEL_META = {
  models: ["模型与密钥", "填入任意一家的 API Key，或添加自定义 OpenAI 兼容端点"],
  skills: ["技能库", "技能是智能体的操作手册，启用后会注入到系统提示中"],
  training: ["训练与进化", "你只管给它取个名字，攒够经验它自己在后台练"],
  hardware: ["硬件", "本机配置决定能跑什么模型"],
  memory: ["长期记忆", "跨对话保留的事实、经验与复盘"],
  soul: ["人格", "它是谁、记得什么、怎么说话 —— 改完立刻生效"],
  mcp: ["外部能力", "MCP 工具和外部智能体：接上别人写好的工具，或者让 Codex / Claude / 豆包这些替你干活"],
  clones: ["分身", "把它自己复制一份到独立目录里，拿自己的凭据、在自己的工作区干你派的活"],
  facts: ["记住的事", "公司中英文名、做过的项目、服务器在哪、你的思维习惯 —— 干活前它会先读这里"],
  settings: ["设置", "模型参数、工作区与自动化选项"],
};

function openSkillsPage() {
  // 技能库单独占一页：一万多条要分类、要翻页、要点开看仓库，
  // 右侧浮层最多摆两三行，那不是「方便看」，那是看不见。
  location.href = "/skills";
}

function openPanel(name, force = false) {
  // 同一个面板再点一次不重建，避免整块 DOM 闪一下（面板内部自己会增量刷新）
  if (state.panel === name && !force && $("#panelBody").childElementCount) return;
  state.panel = name;
  $("#panelTitle").textContent = name === "soul" ? t("panel.soul", "人格")
    : t("nav." + name, PANEL_META[name][0]);
  $("#panelSub").textContent = name === "soul" ? t("panel.soulsub", PANEL_META[name][1])
                                             : PANEL_META[name][1];
  $("#panelBody").innerHTML = "";
  $("#panelMask").classList.remove("hidden");
  // 分身那张卡里有任务原文和几千字的交卷内容，780px 会把每句话折成四行；
  // 这一屏单独放宽，别的面板不动 —— 设置类的东西拉太宽只是一片空白。
  $("#panelMask").classList.toggle("wide", name === "clones");
  $("#panelMask").classList.toggle("mid", name === "facts");
  $("#sidebar").classList.remove("open");
  const fn = { models: panelModels, skills: panelSkills, training: panelTraining,
               hardware: panelHardware, memory: panelMemory, soul: panelSoul,
               mcp: panelMcp, clones: panelClones, facts: panelFacts,
               settings: panelSettings }[name];
  fn && fn();
}
function closePanel() {
  $("#panelMask").classList.add("hidden");
  if (state.poll) { clearInterval(state.poll); state.poll = null; }
  state.panel = null;
}

/* ---- models ---- */
function panelModels() {
  const body = $("#panelBody");
  body.innerHTML = "";
  body.appendChild(localModelCard());
  const groups = {};
  for (const p of state.providers) {
    if (p.local_model) continue;
    (groups[p.group || "其他"] ??= []).push(p);
  }
  for (const [g, provs] of Object.entries(groups)) {
    body.appendChild(el(`<div class="section-label" style="margin:6px 0 8px">${esc(g)}</div>`));
    for (const p of provs) body.appendChild(providerCard(p));
  }
  body.appendChild(customProviderCard());
}

/* 本机训练的模型：练完就该看得见、点得动，而不是躺在文件夹里 */
function localModelCard() {
  const card = el(`<div class="card local-card">
    <div class="prov-head">
      <svg viewBox="0 0 24 24" class="ico" style="width:16px;height:16px;color:#726e66"><path d="M12 3l2.6 5.6L21 9.6l-4.4 4.3 1 6.1L12 17.2 6.4 20l1-6.1L3 9.6l6.4-1z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>
      <span class="nm">我的 AI · 本机训练</span>
      <span class="meta" id="lmMeta"></span>
    </div>
    <p class="sub" style="margin:2px 0 10px">练好的模型直接在这儿聊，完全离线、不花一分钱。选了它就等于让「它自己」回话。</p>
    <div id="lmList"><div class="empty">正在找训练产物…</div></div>
    <div class="row" style="gap:8px;margin-top:10px">
      <button class="btn btn-sm" id="lmGo">去训练 / 看进度</button>
    </div>
  </div>`);
  const go = card.querySelector("#lmGo");
  go.onclick = () => openPanel("training", true);

  (async () => {
    let data;
    try { data = await api("/api/training/artifacts"); }
    catch (e) {
      card.querySelector("#lmList").innerHTML = `<div class="empty">读不到训练产物：${esc(e.message)}</div>`;
      return;
    }
    const models = data.models || [];
    const meta = card.querySelector("#lmMeta");
    meta.textContent = models.length ? `${models.length} 个可用` : "还没练过";
    const box = card.querySelector("#lmList");
    box.innerHTML = "";
    if (!models.length) {
      box.appendChild(el(`<div class="empty">还没有练好的模型。去「训练与进化」给它取个名字，攒够经验它会自己练一轮；变成成品后会自动出现在这里。</div>`));
      return;
    }
    if (!data.venv) {
      box.appendChild(el(`<div class="empty">训练环境不在了（training/.venv 缺失），这些产物暂时没法加载。去训练面板重装一次环境即可。</div>`));
      return;
    }
    const cur = state.settings.active_provider === "local_train" ? state.settings.active_model : "";
    for (const m of models) {
      const on = cur === m.id;
      const bits = [
        m.kind_label,
        m.steps ? `${m.steps} 步` : "",
        m.loss != null ? `loss ${Number(m.loss).toFixed(2)}` : "",
        `${m.size_mb} MB`,
        relTime(m.created),
      ].filter(Boolean).join(" · ");
      const row = el(`<div class="lm-row ${on ? "on" : ""}">
        <div class="lm-info">
          <div class="lm-name">${esc(m.label)}${on ? `<span class="tag ok" style="margin-left:6px">正在用</span>` : ""}</div>
          <div class="lm-bits">${esc(bits)}</div>
        </div>
        <button class="btn btn-sm ${on ? "" : "btn-accent"}">${on ? "已选中" : "用它聊天"}</button>
      </div>`);
      row.querySelector("button").onclick = async () => {
        if (on) return;
        try {
          const r = await api("/api/settings", { method: "POST",
            body: { active_provider: "local_train", active_model: m.id } });
          state.settings = r.settings;
          renderModelPicker();
          openPanel("models", true);
          toast(`已切到「${m.label}」，直接在下面说话就行`);
        } catch (e) { toast(e.message, true); }
      };
      box.appendChild(row);
    }
    if (models.some((m) => m.kind === "from_scratch")) {
      box.appendChild(el(`<div class="lm-note">从零练的 tiny 模型只有几十 M 参数，会顺着你的话往下写、但不一定听指令；攒到 80 条经验、有独显时会自动升级成 LoRA。</div>`));
    }
  })();

  return card;
}

function providerCard(p) {
  const card = el(`<div class="card">
    <div class="prov-head">
      <svg viewBox="0 0 24 24" class="ico" style="width:16px;height:16px;color:#726e66"><rect x="3" y="7" width="18" height="12" rx="3" stroke="currentColor" stroke-width="1.7"/><path d="M8 13h2M14 13h2" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>
      <span class="nm"></span>
      <span class="meta"></span>
    </div>
    <div class="grid2">
      <div class="field"><label>接口地址 Base URL</label>
        <input class="input base" list="urls-${esc(p.id)}" placeholder="https://api.example.com/v1" />
        <datalist id="urls-${esc(p.id)}"></datalist>
      </div>
      <div class="field"><label>API Key</label><input class="input key" type="password" /></div>
    </div>
    <div class="field"><label>备用 Key（同一家可以填多把）</label>
      <input class="input keys" placeholder="一条花完换下一条；多把用换行或逗号隔开" />
    </div>
    <div class="field"><label>模型名字</label>
      <select class="input pick"></select>
    </div>
    <div class="models-chips"></div>
    <div class="prov-actions"></div>
  </div>`);
  card.querySelector(".nm").textContent = p.name;
  card.querySelector(".meta").innerHTML = `<span class="tag ${p.configured ? "ok" : "warn"}">${p.configured ? "已配置" : "未配置"}</span>`;
  const baseInput = card.querySelector(".base");
  baseInput.value = p.base_url || "";
  const dl = card.querySelector("datalist");
  for (const u of (p.base_urls || [p.default_base_url].filter(Boolean))) {
    dl.appendChild(el(`<option value="${esc(u)}"></option>`));
  }
  const keyInput = card.querySelector(".key");
  keyInput.placeholder = p.has_key
    ? `已保存 ${p.key_hint || ""}（留空不修改）`.replace("  ", " ")
    : "粘贴 API Key";
  // 备用 Key：欠费 / 限流的时候，混合模式会自己换到下一把。
  // 只显示「已存几把」，不回显内容 —— 屏幕上摆一排明文 Key 太容易被人扫走。
  const keysInput = card.querySelector(".keys");
  keysInput.placeholder = Number(p.key_count || 1) > 1
    ? `已存 ${p.key_count} 把（含主 Key），要改就整行重写`
    : "贴第二把、第三把进来，主 Key 额度用完会自动换";

  // 模型下拉：常见模型直接点，不用手打字
  const pick = card.querySelector(".pick");
  const isActive = state.settings.active_provider === p.id;
  const chat = (p.chat_models && p.chat_models.length ? p.chat_models : p.models) || [];
  const rest = (p.models || []).filter((m) => !chat.includes(m));
  const addOpt = (list, label) => {
    if (!list.length) return;
    const g = el(`<optgroup label="${esc(label)}"></optgroup>`);
    for (const m of list) {
      const o = el(`<option value="${esc(m)}">${esc(m)}</option>`);
      g.appendChild(o);
    }
    pick.appendChild(g);
  };
  addOpt(chat, "对话模型");
  addOpt(rest, "生图 / 生视频");
  if (!pick.options.length) pick.appendChild(el(`<option value="">先拉取模型</option>`));
  if (isActive && state.settings.active_model) {
    const cur = state.settings.active_model;
    if (![...pick.options].some((o) => o.value === cur)) {
      pick.appendChild(el(`<option value="${esc(cur)}">${esc(cur)}（当前，不在列表）</option>`));
    }
    pick.value = cur;
  } else if (chat.length) pick.value = chat[0];
  pick.onchange = async () => {
    if (!pick.value) return;
    try {
      await setActiveModel(p.id, pick.value);
    } catch (e) { toast(e.message, true); }
  };

  const chips = card.querySelector(".models-chips");
  (p.models || []).forEach((m) => chips.appendChild(el(`<span>${esc(m)}</span>`)));
  if (p.note) chips.appendChild(el(`<span style="font-family:inherit;color:#a94f31">${esc(p.note)}</span>`));

  const actions = card.querySelector(".prov-actions");
  const save = el(`<button class="btn btn-primary btn-sm">保存</button>`);
  const test = el(`<button class="btn btn-sm">测试连接</button>`);
  const editModels = el(`<button class="btn btn-sm">编辑模型</button>`);
  const pull = el(`<button class="btn btn-sm" title="向提供商查询当前 Key 可用的模型">拉取模型</button>`);
  actions.append(save, test, editModels, pull);
  pull.onclick = async () => {
    pull.disabled = true; pull.textContent = "拉取中…";
    try {
      await refreshProviderModels(p.id);
      openPanel("models", true);
    } catch (err) {
      toast(err.message, true);
      pull.disabled = false; pull.textContent = "拉取模型";
    }
  };
  if (p.docs) actions.appendChild(el(`<a class="btn btn-sm" href="${esc(p.docs)}" target="_blank" rel="noopener">获取 Key ↗</a>`));
  if (p.custom) {
    const del = el(`<button class="btn btn-sm btn-danger">删除</button>`);
    del.onclick = async () => {
      if (!confirm("删除这个自定义提供商？")) return;
      await api("/api/providers/custom/" + p.id, { method: "DELETE" });
      await reloadProviders(); openPanel("models", true);
    };
    actions.appendChild(del);
  }

  const doSave = async (rerender = true) => {
    const payload = { provider_id: p.id, base_url: baseInput.value.trim() };
    const kv = keyInput.value.trim();
    if (kv) payload.api_key = kv;
    const kks = keysInput.value.trim();
    if (kks) payload.api_keys = kks.split(/[\s,;]+/).filter(Boolean);
    await api("/api/providers/key", { method: "POST", body: payload });
    await reloadProviders();
    toast("已保存 " + p.name);
    if (rerender) openPanel("models", true);
  };
  save.onclick = () => doSave(true);
  test.onclick = async () => {
    save.disabled = true;
    test.disabled = true; test.textContent = "测试中…";
    const model = pick.value || "";
    let done = false;
    try {
      await doSave(false);
      const r = await api("/api/providers/test", { method: "POST",
        body: { provider_id: p.id, model } });
      if (r.providers) state.providers = r.providers;
      if (r.ok) {
        done = true;
        toast((r.note ? r.note + " · " : "") + "连接成功：" + (r.text || "OK"));
      } else toast("连接失败：" + r.error, true);
    } catch (e) { toast(e.message, true); }
    finally {
      save.disabled = false; test.disabled = false; test.textContent = "测试连接";
      if (done) openPanel("models", true);
    }
  };
  editModels.onclick = async () => {
    const cur = (p.models || []).join(", ");
    const v = prompt("模型列表（逗号分隔）", cur);
    if (v === null) return;
    await api("/api/providers/models", { method: "POST", body: { provider_id: p.id, models: v.split(",").map((s) => s.trim()).filter(Boolean) } });
    await reloadProviders(); openPanel("models", true);
  };
  return card;
}

/* 自己部署的模型：微调完 / 从零训完 / 自建服务，都归到这里。
   内置那几家是「别人训练好的」，这一块解决的是「我自己训的那个怎么进来」。 */
const MODEL_PRESETS = [
  { k: "vLLM / SGLang", base: "http://127.0.0.1:8000/v1", adapter: "openai",
    tip: "微调后用它起服务：vllm serve 你的模型目录" },
  { k: "Ollama", base: "http://127.0.0.1:11434", adapter: "ollama",
    tip: "ollama create mymodel -f Modelfile" },
  { k: "LM Studio", base: "http://127.0.0.1:1234/v1", adapter: "openai",
    tip: "桌面端加载 GGUF，开本地服务" },
  { k: "远程自建", base: "https://你的域名/v1", adapter: "openai",
    tip: "公司内网或云上的自有推理服务" },
];

function customProviderCard() {
  const card = el(`<div class="card" style="border-style:dashed">
    <h3>自己部署的模型</h3>
    <p class="sub">微调完、从零训完，或者你已经在别处跑起来的模型，只要有一个 OpenAI 兼容地址就能接进来。
      只要填对 <b>地址 + 模型名</b>，它就和内置那几家一样能选、能当外援、能参与自动切换。</p>
    <div class="lib-cats" id="mPresets"></div>
    <div class="grid2">
      <div class="field"><label>名称</label><input class="input c-name" placeholder="例如 我的 Qwen 微调版" /></div>
      <div class="field"><label>ID（小写字母数字）</label><input class="input c-id" placeholder="my-finetune" /></div>
    </div>
    <div class="field"><label>Base URL</label><input class="input c-base" placeholder="http://127.0.0.1:8000/v1" /></div>
    <div class="grid2">
      <div class="field"><label>适配器</label>
        <select class="input c-adapter">
          <option value="openai">openai 兼容（vLLM / SGLang / LM Studio）</option>
          <option value="ollama">ollama</option>
          <option value="anthropic">anthropic</option>
          <option value="google">google</option>
        </select>
      </div>
      <div class="field"><label>模型名（逗号分隔）</label><input class="input c-models" placeholder="my-qwen-7b-lora" /></div>
    </div>
    <div class="field"><label>API Key（本地服务通常不用填）</label><input class="input c-key" placeholder="留空也行" /></div>
    <button class="btn btn-accent btn-sm c-add">添加并测一下</button>
    <div class="ctest" id="cTest"></div>
  </div>`);

  const box = card.querySelector("#mPresets");
  MODEL_PRESETS.forEach((p) => {
    const b = el(`<button class="lib-cat" title="${esc(p.tip)}">${esc(p.k)}</button>`);
    b.onclick = () => {
      card.querySelector(".c-base").value = p.base;
      card.querySelector(".c-adapter").value = p.adapter;
      card.querySelector(".c-base").focus();
      toast(p.tip);
    };
    box.appendChild(b);
  });

  card.querySelector(".c-add").onclick = async () => {
    const name = card.querySelector(".c-name").value.trim();
    const id = card.querySelector(".c-id").value.trim().toLowerCase();
    const models = card.querySelector(".c-models").value.split(",").map((s) => s.trim()).filter(Boolean);
    if (!name || !id) return toast("名称和 ID 必填", true);
    if (!card.querySelector(".c-base").value.trim()) return toast("Base URL 必填", true);
    if (!models.length) return toast("至少写一个模型名 —— 这是调用时真正发出去的名字", true);
    const out = card.querySelector("#cTest");
    const key = card.querySelector(".c-key").value.trim();
    out.textContent = "正在添加…";
    try {
      await api("/api/providers/custom", { method: "POST", body: {
        name, id, base_url: card.querySelector(".c-base").value.trim(),
        adapter: card.querySelector(".c-adapter").value,
        models,
      }});
      if (key) {
        await api("/api/providers/key", { method: "POST",
          body: { provider_id: id, api_key: key } });
      }
      out.textContent = "已添加，正在测一句话…";
      const t = await api("/api/providers/test", { method: "POST",
        body: { provider_id: id, model: models[0] } });
      await reloadProviders();
      if (t.ok) {
        out.textContent = `通了：它回了「${t.text || "OK"}」（${t.model || models[0]}）`;
        toast("已添加并测通");
      } else {
        out.textContent = "加进去了，但没测通：" + (t.error || "未知原因");
        toast("添加了，但没测通", true);
      }
      openPanel("models", true);
    } catch (e) {
      out.textContent = "没成：" + e.message;
      toast(e.message, true);
    }
  };
  return card;
}

async function reloadProviders() {
  const r = await api("/api/providers");
  state.providers = r.providers;
  renderModelPicker();
}

/* ---- skills ---- */
/* ------------------------------------------------------- 外部能力（MCP）
   为什么要有这一屏：内置工具是「我们想到的」，MCP 是「别人已经做好的」。
   接上一个 server 就多几十个工具，比自己实现一遍划算得多。 */
let mcpTab = "tools";     // tools = MCP 工具；agents = 外部智能体

async function panelMcp() {
  const body = $("#panelBody");
  body.innerHTML = "";
  body.appendChild(externalTabs());
  if (mcpTab === "agents") return panelBridges();
  let data = { servers: {}, tools: [], presets: [] };
  try { data = await api("/api/mcp"); } catch (e) { /* 后端没起来就展示空态 */ }

  const wrap = el(`<div class="mcp-wrap"></div>`);
  wrap.appendChild(el(`<div class="mcp-note">
    <b>MCP 是通用工具协议</b>。别人写好的 server（数据库、GitHub、浏览器、逆向分析、
    知识库、地图…）接上，智能体就能直接用，不需要改一行代码。
    <span class="mcp-hint">接入后，工具清单会出现在它的系统提示里；参数结构它自己会先查再用。</span>
  </div>`));

  /* ---- 已接入 ---- */
  const list = el(`<div class="mcp-sec"><div class="mcp-sec-t">已接入 <span id="mcpCount"></span></div></div>`);
  const grid = el(`<div class="mcp-grid" id="mcpGrid"></div>`);
  list.appendChild(grid);
  wrap.appendChild(list);

  const srv = Object.values(data.servers || {});
  list.querySelector("#mcpCount").textContent = srv.length ? `（${srv.length} 个）` : "";
  if (!srv.length) {
    grid.appendChild(el(`<div class="mcp-empty">还没有接入。从下面的推荐里点一个试试，
      最省事的是「网页抓取」和「文件系统」—— 不用 key，装完就能用。</div>`));
  }
  srv.forEach((s) => {
    const tag = s.connected ? `${s.tools} 个工具`
      : s.state === "connecting" ? "连接中…" : "未连接";
    const card = el(`<div class="mcp-card ${s.connected ? "on" : ""}">
      <div class="mcp-card-h">
        <span class="mcp-dot"></span>
        <b>${esc(s.id)}</b>
        <span class="mcp-tag">${esc(tag)}</span>
      </div>
      <div class="mcp-card-d">${esc(s.summary || "")}</div>
      ${s.connected ? "" : `<div class="mcp-why">
        <div class="mcp-why-line">${esc(s.why || "还没连")}</div>
        ${s.fix ? `<div class="mcp-fixhint">→ ${esc(s.fix)}</div>` : ""}
        ${s.error ? `<details class="mcp-raw"><summary>原始输出</summary>
          <pre>${esc(s.error.slice(0, 1200))}</pre></details>` : ""}
      </div>`}
      <div class="mcp-card-a">
        <button class="btn btn-sm ${s.kind && !s.connected ? "btn-primary" : ""}"
          data-act="${s.kind && !s.connected ? "repair" : "reconnect"}"
          data-id="${esc(s.id)}">${s.kind && !s.connected ? "修复并重连" : "重连"}</button>
        <button class="btn btn-sm" data-act="remove" data-id="${esc(s.id)}">移除</button>
      </div>
    </div>`);
    grid.appendChild(card);
  });

  /* ---- 推荐 ---- */
  const pre = el(`<div class="mcp-sec"><div class="mcp-sec-t">推荐（点一下就装）</div></div>`);
  const pg = el(`<div class="mcp-grid" id="mcpPresets"></div>`);
  pre.appendChild(pg);
  wrap.appendChild(pre);
  (data.presets || []).forEach((p) => {
    const has = !!(data.servers || {})[p.id];
    const card = el(`<div class="mcp-card ${has ? "dim" : ""}">
      <div class="mcp-card-h"><b>${esc(p.name)}</b><span class="mcp-tag">${esc(p.id)}</span></div>
      <div class="mcp-card-d">${esc(p.summary)}</div>
      <div class="mcp-card-a">
        <span class="mcp-need">需要：${esc(p.need)}</span>
        <button class="btn btn-primary btn-sm" data-act="add" data-id="${esc(p.id)}"
          ${has ? "disabled" : ""}>${has ? "已接入" : "接入"}</button>
      </div>
    </div>`);
    card.querySelector("[data-act=add]").onclick = async () => {
      const b = card.querySelector("[data-act=add]");
      b.textContent = "接入中…"; b.disabled = true;
      await mcpAdd(p);          // 首次要下载依赖，最长等 4 分钟
    };
    pg.appendChild(card);
  });

  /* ---- 手动添加 ---- */
  const man = el(`<div class="mcp-sec"><div class="mcp-sec-t">手动添加</div></div>`);
  man.appendChild(el(`<div class="mcp-form">
    <input class="input" id="mcpName" placeholder="名字（字母数字，如 fs）" />
    <input class="input" id="mcpCmd" placeholder="启动命令，如 npx -y @modelcontextprotocol/server-github" />
    <input class="input" id="mcpUrl" placeholder="或者远程地址 https://…/mcp（二选一）" />
    <button class="btn btn-primary btn-sm" id="mcpAddBtn">接入</button>
  </div>`));
  wrap.appendChild(man);

  /* ---- 工具清单 ---- */
  if ((data.tools || []).length) {
    const tools = el(`<div class="mcp-sec"><div class="mcp-sec-t">现在可用的外部工具（${data.tools.length}）</div></div>`);
    const box = el(`<div class="mcp-tools" id="mcpTools"></div>`);
    tools.appendChild(box);
    wrap.appendChild(tools);
    const bySrv = {};
    (data.tools || []).forEach((t) => { (bySrv[t.server] = bySrv[t.server] || []).push(t); });
    Object.entries(bySrv).forEach(([sid, arr]) => {
      box.appendChild(el(`<div class="mcp-tool-row"><b>${esc(sid)}</b>
        <span>${arr.map((x) => esc(x.name)).join(" · ")}</span></div>`));
    });
  }

  body.appendChild(wrap);

  // 事件
  wrap.querySelectorAll("[data-act=remove]").forEach((b) => {
    b.onclick = async () => {
      if (!confirm(`移除 ${b.dataset.id}？已经接好的工具会立刻不可用。`)) return;
      await api("/api/mcp", { method: "POST", body: { action: "remove", server: b.dataset.id } });
      panelMcp();
    };
  });
  wrap.querySelectorAll("[data-act=reconnect]").forEach((b) => {
    b.onclick = async () => {
      b.textContent = "连接中…"; b.disabled = true;
      try { await api("/api/mcp", { method: "POST", body: { action: "connect", server: b.dataset.id } }); }
      catch (e) { alert("连不上：" + e.message); }
      panelMcp();
    };
  });
  wrap.querySelectorAll("[data-act=repair]").forEach((b) => {
    b.onclick = async () => {
      const old = b.textContent;
      b.textContent = "修复中…"; b.disabled = true;
      let r = null;
      try {
        r = await api("/api/mcp", { method: "POST",
          body: { action: "repair", server: b.dataset.id } });
      } catch (e) {
        alert("修复失败：" + e.message);
      }
      if (r) {
        const steps = (r.actions || []).map((a) => `${a.ok ? "✓" : "✗"} ${a.step}`).join("\n");
        alert(`${r.output || ""}${steps ? "\n\n做了什么：\n" + steps : ""}`);
      }
      b.textContent = old;
      panelMcp();
    };
  });
  $("#mcpAddBtn").onclick = async () => {
    const name = $("#mcpName").value.trim();
    const cmd = $("#mcpCmd").value.trim();
    const url = $("#mcpUrl").value.trim();
    if (!name) return alert("先给它起个名字");
    if (!cmd && !url) return alert("命令和远程地址，至少给一个");
    const btn = $("#mcpAddBtn");
    btn.textContent = "连接中…"; btn.disabled = true;
    try {
      const r = await api("/api/mcp", { method: "POST",
        body: { action: "add", server: name, command: cmd, url } });
      if (r.ok === false) alert(r.output || "接入失败");
    } catch (e) {
      alert("接入失败：" + e.message);
    }
    panelMcp();
  };
  // 后台还在连的时候自己刷状态，用户不用反复点「重连」
  if (srv.some((s) => s.state === "connecting")) {
    setTimeout(() => {
      if (state.panel !== "mcp") return;
      const ae = document.activeElement;
      if (ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA")) return;
      panelMcp();
    }, 4000);
  }
}

/* ---- 外部智能体：CLI / HTTP / 模型端点，三种都从同一个入口叫 ---- */
function externalTabs() {
  const bar = el(`<div class="seg">
    <button data-ext="tools" class="${mcpTab === "tools" ? "active" : ""}">MCP 工具</button>
    <button data-ext="agents" class="${mcpTab === "agents" ? "active" : ""}">外部智能体</button>
  </div>`);
  bar.querySelectorAll("[data-ext]").forEach((b) => {
    b.onclick = () => { mcpTab = b.dataset.ext; panelMcp(); };
  });
  return bar;
}

function bridgeCard(x) {
  const state = x.installed ? (x.kind === "cli" ? "已装" : x.kind === "http" ? "已接" : "有 key")
                            : (x.kind === "cli" ? "没装" : "没填 key");
  const card = el(`<div class="mcp-card ${x.installed ? "on" : ""}">
    <div class="mcp-card-h">
      <span class="mcp-dot"></span><b>${esc(x.name)}</b>
      <span class="mcp-tag">${x.kind === "cli" ? "命令行" : x.kind === "http" ? "HTTP" : "模型"} · ${esc(state)}</span>
    </div>
    <div class="mcp-card-d">${esc(x.note || "")}</div>
    <div class="mcp-how"><code>${esc(x.how || "")}</code></div>
    <div class="mcp-card-a"></div>
    <div class="br-out hidden"><pre></pre></div>
  </div>`);
  const acts = card.querySelector(".mcp-card-a");
  const out = card.querySelector(".br-out");
  const pre = out.querySelector("pre");

  const shoot = async (task, learn) => {
    out.classList.remove("hidden");
    pre.textContent = learn ? "让它干一遍，然后整理成技能…（最长 4 分钟）" : "叫它干活…";
    const target = x.kind + ":" + x.id;
    try {
      const r = await api(learn ? "/api/bridges/learn" : "/api/bridges/ask", {
        method: "POST",
        body: learn ? { bridge: target, task, timeout: 240 }
                    : { bridge: target, prompt: task, timeout: 180 },
      });
      if (learn) {
        pre.textContent = `已存成技能：${r.skill_id}（标记为未验证，先自己跑通一次）\n\n${r.preview || ""}`;
        toast("已存成技能：" + r.skill_id);
      } else {
        pre.textContent = (r.text || "（它没回正文）") + `\n\n— ${r.name} · ${r.seconds}s`;
      }
    } catch (e) {
      pre.textContent = "没成：" + e.message;
    }
  };

  const mkBtn = (label, cls, fn) => {
    const b = el(`<button class="btn btn-sm ${cls || ""}">${esc(label)}</button>`);
    b.onclick = fn;
    return b;
  };

  if (x.kind === "model" && !x.installed) {
    acts.appendChild(el(`<span class="mcp-need">先去填 key</span>`));
    acts.appendChild(mkBtn("去「模型与密钥」", "btn-primary", () => openPanel("models", true)));
    return card;
  }

  if (x.kind === "cli" && !x.installed) {
    acts.appendChild(el(`<span class="mcp-need">装在本机后自动认出来</span>`));
    if (x.docs) {
      const a = el(`<a class="btn btn-sm btn-primary" target="_blank" rel="noopener">安装说明</a>`);
      a.href = x.docs;
      acts.appendChild(a);
    }
    acts.appendChild(mkBtn("改命令行", "", async () => {
      const v = prompt(`调用 ${x.name} 的命令（要有 {prompt} 占位）`, x.how || "");
      if (v == null) return;
      try {
        await api("/api/bridges/argv", { method: "POST", body: { bridge: x.id, command: v } });
        toast("命令行已保存");
        panelMcp();
      } catch (e) { toast(e.message, true); }
    }));
    return card;
  }

  acts.appendChild(mkBtn("试一句", "btn-primary", async () => {
    const task = prompt(`让 ${x.name} 干什么？（会给它原话，不加我们的系统提示）`,
                        "用三句话说清你能做什么");
    if (!task) return;
    await shoot(task, false);
  }));
  acts.appendChild(mkBtn("让它学成技能", "", async () => {
    const task = prompt(`让它做一件具体的事，我们把过程整理成技能`, "");
    if (!task) return;
    await shoot(task, true);
  }));
  if (x.kind === "cli") {
    acts.appendChild(mkBtn("改命令行", "", async () => {
      const v = prompt(`调用 ${x.name} 的命令（要有 {prompt} 占位）`, x.how || "");
      if (v == null) return;
      try {
        await api("/api/bridges/argv", { method: "POST", body: { bridge: x.id, command: v } });
        toast("命令行已保存");
        panelMcp();
      } catch (e) { toast(e.message, true); }
    }));
  }
  if (x.custom) {
    acts.appendChild(mkBtn("移除", "", async () => {
      if (!confirm(`移除 ${x.name}？它只是从列表里删掉，本机装的程序不会被动。`)) return;
      await api("/api/bridges/custom", { method: "POST", body: { action: "remove", id: x.id } });
      panelMcp();
    }));
  }
  return card;
}

async function panelBridges() {
  const body = $("#panelBody");
  let d = { cli: [], models: [], http: [], summary: "" };
  try { d = await api("/api/bridges"); }
  catch (e) {
    body.appendChild(el(`<div class="mcp-empty">读不到外部智能体：${esc(e.message)}</div>`));
    return;
  }

  body.appendChild(el(`<div class="mcp-note">
    <b>让别的智能体替你干活。</b>它先干一遍，我们把过程整理成技能存下来 ——
    下次同类任务不用再叫它，这就是「学会」的具体做法。
    <span class="mcp-hint">能不能用不靠猜：命令行是真去 PATH 里找的，模型端点是有 key 才算。
    没装的会直接说「没装」，不会假装调用了。</span>
  </div>`));

  const all = [...(d.cli || []), ...(d.http || []), ...(d.models || [])];
  const ready = all.filter((x) => x.installed);
  const cliMissing = (d.cli || []).filter((x) => !x.installed);
  const modelMissing = (d.models || []).filter((x) => !x.installed);

  const sec = (title, items, hint) => {
    if (!items.length) return;
    const wrap = el(`<div class="mcp-sec"><div class="mcp-sec-t">${esc(title)}</div>
      ${hint ? `<div class="mcp-sub">${esc(hint)}</div>` : ""}</div>`);
    const grid = el(`<div class="mcp-grid"></div>`);
    items.forEach((x) => grid.appendChild(bridgeCard(x)));
    wrap.appendChild(grid);
    body.appendChild(wrap);
  };

  sec("现在就能叫它干活", ready, ready.length ? "" :
      "一个都还没有。下面装个命令行，或者去「模型与密钥」填一家的 key。");
  sec("装了就能用（本机没找到）", cliMissing,
      "这些是独立程序，装完重启这个页面就会自动变成「已装」。");
  sec("有 key 就能用", modelMissing, "不想装任何程序，走接口最省事。");

  // ---- 接我自己的 ----
  const mine = el(`<div class="mcp-sec"><div class="mcp-sec-t">接我自己的智能体</div>
    <div class="mcp-sub">自己写的 agent、公司内部服务、别的框架 —— 两种接法：
      命令行（命令里留 <code>{prompt}</code>）或 HTTP（OpenAI 兼容 / 纯文本都行）。</div>
  </div>`);
  const form = el(`<div class="mcp-form">
    <input class="input" id="brName" placeholder="名字，例如：我们公司的客服 bot" />
    <select class="input" id="brKind">
      <option value="cli">命令行程序</option>
      <option value="http">HTTP 接口</option>
    </select>
    <input class="input" id="brCmd" placeholder="命令行，例如：my-agent --task {prompt}" />
    <input class="input hidden" id="brUrl" placeholder="接口地址，例如 http://127.0.0.1:8000/v1/chat/completions" />
    <input class="input hidden" id="brModel" placeholder="模型名（HTTP 可选）" />
    <button class="btn btn-primary btn-sm" id="brAdd">接上</button>
  </div>`);
  mine.appendChild(form);
  body.appendChild(mine);

  const kindSel = form.querySelector("#brKind");
  const sync = () => {
    const http = kindSel.value === "http";
    form.querySelector("#brCmd").classList.toggle("hidden", http);
    form.querySelector("#brUrl").classList.toggle("hidden", !http);
    form.querySelector("#brModel").classList.toggle("hidden", !http);
  };
  kindSel.onchange = sync;
  form.querySelector("#brAdd").onclick = async () => {
    const payload = {
      action: "add",
      name: form.querySelector("#brName").value.trim(),
      kind: kindSel.value,
    };
    if (kindSel.value === "http") {
      payload.url = form.querySelector("#brUrl").value.trim();
      payload.model = form.querySelector("#brModel").value.trim();
    } else {
      payload.command = form.querySelector("#brCmd").value.trim();
    }
    try {
      const r = await api("/api/bridges/custom", { method: "POST", body: payload });
      toast(`已接上：${r.item.name}`);
      panelMcp();
    } catch (e) { toast(e.message, true); }
  };
}

async function mcpAdd(p) {
  let cmd = p.command || "";
  // 带占位符的要问一下用户，否则命令里会留一个字面量 {dir}
  if (cmd.includes("{dir}") || cmd.includes("{db}")) {
    const box = /\{dir\}/.test(cmd) ? "允许访问哪个目录？（绝对路径）" : "数据库文件路径？（要已存在）";
    const v = prompt(box, "");
    if (!v) return;
    cmd = cmd.replace("{dir}", `"${v}"`).replace("{db}", `"${v}"`);
  }
  try {
    const r = await api("/api/mcp", { method: "POST",
      body: { action: "add", server: p.id, command: cmd, env: p.env || {},
              summary: p.summary } });
    if (r.ok === false) {
      // 不再只贴一坨 npm 日志：先说为什么，再说下一步
      alert(`${r.why ? r.why + "\n\n" : ""}${r.output || "连不上"}`);
    }
  } catch (e) {
    alert("接入失败：" + e.message);
  }
  panelMcp();
}

function panelSkills() {
  const body = $("#panelBody");
  body.innerHTML = "";
  const cats = [...new Set(state.skills.map((s) => s.category))];
  // 没有搜索时也得有东西看 —— 官方库先摆出来，这是「技能库」该有的样子
  body.appendChild(skillLibCard());
  body.appendChild(el(`<div class="gh-panel">
    <div class="gh-head"><b>GitHub 技能市场</b><span>搜仓库 → 直接装里面的 SKILL.md</span>
      <button class="gh-token" id="ghTokenBtn">填 Token 提升额度</button></div>
    <div class="gh-search">
      <input class="input" id="ghSearch" placeholder="搜技能仓库，例如 claude skills / tdd / 数据分析" />
      <button class="btn btn-primary btn-sm" id="ghGo">搜索</button>
    </div>
    <div class="gh-results" id="ghResults"><div class="gh-state">安装时只读取仓库里的 SKILL.md 文本，不执行任何下载下来的代码。</div></div>
    <div class="gh-url">
      <input class="input" id="ghUrl" placeholder="或粘贴仓库地址 / SKILL.md 直链" />
      <button class="btn btn-sm" id="ghInstallUrl">安装</button>
    </div>
  </div>`));
  const bar = el(`<div class="row" style="margin-bottom:12px;gap:8px">
    <input class="input" id="skillSearch" placeholder="搜索技能…" style="flex:1" />
    <button class="btn btn-sm" id="skillFromSession">从会话生成</button>
    <button class="btn btn-sm" id="skillNew">+ 新建</button></div>`);
  body.appendChild(bar);
  $("#ghGo").onclick = () => ghSearch();
  $("#ghSearch").onkeydown = (e) => { if (e.key === "Enter") ghSearch(); };
  $("#ghInstallUrl").onclick = () => installFromUrl();
  $("#ghTokenBtn").onclick = ghTokenModal;
  $("#skillFromSession").onclick = pickSessionForSkill;
  const filters = el(`<div class="row" style="gap:6px;flex-wrap:wrap;margin-bottom:14px"></div>`);
  const mk = (label, cat) => {
    const b = el(`<button class="chip">${esc(label)}</button>`);
    b.onclick = () => { $$("#panelBody .chip").forEach((x) => x.style.background = ""); b.style.background = "#f8eae3"; renderSkillGrid(cat, $("#skillSearch").value); };
    return b;
  };
  filters.appendChild(mk("全部", ""));
  cats.forEach((c) => filters.appendChild(mk(c, c)));
  body.appendChild(filters);
  const grid = el(`<div class="skill-grid" id="skillGrid"></div>`);
  body.appendChild(grid);
  renderSkillGrid("", "");
  $("#skillSearch").oninput = (e) => renderSkillGrid("", e.target.value);
  $("#skillNew").onclick = newSkillModal;
}

/* ---- 官方技能库入口 ----
   面板里只放一个入口，不进列表：一万五千多条要分类、要翻页、要看仓库，
   右侧浮层摆不下 —— 那是「看不见」，不是「方便」。整页在 /skills。 */
function skillLibCard() {
  const card = el(`<div class="card">
    <div class="prov-head">
      <svg viewBox="0 0 24 24" class="ico" style="width:16px;height:16px;color:#726e66"><path d="M4 5.5h7v6H4zM13 5.5h7v6h-7zM4 13.5h7v6H4zM13 13.5h7v6h-7z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>
      <span class="nm">官方技能库</span>
      <span class="meta" id="libMeta">正在读…</span>
    </div>
    <p class="sub" style="margin:2px 0 10px">按分类摆好的开源项目：精选的逐条看过仓库，
      收录的来自公开索引。整页打开，能分类逛、能翻页、能看仓库再决定装不装。</p>
    <button class="btn btn-primary" id="libOpen">打开技能库（整页）→</button>
  </div>`);
  const meta = card.querySelector("#libMeta");
  const btn = card.querySelector("#libOpen");
  btn.onclick = openSkillsPage;
  api("/api/skills/cats").then((d) => {
    const picked = d.picked_total || 0;
    const all = d.official_total || 0;
    meta.textContent = `精选 ${picked} · 收录 ${all - picked} · ${(d.cats || []).length} 个分类`;
  }).catch(() => { meta.textContent = "目录暂时读不到"; });
  return card;
}
function renderSkillGrid(cat, q) {
  const grid = $("#skillGrid"); if (!grid) return;
  grid.innerHTML = "";
  q = (q || "").toLowerCase();
  const list = state.skills.filter((s) =>
    (!cat || s.category === cat) &&
    (!q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q) || s.tags.join(" ").toLowerCase().includes(q)));
  if (!list.length) { grid.innerHTML = `<div class="empty">没有匹配的技能</div>`; return; }
  for (const s of list) {
    const card = el(`<div class="skill-card">
      <h4></h4><p></p>
      <div class="skill-foot"><span class="cat"></span><span class="tag">${s.chars} 字</span><div class="switch ${s.active ? "on" : ""}"></div></div>
    </div>`);
    card.querySelector("h4").textContent = s.name;
    card.querySelector("p").textContent = s.description || "（无描述）";
    card.querySelector(".cat").textContent = s.category;
    card.querySelector(".switch").onclick = async () => {
      const r = await api("/api/skills/toggle", { method: "POST", body: { id: s.id } });
      s.active = r.active.includes(s.id);
      card.querySelector(".switch").classList.toggle("on", s.active);
      updateSkillChip();
    };
    card.onclick = (e) => { if (!e.target.classList.contains("switch")) skillDetail(s.id); };
    grid.appendChild(card);
  }
}
/* ---- github marketplace ---- */
function fmtStars(n) {
  n = Number(n) || 0;
  return n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, "") + "k" : String(n);
}
async function ghSearch() {
  const q = $("#ghSearch").value.trim();
  const box = $("#ghResults");
  box.innerHTML = `<div class="gh-state"><span class="spin"></span>正在搜索 GitHub…</div>`;
  try {
    const r = await api("/api/skills/market?q=" + encodeURIComponent(q));
    renderGhResults(r.results || []);
  } catch (e) {
    box.innerHTML = `<div class="gh-state">搜索失败：${esc(e.message)}</div>`;
  }
}
function renderGhResults(items) {
  const box = $("#ghResults");
  if (!box) return;
  box.innerHTML = "";
  if (!items.length) {
    box.innerHTML = `<div class="gh-state">没搜到像技能仓库的结果。换个关键词，或直接把仓库地址粘到下面。</div>`;
    return;
  }
  for (const it of items) {
    const row = el(`<div class="gh-item">
      <div class="gh-main"><b></b><p></p></div>
      <div class="gh-meta">★ ${fmtStars(it.stars)}<br>${esc(it.updated || "")}</div>
      <button class="btn btn-sm">安装</button>
    </div>`);
    row.querySelector("b").textContent = it.repo;
    row.querySelector("b").title = it.url || it.repo;
    row.querySelector("p").textContent = it.description || "（无描述）";
    const btn = row.querySelector("button");
    btn.onclick = () => installRepo(it.repo, btn);
    box.appendChild(row);
  }
}
async function installRepo(repo, btn) {
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.innerHTML = `<span class="spin"></span>安装中`; }
  try {
    const r = await api("/api/skills/install", { method: "POST", body: { repo } });
    state.skills = r.skills;
    updateSkillChip();
    toast(`已从 ${r.repo} 安装 ${r.installed.length} 个技能` + (r.skipped && r.skipped.length ? `，跳过 ${r.skipped.length} 个` : ""));
    openPanel("skills", true);
  } catch (e) {
    toast(e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}
async function installFromUrl() {
  const url = $("#ghUrl").value.trim();
  if (!url) return toast("粘一个仓库地址或 SKILL.md 直链", true);
  if (/github\.com\/[^/]+\/[^/]+/i.test(url) && !/\.md(\?|$)/i.test(url)) {
    return installRepo(url, $("#ghInstallUrl"));
  }
  const btn = $("#ghInstallUrl");
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span>安装中`;
  try {
    const r = await api("/api/skills/install-url", { method: "POST", body: { url } });
    state.skills = r.skills;
    updateSkillChip();
    toast(`已安装：${r.installed[0].name}`);
    openPanel("skills", true);
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false; btn.textContent = "安装";
  }
}
function ghTokenModal() {
  const box = $("#modalBox");
  box.className = "modal";
  box.innerHTML = `<h3>GitHub Token（可选）</h3>
    <p class="sub">不填也能用，匿名每小时只能搜 60 次；填一个只读 token 可到 5000 次。Token 只保存在本机设置里。</p>
    <div class="field"><label>Personal access token</label><input class="input" id="ghTk" type="password" placeholder="ghp_…（没有就留空）" /></div>
    <div class="modal-foot"><button class="btn" id="ghTkCancel">取消</button><button class="btn btn-accent" id="ghTkSave">保存</button></div>`;
  $("#ghTkCancel").onclick = () => $("#modalMask").classList.add("hidden");
  $("#ghTkSave").onclick = async () => {
    try {
      const v = $("#ghTk").value.trim();
      const r = await api("/api/settings", { method: "POST", body: v ? { github_token: v } : {} });
      state.settings = r.settings;
      $("#modalMask").classList.add("hidden");
      toast(v ? "已保存 GitHub Token" : "未修改");
    } catch (e) { toast(e.message, true); }
  };
  $("#modalMask").classList.remove("hidden");
}

/* ---- session -> skill ---- */
function pickSessionForSkill() {
  if (!state.sessions.length) return toast("还没有会话，先聊一轮再来", true);
  const box = $("#modalBox");
  box.className = "modal";
  box.innerHTML = `<h3>从会话生成技能</h3>
    <p class="sub">选一次干得不错的会话，把它蒸馏成一份可复用的操作手册。</p>
    <div class="field"><label>会话</label><select class="input" id="lsPick"></select></div>
    <div class="row" style="gap:8px;margin-bottom:4px">
      <input type="checkbox" id="lsUseModel" checked />
      <label for="lsUseModel" style="font-size:12px;color:var(--muted)">用当前模型总结（关掉则用固定模板，不花 token）</label>
    </div>
    <div class="modal-foot"><button class="btn" id="lsCancel">取消</button><button class="btn btn-accent" id="lsGo">开始蒸馏</button></div>`;
  const sel = box.querySelector("#lsPick");
  for (const s of state.sessions) {
    sel.appendChild(el(`<option value="${s.id}">${esc(s.title || "对话")}</option>`));
  }
  $("#lsCancel").onclick = () => $("#modalMask").classList.add("hidden");
  $("#lsGo").onclick = () => openLearnModal(sel.value, $("#lsUseModel").checked);
  $("#modalMask").classList.remove("hidden");
}
async function openLearnModal(sessionId, useModel = true) {
  const box = $("#modalBox");
  box.className = "modal learn-box";
  box.innerHTML = `<h3>正在蒸馏这个会话…</h3><p class="sub">把它整理成可复用的技能手册</p>
    <div class="gh-state"><span class="spin"></span>正在读对话记录并总结，通常几秒到十几秒。</div>`;
  $("#modalMask").classList.remove("hidden");
  let pv;
  try {
    pv = await api("/api/skills/preview-from-session", {
      method: "POST", body: { session_id: sessionId, use_model: !!useModel },
    });
  } catch (e) {
    box.innerHTML = `<h3>生成失败</h3><p class="sub">${esc(e.message)}</p>
      <div class="modal-foot"><button class="btn" id="lmClose">关闭</button></div>`;
    box.querySelector("#lmClose").onclick = () => $("#modalMask").classList.add("hidden");
    return;
  }
  box.innerHTML = `<h3>${pv.used_model ? "模型蒸馏完成" : "模板生成（未调用模型）"}</h3>
    <p class="sub">${pv.messages} 条消息 · 可以先改名字和正文再保存</p>
    ${pv.warning ? `<div class="learn-warn">${esc(pv.warning)}</div>` : ""}
    <div class="grid2">
      <div class="field"><label>技能名称</label><input class="input" id="lmName" /></div>
      <div class="field"><label>ID（小写，可改）</label><input class="input" id="lmId" /></div>
    </div>
    <div class="field"><label>一句话描述（会注入系统提示）</label><input class="input" id="lmDesc" /></div>
    <div class="field"><label>正文</label><textarea class="md-edit" id="lmBody"></textarea></div>
    <div class="modal-foot">
      <button class="btn" id="lmCancel">取消</button>
      <button class="btn" id="lmTemplate">改用模板</button>
      <button class="btn btn-accent" id="lmSave">保存并启用</button>
    </div>`;
  $("#lmName").value = pv.name || "";
  $("#lmId").value = pv.suggested_id || "";
  $("#lmDesc").value = pv.description || "";
  $("#lmBody").value = pv.body || "";
  $("#lmCancel").onclick = () => $("#modalMask").classList.add("hidden");
  $("#lmTemplate").onclick = () => openLearnModal(sessionId, false);
  $("#lmSave").onclick = async () => {
    const id = $("#lmId").value.trim();
    const body = $("#lmBody").value;
    if (!id) return toast("ID 不能为空", true);
    if (!body.trim()) return toast("正文不能为空", true);
    try {
      await api("/api/skills/save", { method: "POST", body: {
        id, name: $("#lmName").value.trim() || id,
        description: $("#lmDesc").value.trim(), tags: "learned,auto",
        category: "learned", body,
      }});
      const r = await api("/api/skills");
      state.skills = r.skills;
      if (!r.active.includes(id)) {
        const t = await api("/api/skills/toggle", { method: "POST", body: { id } });
        state.skills.forEach((x) => (x.active = t.active.includes(x.id)));
      }
      updateSkillChip();
      $("#modalMask").classList.add("hidden");
      if (state.panel === "skills") openPanel("skills", true);
      toast("技能已保存并启用");
    } catch (e) { toast(e.message, true); }
  };
  $("#modalMask").classList.remove("hidden");
}

async function skillDetail(id) {
  const s = await api("/api/skills/" + id);
  const box = $("#modalBox");
  box.innerHTML = `<h3></h3><p class="sub"></p><div class="body"></div>
    <div class="modal-foot"><button class="btn" id="mClose">关闭</button></div>`;
  box.querySelector("h3").textContent = s.name;
  box.querySelector(".sub").textContent = `${s.category} · ${s.tags.join(", ") || "无标签"}`;
  box.querySelector(".body").textContent = s.body;
  $("#mClose").onclick = () => $("#modalMask").classList.add("hidden");
  $("#modalMask").classList.remove("hidden");
}
function newSkillModal() {
  const box = $("#modalBox");
  box.innerHTML = `<h3>新建技能</h3><p class="sub">保存后会出现在技能库中</p>
    <div class="grid2">
      <div class="field"><label>ID</label><input class="input" id="ns-id" placeholder="my-skill" /></div>
      <div class="field"><label>名称</label><input class="input" id="ns-name" placeholder="我的技能" /></div>
    </div>
    <div class="field"><label>描述</label><input class="input" id="ns-desc" placeholder="一句话说明它做什么" /></div>
    <div class="field"><label>标签（逗号分隔）</label><input class="input" id="ns-tags" placeholder="writing, analysis" /></div>
    <div class="field"><label>正文（操作手册）</label><textarea class="input" id="ns-body" style="min-height:180px" placeholder="写得越具体，智能体执行越稳。"></textarea></div>
    <div class="modal-foot"><button class="btn" id="ns-cancel">取消</button><button class="btn btn-accent" id="ns-save">保存</button></div>`;
  $("#ns-cancel").onclick = () => $("#modalMask").classList.add("hidden");
  $("#ns-save").onclick = async () => {
    try {
      await api("/api/skills/save", { method: "POST", body: {
        id: $("#ns-id").value.trim(), name: $("#ns-name").value.trim(),
        description: $("#ns-desc").value.trim(), tags: $("#ns-tags").value.trim(),
        body: $("#ns-body").value,
      }});
      const r = await api("/api/skills");
      state.skills = r.skills;
      $("#modalMask").classList.add("hidden");
      openPanel("skills", true); toast("技能已保存");
    } catch (e) { toast(e.message, true); }
  };
  $("#modalMask").classList.remove("hidden");
}

/* ---- training ---- */
/* 原则：客户只给 AI 取个名字，什么时候练、怎么练由系统自己定。
   所有轮询只更新已有节点的文本，绝不整块重建 DOM —— 否则每 3 秒闪一次。 */

function relTime(ts) {
  if (!ts) return "还没练过";
  const d = Math.max(0, Date.now() / 1000 - ts);
  if (d < 90) return "刚刚";
  if (d < 3600) return Math.round(d / 60) + " 分钟前";
  if (d < 86400) return Math.round(d / 3600) + " 小时前";
  return Math.round(d / 86400) + " 天前";
}

function setText(node, text) {
  const n = typeof node === "string" ? $(node) : node;
  if (n && n.textContent !== text) n.textContent = text;
}

function applyBrand() {
  const h = document.querySelector(".brand-text h1");
  const name = (state.settings && state.settings.ai_name) || "AIselfagent";
  if (h && h.textContent !== name) h.textContent = name;
}

async function panelTraining() {
  const body = $("#panelBody");
  body.innerHTML = `<div class="empty">加载中…</div>`;
  let auto, runs, setup;
  try {
    [auto, runs, setup] = await Promise.all([
      api("/api/training/auto"), api("/api/training/runs"), api("/api/training/setup"),
    ]);
  } catch (e) {
    body.innerHTML = `<div class="empty">${esc(e.message || "训练面板加载失败")}</div>`;
    return;
  }
  state.trainingAuto = auto;
  state.trainingBusy = false;
  body.innerHTML = "";

  const root = el(`<div id="trainRoot"></div>`);
  body.appendChild(root);

  const card = el(`<div class="card ai-card">
    <div class="ai-head">
      <div class="ai-who">
        <div class="ai-name" id="aiNameShow"></div>
        <div class="ai-reason" id="aiReason"></div>
      </div>
      <div class="ai-side">
        <span class="tag" id="aiTag"></span>
        <div class="switch" id="autoSw" title="自动训练总开关"></div>
      </div>
    </div>
    <div class="name-row">
      <input class="input" id="aiNameInput" maxlength="24" autocomplete="off" placeholder="给它取个名字，比如「小满」" />
      <button class="btn btn-sm btn-accent" id="aiNameSave">保存名字</button>
    </div>
    <div class="setup-grid" id="aiPills"></div>
    <div class="ai-actions">
      <button class="btn btn-accent btn-sm" id="btnTrainNow">现在练一次</button>
      <button class="btn btn-sm" id="btnExport">导出训练数据</button>
      <span class="faint">平时不用管：攒够经验，它自己选方式、自己在后台练</span>
    </div>
  </div>`);
  root.appendChild(card);
  const aiPills = card.querySelector("#aiPills");
  for (let i = 0; i < 4; i++) aiPills.appendChild(el(`<span class="setup-pill"></span>`));

  const runsCard = el(`<div class="card"><h3>训练记录</h3>
    <p class="sub">每一轮练完都留在这里，点「日志」可以看过程</p>
    <div id="runsList"></div>
    <button class="btn btn-sm hidden" id="runsMore" style="margin-top:2px"></button></div>`);
  root.appendChild(runsCard);

  const adv = el(`<details class="card adv" id="advCard">
    <summary>高级 · 训练环境与数据</summary>
    <div class="adv-body">
      <p class="sub" id="setupPlan"></p>
      <div class="setup-grid" id="setupPills"></div>
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <button class="btn btn-sm" id="btnSetup">装训练环境</button>
        <button class="btn btn-sm" id="btnSetupLog">看安装日志</button>
        <button class="btn btn-sm btn-danger hidden" id="btnSetupStop">取消安装</button>
      </div>
      <div class="setup-log hidden" id="setupLog"></div>
    </div>
  </details>`);
  root.appendChild(adv);
  const setupPills = adv.querySelector("#setupPills");
  for (let i = 0; i < 6; i++) setupPills.appendChild(el(`<span class="setup-pill"></span>`));

  const nameInput = card.querySelector("#aiNameInput");
  nameInput.value = auto.name || "";
  card.querySelector("#aiNameSave").onclick = async () => {
    const name = (nameInput.value || "").trim().slice(0, 24);
    if (!name) return toast("先给它取个名字", true);
    try {
      const r = await api("/api/settings", { method: "POST", body: { ai_name: name } });
      state.settings = r.settings;
      state.trainingAuto.name = name;
      applyBrand();
      paintAuto(state.trainingAuto);
      toast(`好，以后它叫「${name}」`);
    } catch (e) { toast(e.message, true); }
  };
  nameInput.onkeydown = (ev) => { if (ev.key === "Enter") card.querySelector("#aiNameSave").click(); };

  card.querySelector("#autoSw").onclick = async () => {
    const on = !state.trainingAuto.enabled;
    try {
      const r = await api("/api/settings", { method: "POST", body: { auto_train: on } });
      state.settings = r.settings;
      state.trainingAuto.enabled = on;
      paintAuto(state.trainingAuto);
      toast(on ? "已开启：以后它自己练" : "已关闭自动训练");
    } catch (e) { toast(e.message, true); }
  };

  card.querySelector("#btnTrainNow").onclick = async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = "准备中…";
    try {
      const r = await api("/api/training/auto/run", { method: "POST", body: {} });
      if (r.ok) toast(`「${(r.plan && r.plan.name) || "它"}」开始训练了`);
      else if (r.installing) toast("训练环境在后台安装，装好会自动开练");
      else toast(r.skipped || r.error || "现在还练不了", true);
      await refreshTraining();
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; btn.textContent = old; }
  };

  card.querySelector("#btnExport").onclick = async () => {
    try {
      const r = await api("/api/training/export", { method: "POST", body: {} });
      toast(`已整理 ${r.pairs} 条训练样本`);
      await refreshTraining();
    } catch (e) { toast(e.message, true); }
  };

  adv.querySelector("#btnSetup").onclick = async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    try {
      await api("/api/training/setup/start", { method: "POST", body: { kind: "auto" } });
      adv.querySelector("#setupLog").classList.remove("hidden");
      toast("开始安装，进度会显示在下面");
      await syncSetupCard();
    } catch (e) { toast(e.message, true); btn.disabled = false; }
  };
  adv.querySelector("#btnSetupStop").onclick = async () => {
    try { await api("/api/training/setup/stop", { method: "POST", body: {} }); toast("已请求取消"); }
    catch (e) { toast(e.message, true); }
    setTimeout(syncSetupCard, 500);
  };
  adv.querySelector("#btnSetupLog").onclick = () =>
    adv.querySelector("#setupLog").classList.toggle("hidden");
  adv.addEventListener("toggle", () => { if (adv.open) syncSetupCard(); });

  state.trainingRuns = runs.runs || [];
  runsCard.querySelector("#runsMore").onclick = () => {
    state.runsExpanded = !state.runsExpanded;
    renderRuns(state.trainingRuns || []);
  };

  paintAuto(auto);
  applySetup(setup);
  renderRuns(state.trainingRuns);

  if (state.poll) clearInterval(state.poll);
  state.poll = setInterval(refreshTraining, 3000);
}

function paintAuto(a) {
  if (!a) return;
  setText("#aiNameShow", a.name || "AIselfagent");
  setText("#aiReason", a.reason || "");
  const tag = $("#aiTag");
  if (tag) {
    const label = a.running ? "训练中" : a.kind === "wait" ? "在攒经验" : "准备开练";
    const cls = a.running ? "tag warn" : a.kind === "wait" ? "tag" : "tag ok";
    if (tag.textContent !== label) tag.textContent = label;
    if (tag.className !== cls) tag.className = cls;
  }
  const sw = $("#autoSw");
  if (sw) sw.classList.toggle("on", !!a.enabled);

  const box = $("#aiPills");
  if (box) {
    const last = a.last && a.last.run_id
      ? `${a.last.kind === "from_scratch" ? "tiny 模型" : (a.last.base || "LoRA")} · ${relTime(a.last.ts)}`
      : "还没练过";
    const rows = [
      ["经验", `${a.total || 0} 条`, ""],
      ["待学", a.next_in > 0 ? `再攒 ${a.next_in} 条` : "够了", a.next_in > 0 ? "" : "ok"],
      ["方式", a.label || "等数据", ""],
      ["上次", last, ""],
    ];
    [...box.children].forEach((n, i) => {
      const r = rows[i] || ["", "", ""];
      const text = r[0] ? `${r[0]} · ${r[1]}` : "";
      if (n.textContent !== text) n.textContent = text;
      const want = "setup-pill" + (r[2] ? " " + r[2] : "");
      if (n.className !== want) n.className = want;
    });
  }

  const inp = $("#aiNameInput");
  if (inp && document.activeElement !== inp && inp.value !== (a.name || "")) inp.value = a.name || "";
}

async function refreshTraining() {
  if (state.panel !== "training" || !$("#trainRoot")) return;
  if (state.trainingBusy) return;
  state.trainingBusy = true;
  try {
    const [auto, runs] = await Promise.all([api("/api/training/auto"), api("/api/training/runs")]);
    state.trainingAuto = auto;
    state.trainingRuns = runs.runs || [];
    paintAuto(auto);
    renderRuns(state.trainingRuns);
    if (state.setupRunning) await syncSetupCard();
  } catch (e) {
    /* 网络抖一下不打扰用户，下一轮自己恢复 */
  } finally {
    state.trainingBusy = false;
  }
}

function applySetup(st) {
  if (!st) return;
  state.setupReady = !!st.ready;
  const stateNow = (st.state || {}).status;
  state.setupRunning = ["starting", "running", "cancelling"].includes(stateNow);
  const venv = st.venv || {};
  const torch = st.torch || {};
  const gpu = st.gpu || {};
  const wsl = st.wsl || {};
  const box = $("#setupPills");
  if (box) {
    const rows = [
      [`venv · ${venv.exists ? "已创建" : "未创建"}`, venv.exists ? "ok" : "warn"],
      [`PyTorch · ${torch.version || "未安装"}`, torch.version ? "ok" : "warn"],
      gpu.present ? [`显卡 · ${gpu.name} ${gpu.vram_gb}GB`, gpu.vram_gb >= 6 ? "ok" : "warn"]
        : ["显卡 · 无 NVIDIA 显卡", "warn"],
      [`模式 · ${st.plan === "cuda" ? "CUDA" : "CPU"}`, st.plan === "cuda" ? "ok" : ""],
      [`磁盘 · ${st.disk_free_gb}GB 可用`, st.disk_free_gb > 6 ? "ok" : "warn"],
      [`WSL · ${wsl.available ? "已安装" : "未装（不影响）"}`, wsl.available ? "ok" : ""],
    ];
    [...box.children].forEach((n, i) => {
      const r = rows[i] || ["", ""];
      if (n.textContent !== r[0]) n.textContent = r[0];
      const want = r[1] ? "setup-pill " + r[1] : "setup-pill";
      if (n.className !== want) n.className = want;
    });
  }
  const plan = $("#setupPlan");
  if (plan) {
    const err = (st.state || {}).error;
    setText(plan, state.setupRunning ? ((st.state || {}).step || "安装中…")
      : err ? "上次失败：" + err
      : st.ready ? "依赖已就绪，可以随时开练。" : (st.plan_note || ""));
  }
  const log = $("#setupLog");
  if (log && st.log_tail && log.textContent !== st.log_tail) {
    log.textContent = st.log_tail;
    log.scrollTop = log.scrollHeight;
  }
  if (log && (state.setupRunning || stateNow === "failed")) log.classList.remove("hidden");
  const btn = $("#btnSetup");
  if (btn) {
    btn.disabled = state.setupRunning;
    setText(btn, state.setupRunning ? "正在安装…" : st.ready ? "重新安装 / 修复" : "装训练环境");
  }
  const stop = $("#btnSetupStop");
  if (stop) stop.classList.toggle("hidden", !state.setupRunning);
}

async function syncSetupCard() {
  try { applySetup(await api("/api/training/setup")); } catch (e) {}
}

const RUN_LABEL = { running: "运行中", completed: "练好了", failed: "失败", stopped: "已停止", interrupted: "已中断", unknown: "未知" };

function makeRunRow(r) {
  const row = el(`<div class="run-row" data-run="${esc(r.id)}">
    <span class="tag"></span>
    <span class="run-name" style="flex:1"></span>
    <span class="run-prog"></span>
    <button class="btn btn-sm hidden" data-a="chat">用它聊天</button>
    <button class="btn btn-sm" data-a="log">日志</button>
    <button class="btn btn-sm btn-danger" data-a="stop">停止</button>
  </div>`);
  const logBox = el(`<div class="run-log hidden"></div>`);
  let open = false;
  row.querySelector('[data-a="log"]').onclick = async () => {
    open = !open;
    logBox.classList.toggle("hidden", !open);
    if (!open) return;
    try {
      const st = await api("/api/training/status?id=" + encodeURIComponent(r.id));
      logBox.textContent = st.log_tail || "（暂无日志）";
      logBox.scrollTop = logBox.scrollHeight;
    } catch (e) { logBox.textContent = "日志读取失败：" + e.message; }
  };
  row.querySelector('[data-a="stop"]').onclick = async () => {
    try {
      await api("/api/training/stop", { method: "POST", body: { id: r.id } });
      toast("已停止");
      await refreshTraining();
    } catch (e) { toast(e.message, true); }
  };
  row.querySelector('[data-a="chat"]').onclick = async () => {
    try {
      const r2 = await api("/api/settings", { method: "POST",
        body: { active_provider: "local_train", active_model: r.id } });
      state.settings = r2.settings;
      renderModelPicker();
      closePanel();
      toast("已切到这个模型，回聊天框直接说话");
    } catch (e) { toast(e.message, true); }
  };
  row._logBox = logBox;
  row._logOpen = () => open;
  return row;
}

function updateRunRow(row, r) {
  const tag = row.querySelector(".tag");
  const label = RUN_LABEL[r.status] || r.status;
  if (tag.textContent !== label) tag.textContent = label;
  const cls = "tag " + (r.status === "running" ? "warn" : r.status === "completed" ? "ok" : r.status === "failed" ? "bad" : "");
  if (tag.className !== cls) tag.className = cls;

  const p = r.params || {};
  const what = r.kind === "from_scratch" ? "从零训练 · tiny" : "微调 · " + (p.base || "").split("/").pop();
  const detail = r.kind === "from_scratch" ? `${p.steps || "?"} 步` : "";
  const who = r.name ? `${r.name} · ` : "";
  setText(row.querySelector(".run-name"), `${who}${what}${detail ? " · " + detail : ""}`);

  const loss = r.loss != null ? Number(r.loss).toFixed(2) : "";
  let prog = "";
  if (r.status === "running" && r.steps) {
    const pct = Math.max(1, Math.min(100, Math.round(((r.step || 0) / r.steps) * 100)));
    prog = `${r.step || 0}/${r.steps} · ${pct}%${loss ? " · loss " + loss : ""}`;
  } else if (loss) {
    prog = `loss ${loss}`;
  }
  setText(row.querySelector(".run-prog"), prog);

  const stop = row.querySelector('[data-a="stop"]');
  if (stop) stop.classList.toggle("hidden", r.status !== "running");
  const chat = row.querySelector('[data-a="chat"]');
  if (chat) chat.classList.toggle("hidden", r.status !== "completed");
}

function renderRuns(list) {
  const box = $("#runsList");
  if (!box) return;
  const items = Array.isArray(list) ? list : [];
  const seen = new Set(items.map((r) => r.id));
  [...box.querySelectorAll("[data-run]")].forEach((n) => {
    if (!seen.has(n.dataset.run)) {
      if (n._logBox) n._logBox.remove();
      n.remove();
    }
  });
  if (!items.length) {
    if (!box.querySelector(".empty")) {
      box.appendChild(el(`<div class="empty">还没有训练记录。攒够经验它会自己开始，也可以点「现在练一次」。</div>`));
    }
    const moreBtn = $("#runsMore");
    if (moreBtn) moreBtn.classList.add("hidden");
    return;
  }
  const empty = box.querySelector(".empty");
  if (empty) empty.remove();

  const LIMIT = 5;
  items.forEach((r, i) => {
    let row = box.querySelector(`[data-run="${r.id}"]`);
    if (!row) {
      row = makeRunRow(r);
      box.insertBefore(row, box.firstElementChild);
      box.insertBefore(row._logBox, row.nextSibling);
    }
    updateRunRow(row, r);
    const hide = !state.runsExpanded && i >= LIMIT;
    row.classList.toggle("hidden", hide);
    if (row._logBox) row._logBox.style.display = hide ? "none" : "";
  });

  const more = $("#runsMore");
  if (more) {
    const extra = items.length - LIMIT;
    more.classList.toggle("hidden", extra <= 0);
    setText(more, state.runsExpanded ? "收起" : `显示全部 ${items.length} 条`);
  }
}

/* ---- hardware ---- */
async function panelHardware() {
  const body = $("#panelBody");
  body.innerHTML = `<div class="empty">检测中…</div>`;
  const hw = await api("/api/hardware");
  state.hardware = hw;
  body.innerHTML = `
    <div class="card">
      <h3>${esc(hw.tier_label)}</h3>
      <p class="sub">${esc(hw.os)} · Python ${esc(hw.python)}</p>
      <div class="kv"><span>CPU</span><b>${esc(hw.cpu)}</b></div>
      <div class="kv"><span>核心数</span><b>${hw.cores}</b></div>
      ${hw.board ? `<div class="kv"><span>板型</span><b>${esc(hw.board)}</b></div>` : ""}
      ${hw.npu ? `<div class="kv"><span>NPU</span><b>${esc(hw.npu)}</b></div>` : ""}
      <div class="kv"><span>架构</span><b>${esc(hw.arch || "")}</b></div>
      <div class="kv"><span>内存</span><b>${hw.ram_gb} GB</b></div>
      <div class="kv"><span>显存</span><b>${hw.vram_gb} GB</b></div>
      <div class="kv"><span>可用磁盘</span><b>${hw.disk_free_gb} GB</b></div>
      <div class="kv"><span>显卡</span><b>${hw.gpus.length ? esc(hw.gpus.map((g) => `${g.name} (${g.vram_gb}GB)`).join(", ")) : "未检测到独显"}</b></div>
    </div>
    <div class="card">
      <h3>推荐本地模型</h3>
      <p class="sub">基于本机显存 / 内存给出，不是通用榜单</p>
      <div class="row" style="gap:6px;flex-wrap:wrap">${hw.recommended_models.map((m) => `<span class="tag">${esc(m)}</span>`).join("")}</div>
    </div>
    <div class="card">
      <h3>训练能力</h3>
      <p class="sub">${esc(hw.training.note)}</p>
      <div class="kv"><span>从零训练</span><b>${hw.training.from_scratch ? "支持" : "不建议"}</b></div>
      <div class="kv"><span>LoRA 微调</span><b>${hw.training.lora ? "支持" : "不建议"}</b></div>
      <div class="kv"><span>CPU 小模型</span><b>${hw.training.cpu_tiny ? "支持" : "不支持"}</b></div>
    </div>
    <div class="card">
      <h3>运行时</h3>
      <div class="row" style="gap:6px;flex-wrap:wrap">
        ${Object.entries(hw.runtimes).map(([k, v]) => `<span class="tag ${v ? "ok" : "warn"}">${k}${v ? " ✓" : " 未安装"}</span>`).join("")}
      </div>
    </div>`;
}

/* ---- memory ---- */
async function panelMemory() {
  const body = $("#panelBody");
  body.innerHTML = `
    <div class="row" style="gap:8px;margin-bottom:14px">
      <input class="input" id="memSearch" placeholder="搜索记忆…" style="flex:1" />
      <button class="btn btn-sm" id="memAdd">+ 记一条</button>
    </div>
    <div id="memList"></div>`;
  const load = async (q = "") => {
    const r = await api("/api/memory/search?q=" + encodeURIComponent(q));
    const list = $("#memList");
    list.innerHTML = "";
    if (!r.notes.length) { list.innerHTML = `<div class="empty">还没有记忆。执行任务时会自动沉淀，也可以手动添加。</div>`; return; }
    for (const n of r.notes) {
      const card = el(`<div class="card" style="padding:12px">
        <div class="row"><b style="font-size:13px;flex:1"></b><button class="btn btn-sm btn-danger">删除</button></div>
        <p class="sub" style="margin:4px 0 0;white-space:pre-wrap"></p>
        <div class="row" style="margin-top:6px;gap:5px">${(n.tags || "").split(",").filter(Boolean).map((t) => `<span class="tag">${esc(t.trim())}</span>`).join("")}</div>
      </div>`);
      card.querySelector("b").textContent = n.key;
      card.querySelector(".sub").textContent = n.value;
      card.querySelector("button").onclick = async () => {
        await api("/api/memory/notes/" + n.id, { method: "DELETE" });
        load($("#memSearch").value);
      };
      list.appendChild(card);
    }
  };
  $("#memSearch").oninput = (e) => load(e.target.value);
  $("#memAdd").onclick = () => {
    const box = $("#modalBox");
    box.innerHTML = `<h3>添加记忆</h3><p class="sub">会成为跨对话可见的长期事实</p>
      <div class="field"><label>标题</label><input class="input" id="mn-key" /></div>
      <div class="field"><label>内容</label><textarea class="input" id="mn-val" style="min-height:120px"></textarea></div>
      <div class="field"><label>标签</label><input class="input" id="mn-tags" placeholder="preference, project" /></div>
      <div class="modal-foot"><button class="btn" id="mn-c">取消</button><button class="btn btn-accent" id="mn-s">保存</button></div>`;
    $("#mn-c").onclick = () => $("#modalMask").classList.add("hidden");
    $("#mn-s").onclick = async () => {
      await api("/api/memory/notes", { method: "POST", body: { key: $("#mn-key").value, value: $("#mn-val").value, tags: $("#mn-tags").value } });
      $("#modalMask").classList.add("hidden");
      load(""); toast("已保存");
    };
    $("#modalMask").classList.remove("hidden");
  };
  load("");
}

/* ---------------------------------------------------------- 分身
   为什么要单独一屏：分身是「另一个自己」——复制一整份代码到独立目录，
   拿自己那把凭据、在自己的工作区干活。谁在用哪把钥匙、现在跑到第几步、
   上一件活交了什么东西，得一眼看全；塞进设置里只剩一行「已开启」，等于没有。

   隔离的是数据、凭据、工作区，**不是系统权限**：permission=full 的分身
   能在本机执行命令，所以后端对公网来的请求要求先登录后台。 */
const cloneView = { items: [], keys: [], model: "", ready: false, draft: {}, tasks: {} };

function clonePermLabel(p) {
  return { read: "只读", write: "可写", full: "完全（可执行命令）" }[p] || p || "";
}

async function panelClones() {
  const body = $("#panelBody");
  body.innerHTML = `<div class="clone-wrap"><div class="empty">正在读分身目录…</div></div>`;
  let data;
  try {
    data = await api("/api/clones");
  } catch (e) {
    // 云端那台不该干活：不给登录入口、不给按钮，只告诉你去本机开
    if (e.data && e.data.cloud) {
      body.innerHTML = `<div class="clone-wrap">
        <div class="clone-note warn">
          <b>这台是云端，不干活的</b>
          <div style="margin-top:6px">云上只存技能目录 —— 名字、仓库地址、分类、点开链接。
            分身（会执行命令的那个）只在<b>你自己的电脑</b>上跑。</div>
          <div class="clone-hint">在电脑上启动之后打开
            <code>http://127.0.0.1:8765</code>，从侧栏「分身」进来就行。
            这里点不出东西来，是故意的。</div>
        </div>
        <div class="clone-keys">
          <div class="ck-title">云端负责什么<span class="ck-model">只读</span></div>
          <div class="ck-list">
            <span class="ck-chip on">技能名字</span>
            <span class="ck-chip on">仓库地址</span>
            <span class="ck-chip on">分类与来源</span>
            <span class="ck-chip">不执行任何命令</span>
            <span class="ck-chip">不存你的 key</span>
          </div>
          <div class="cc-actions" style="margin-top:10px">
            <button class="btn btn-sm" id="cloudSkills">去技能库看看</button>
          </div>
        </div>
      </div>`;
      body.querySelector("#cloudSkills").onclick = () => openSkillsPage();
      return;
    }
    body.innerHTML = `<div class="clone-wrap"><div class="clone-note warn">
      <b>分身面板打不开</b>
      <div style="margin-top:6px">${esc(e.message)}</div>
      <div class="clone-hint">分身要在本机跑：确认服务是在你这台电脑上启动的，
        而且是用 <code>http://127.0.0.1:8765</code> 打开的。</div>
    </div></div>`;
    return;
  }
  cloneView.items = data.clones || [];
  cloneView.keys = data.keys || [];
  cloneView.model = data.model || "";
  cloneView.ready = !!data.ready;

  body.innerHTML = "";
  const wrap = el(`<div class="clone-wrap"></div>`);
  const host = data.host || {};
  if (host.platform) {
    // 「你到底在哪台机器上干活」—— 同一套代码 Windows / Linux 都能跑，
    // 出问题时第一件事就是确认这个，干脆摆在面板最上面。
    wrap.appendChild(el(`<div class="clone-host">
      <span class="ch-dot"></span>本机 · ${esc(String(host.platform).toUpperCase())}
      ${host.arch ? ` · ${esc(host.arch)}` : ""}
      <code>${esc(host.code_root || "")}</code>
      ${host.pid ? `<span class="ch-pid">pid ${esc(String(host.pid))}</span>` : ""}
    </div>`));
  }
  wrap.appendChild(el(`<div class="clone-note">
    <b>分身 = 把主智能体自己复制一份</b>，放进 <code>workspace/clones/&lt;名字&gt;/</code>：
    独立的数据目录、独立的凭据、独立的工作区，产物都落在它自己的 <code>work/</code> 里，
    不碰主库。一个分身同时只干一件活，派完立刻返回任务号，进度靠轮询。
    <div class="clone-hint">它的活是在<b>这台电脑上</b>真跑的（写文件、执行命令都是本机的），
    云端那台只存技能目录。卡上「上次动了 N 个文件」是收工后按修改时间比对出来的实际结果。</div>
  </div>`));

  /* ---- 凭据 ---------- */
  const kbar = el(`<div class="clone-keys"><div class="ck-title">分身凭据
      <span class="ck-model">${esc(cloneView.model || "未配置")}</span>
      <button class="btn btn-sm" id="ckVerify">验一下</button>
    </div><div class="ck-list" id="ckList"></div>
    <div class="ck-out hidden" id="ckOut"></div></div>`);
  const klist = kbar.querySelector("#ckList");
  if (!cloneView.ready) {
    klist.innerHTML = `<div class="empty">没读到 data/clone_keys.json —— 分身没有自己的凭据就跑不起来。</div>`;
  } else {
    klist.innerHTML = cloneView.keys.map((k) => `<span class="ck-chip ${k.used_by ? "on" : ""}">
        凭据 ${k.slot}${k.used_by ? ` · ${esc(k.used_by)} 在用` : " · 空闲"}</span>`).join("");
  }
  kbar.querySelector("#ckVerify").onclick = async () => {
    const out = kbar.querySelector("#ckOut");
    out.classList.remove("hidden");
    out.textContent = "逐个打一次最小请求（三把串行，大概半分钟）…";
    try {
      const r = await api("/api/clones/keys/verify", { method: "POST", body: {} });
      out.innerHTML = (r.rows || []).map((x) => `<div class="ck-row ${x.ok ? "ok" : "bad"}">
        凭据 ${x.slot} · ${esc(x.model || "")} · ${x.ok ? "可用" : "不通"} ·
        ${x.status || 0} · ${x.seconds}s${x.reply ? ` · 回「${esc(x.reply)}」` : ""}${x.note ? ` · ${esc(String(x.note).slice(0, 120))}` : ""}</div>`)
        .join("") || "没有凭据可验。";
    } catch (e) { out.textContent = e.message; }
  };
  wrap.appendChild(kbar);

  /* ---- 新建 ---------- */
  const slotOpts = (cloneView.keys.length ? cloneView.keys : [{ slot: 1 }])
    .map((k) => `<option value="${k.slot}">凭据 ${k.slot}${k.used_by ? `（${esc(k.used_by)} 在用）` : ""}</option>`)
    .join("");
  const mk = el(`<div class="clone-make">
    <input class="input" id="clName" placeholder="名字，如 scout（英文、数字、- _ .）" />
    <select class="input" id="clSlot">${slotOpts}</select>
    <select class="input" id="clPerm">
      <option value="full">完全权限（能执行命令）</option>
      <option value="write">可写（只能读写文件）</option>
      <option value="read">只读</option>
    </select>
    <button class="btn btn-primary btn-sm" id="clMake">复制一个分身</button>
  </div>`);
  mk.querySelector("#clMake").onclick = async () => {
    const name = mk.querySelector("#clName").value.trim();
    if (!name) return toast("先起个名字", true);
    const b = mk.querySelector("#clMake");
    b.disabled = true; b.textContent = "正在复制…";
    try {
      const r = await api("/api/clones", { method: "POST", body: {
        name, slot: Number(mk.querySelector("#clSlot").value),
        permission: mk.querySelector("#clPerm").value } });
      toast(`「${r.name}」建好了：${r.files} 个文件`);
      panelClones();
    } catch (e) {
      toast(e.message, true);
      b.disabled = false; b.textContent = "复制一个分身";
    }
  };
  wrap.appendChild(mk);

  /* ---- 列表 ---------- */
  const list = el(`<div class="clone-list" id="cloneList"></div>`);
  wrap.appendChild(list);
  body.appendChild(wrap);
  renderCloneList();

  if (state.poll) clearInterval(state.poll);
  state.poll = setInterval(refreshClones, 3500);
}

function cloneSig(items) {
  return items.map((c) => [c.name, c.tasks, (c.running || {}).id || "",
                           c.last || "", c.last_at || 0].join(":")).join("|");
}

async function refreshClones() {
  if (state.panel !== "clones") return;
  let d;
  try { d = await api("/api/clones"); } catch { return; }
  const items = d.clones || [];
  const before = cloneSig(cloneView.items);
  cloneView.items = items;
  if (cloneSig(items) !== before) renderCloneList();
}

function renderCloneList() {
  const box = $("#cloneList");
  if (!box) return;
  // 重建前把没派出去的草稿收起来，否则每次轮询都把用户写到一半的字冲掉
  box.querySelectorAll("textarea[data-name]").forEach((t) => {
    cloneView.draft[t.dataset.name] = t.value;
  });
  box.innerHTML = "";
  if (!cloneView.items.length) {
    box.appendChild(el(`<div class="empty">一个分身都没有。上面填个名字点「复制一个分身」——
      它会带上一整份代码、一个独立数据目录和一把自己的凭据。</div>`));
    return;
  }
  for (const c of cloneView.items) box.appendChild(cloneCard(c));
  // 之前展开过的历史，重建后还是展开的
  Object.keys(cloneView.tasks).forEach((n) => {
    const card = box.querySelector(`.clone-card[data-name="${CSS.escape(n)}"]`);
    if (card && cloneView.tasks[n]) fillCloneTasks(card, n, cloneView.tasks[n]);
  });
}

function traceHtml(c) {
  const n = Number(c.last_touched_n || 0);
  if (!n) {
    // 说是跑完了，但任务书里点名的文件一个都没变 —— 多半是只回了段话。
    // 这种「看起来成功」最能骗人，必须显式标出来。
    if (c.last_no_change) {
      return `<div class="cc-trace warn">上次跑完了，但任务书里点名的文件<b>一个都没变</b>
        —— 它多半只回了段话，没真动手</div>`;
    }
    return "";
  }
  const list = (c.last_touched || []).map(String);
  const names = list.slice(0, 3).map((p) => p.split(/[\\/]/).pop());
  const more = n > names.length ? ` 等 ${n} 个` : "";
  const full = list.join("\n");
  return `<div class="cc-trace" title="${esc(full)}">上次动了 <b>${n}</b> 个文件：
    ${names.map((x) => `<code>${esc(x)}</code>`).join("")}${esc(more)}</div>`;
}

function cloneCard(c) {
  const run = c.running || {};
  const busy = !!run.id;
  const card = el(`<div class="clone-card ${busy ? "busy" : ""}" data-name="${esc(c.name)}">
    <div class="cc-head">
      <span class="cc-dot"></span>
      <b>${esc(c.name)}</b>
      <span class="cc-tag">凭据 ${esc(String(c.slot || "?"))}</span>
      <span class="cc-tag">${esc(clonePermLabel(c.permission))}</span>
      <span class="cc-model" title="上一次真正用的模型">${esc(c.last_model || c.model || cloneView.model || "")}</span>
    </div>
    <div class="cc-meta">${c.tasks || 0} 个任务${c.last ? ` · 最后：${esc(String(c.last).slice(0, 60))}` : ""}
      ${c.created ? ` · ${esc(String(c.created).slice(0, 10))} 建` : ""}</div>
    ${traceHtml(c)}
    <div class="cc-run">${busy
      ? (run.status === "queued"
        ? `<span class="cc-pulse"></span>排队中：${esc(String(run.task || "").slice(0, 70))}
           <span class="cc-since">前面那件干完才轮到它（同时只跑一个，不然一起打模型会被限流）</span>`
        : `<span class="cc-pulse"></span>正在干：${esc(String(run.task || "").slice(0, 80))}
           <span class="cc-since">${esc(String(run.started || "").slice(11))} 开始${run.queued_for ? ` · 排队 ${run.queued_for}s` : ""}</span>`)
      : `<span class="cc-idle">空闲</span>`}</div>
    <textarea class="input cc-task" data-name="${esc(c.name)}" rows="2"
      placeholder="派件活：比如「把 work/ 里的文件按类型归类，写一份清单」">${esc(cloneView.draft[c.name] || "")}</textarea>
    <div class="cc-actions">
      <button class="btn btn-primary btn-sm" data-act="run" ${busy ? "disabled" : ""}>派活</button>
      <button class="btn btn-sm" data-act="tasks">历史</button>
      <button class="btn btn-sm" data-act="sync" title="把主目录最新的代码推给它（它的数据、工作区、任务历史都不动）">同步代码</button>
      <button class="btn btn-sm" data-act="bundle">打包带走</button>
      <button class="btn btn-sm" data-act="remove">删除</button>
    </div>
    <div class="cc-tasks hidden"></div>
  </div>`);

  card.querySelectorAll("textarea").forEach((t) => {
    t.oninput = () => { cloneView.draft[c.name] = t.value; };
    // Ctrl/⌘ + Enter 直接派，省一次点击
    t.onkeydown = (e) => {
      if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
        e.preventDefault();
        card.querySelector("[data-act=run]").click();
      }
    };
  });

  card.querySelector("[data-act=run]").onclick = async () => {
    const ta = card.querySelector("textarea");
    const task = ta.value.trim();
    if (!task) return toast("先写要它干什么", true);
    const b = card.querySelector("[data-act=run]");
    b.disabled = true; b.textContent = "接单中…";
    try {
      await api(`/api/clones/${encodeURIComponent(c.name)}/run`,
                { method: "POST", body: { task } });
      cloneView.draft[c.name] = "";
      ta.value = "";
      toast(`已派给「${c.name}」，跑完会自动刷新`);
      refreshClones();
    } catch (e) {
      toast(e.message, true);
    } finally {
      b.disabled = !!busy; b.textContent = "派活";
    }
  };

  card.querySelector("[data-act=tasks]").onclick = async () => {
    const panel = card.querySelector(".cc-tasks");
    if (!panel.classList.contains("hidden")) {
      panel.classList.add("hidden");
      delete cloneView.tasks[c.name];
      return;
    }
    panel.classList.remove("hidden");
    panel.innerHTML = `<div class="empty">正在读…</div>`;
    try {
      const d = await api(`/api/clones/${encodeURIComponent(c.name)}`);
      cloneView.tasks[c.name] = d.tasks || [];
      fillCloneTasks(card, c.name, d.tasks || []);
    } catch (e) { panel.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  };

  card.querySelector("[data-act=sync]").onclick = async (e) => {
    const b = e.target;
    b.disabled = true; b.textContent = "推…";
    try {
      const r = await api(`/api/clones/${encodeURIComponent(c.name)}/sync`,
                          { method: "POST", body: {} });
      toast(`已推 ${r.files} 个文件到「${c.name}」（${r.dirs.join(" / ")}）。它的数据和产物没动。`);
    } catch (err) { toast(err.message, true); }
    finally { b.disabled = false; b.textContent = "同步代码"; }
  };

  card.querySelector("[data-act=bundle]").onclick = async (e) => {
    const b = e.target;
    b.disabled = true; b.textContent = "打包中…";
    try {
      const r = await api(`/api/clones/${encodeURIComponent(c.name)}/bundle`,
                          { method: "POST", body: {} });
      toast(`打好了：${r.path}（${r.files} 个文件，含凭据，别外传）`);
      card.querySelector(".cc-meta").insertAdjacentHTML("beforeend",
        `<div class="cc-path">${esc(r.path)}</div>`);
    } catch (err) { toast(err.message, true); }
    finally { b.disabled = false; b.textContent = "打包带走"; }
  };

  card.querySelector("[data-act=remove]").onclick = async (e) => {
    if (!confirm(`删掉分身「${c.name}」？它的工作区产物、任务历史会一起没，主目录不受影响。`)) return;
    const b = e.target;
    b.disabled = true;
    try {
      await api(`/api/clones/${encodeURIComponent(c.name)}/remove`, { method: "POST", body: {} });
      delete cloneView.draft[c.name]; delete cloneView.tasks[c.name];
      toast(`「${c.name}」已删除`);
      refreshClones();
    } catch (err) { toast(err.message, true); b.disabled = false; }
  };
  return card;
}

function fillCloneTasks(card, name, rows) {
  const panel = card.querySelector(".cc-tasks");
  if (!panel) return;
  panel.classList.remove("hidden");
  if (!rows.length) {
    panel.innerHTML = `<div class="empty">还没派过活。</div>`;
    return;
  }
  panel.innerHTML = rows.map((t) => {
    const st = t.status || "?";
    const badge = { done: "完成", failed: "失败", timeout: "超时", running: "进行中" }[st] || st;
    const head = `${badge} · ${esc(String(t.started || "").slice(5, 16))}
      ${t.seconds ? ` · ${t.seconds}s` : ""}${t.attempts > 1 ? ` · 重试 ${t.attempts - 1} 次` : ""}`;
    const out = String(t.output || "").trim();
    return `<div class="cc-task-row ${esc(st)}">
      <div class="cc-tr-h"><span class="cc-badge">${head}</span>
        <span class="cc-tr-t">${esc(String(t.task || "").slice(0, 120))}</span></div>
      ${out ? `<details class="cc-tr-out" ${st === "running" ? "" : ""}>
        <summary>交回的内容（${out.length} 字）</summary><pre>${esc(out.slice(0, 4000))}</pre></details>` : ""}
      ${t.error ? `<div class="cc-tr-err">${esc(String(t.error).slice(0, 400))}</div>` : ""}
    </div>`;
  }).join("");
}

/* ---- 记住的事 ----------------------------------------------------------
   这不是聊天记录，是给 AI 看的档案。设计上只有三条要求：
   1) 一眼看出哪几条还没填（空槽位必须显眼，否则永远没人补）；
   2) 改一条不要跳到另一个页面：就地展开、就地保存；
   3) 底下要能看到「它现在到底读到什么」——不然用户不知道写的东西有没有用。 */
let factsView = { items: [], stats: null, kinds: [], editing: "", adding: false };

async function panelFacts() {
  const body = $("#panelBody");
  body.innerHTML = `<div class="fact-wrap"><div class="empty">正在读档案…</div></div>`;
  let data;
  try {
    data = await api("/api/facts");
  } catch (e) {
    if (e.data && e.data.cloud) {
      body.innerHTML = `<div class="fact-wrap">
        <div class="fact-note warn">
          <b>这些只存在你自己的电脑上</b>
          <div style="margin-top:6px">公司名字、服务器位置、你做过的项目 —— 这类东西不放公开站点。
            云端那台只存技能目录。</div>
          <div class="fact-hint">在电脑上启动后打开 <code>http://127.0.0.1:8765</code>，
            侧栏「记住的事」就在那儿。</div>
        </div></div>`;
      return;
    }
    body.innerHTML = `<div class="fact-wrap"><div class="fact-note warn">
      <b>档案打不开</b><div style="margin-top:6px">${esc(e.message)}</div></div></div>`;
    return;
  }
  factsView.items = data.items || [];
  factsView.stats = data.stats || {};
  factsView.kinds = (data.stats && data.stats.kinds) || [];
  renderFacts();
}

function factKindLabel(k) {
  const row = factsView.kinds.find((x) => x.id === k);
  return row ? row.label : "其他";
}
function factKindHint(k) {
  const row = factsView.kinds.find((x) => x.id === k);
  return row ? row.hint : "";
}

function renderFacts() {
  const body = $("#panelBody");
  const st = factsView.stats || {};
  const filled = st.filled || 0;
  const total = st.total || 0;
  body.innerHTML = "";
  const wrap = el(`<div class="fact-wrap"></div>`);

  wrap.appendChild(el(`<div class="fact-note">
    <b>模型是云端调用的，它自己不记事。</b>每次开口都是一张白纸 ——
    所以公司中英文名、做过的项目、服务器在哪、你的思维习惯，得由这里主动喂给它。
    写文档、填表、起名字、写部署说明之前，这段会先出现在它的提示词里；
    <b>这里没有的，它会来问你，而不是编一个。</b>
    <div class="fact-hint">已经填了 <b>${filled}</b> / ${total} 条。
      云端那台不存这些（公开站点不能放你公司信息），只有本机能看能改。</div>
  </div>`));

  /* ---- 新增 ---- */
  const addBox = el(`<div class="fact-add ${factsView.adding ? "" : "hidden"}">
      <div class="fa-row">
        <select class="input" id="faKind">
          ${factsView.kinds.map((k) => `<option value="${k.id}">${esc(k.label)}</option>`).join("")}
        </select>
        <input class="input" id="faTitle" placeholder="这条叫什么，如「公司中文全称」「巡检系统」" maxlength="80">
      </div>
      <textarea class="input fa-val" id="faValue" placeholder="具体内容。写全：公司名要写进合同的写法，项目要写清它是干什么的" maxlength="4000"></textarea>
      <div class="fa-actions">
        <span class="fa-hint" id="faHint"></span>
        <button class="btn btn-sm" id="faCancel">取消</button>
        <button class="btn btn-sm btn-primary" id="faSave">保存</button>
      </div>
    </div>`);
  wrap.appendChild(addBox);
  const addBtn = el(`<div class="fact-toolbar">
      <button class="btn" id="factNew">+ 新增一条</button>
      <button class="btn" id="factPeek">看它现在读到什么</button>
    </div>`);
  wrap.appendChild(addBtn);

  /* ---- 分组列表 ---- */
  const list = el(`<div class="fact-list"></div>`);
  for (const k of factsView.kinds) {
    const all = factsView.items.filter((it) => it.kind === k.id);
    // 这一类已经有填好的，就别再摆那个空的「做过的项目」占位了 ——
    // 它会一直吊在列表末尾，看着像还有一条没填，其实是模板残留。
    const rows = all.some((it) => it.filled) ? all.filter((it) => it.filled) : all;
    if (!rows.length) continue;
    const sec = el(`<div class="fact-sec">
      <div class="fs-head"><span class="fs-name">${esc(k.label)}</span>
        <span class="fs-count">${rows.filter((r) => r.filled).length}/${rows.length}</span>
        <span class="fs-hint">${esc(k.hint)}</span></div>
    </div>`);
    for (const it of rows.sort((a, b) => (a.filled === b.filled ? 0 : a.filled ? -1 : 1))) {
      sec.appendChild(factRow(it));
    }
    list.appendChild(sec);
  }
  wrap.appendChild(list);

  const peek = el(`<div class="fact-peek hidden" id="factPeekBox"></div>`);
  wrap.appendChild(peek);

  body.appendChild(wrap);

  /* ---- 事件 ---- */
  const openAdd = () => {
    factsView.adding = true;
    addBox.classList.remove("hidden");
    addBox.querySelector("#faTitle").focus();
  };
  const closeAdd = () => {
    factsView.adding = false;
    addBox.classList.add("hidden");
    addBox.querySelector("#faTitle").value = "";
    addBox.querySelector("#faValue").value = "";
    addBox.querySelector("#faHint").textContent = "";
  };
  addBtn.querySelector("#factNew").onclick = () => (addBox.classList.contains("hidden") ? openAdd() : closeAdd());
  addBox.querySelector("#faCancel").onclick = closeAdd;
  addBox.querySelector("#faKind").onchange = () => {
    addBox.querySelector("#faHint").textContent = factKindHint(addBox.querySelector("#faKind").value);
  };
  addBox.querySelector("#faSave").onclick = async () => {
    const kind = addBox.querySelector("#faKind").value;
    const title = addBox.querySelector("#faTitle").value.trim();
    const value = addBox.querySelector("#faValue").value.trim();
    if (!value) { addBox.querySelector("#faHint").textContent = "内容不能空着"; return; }
    try {
      await api("/api/facts", { method: "POST", body: { kind, title, value } });
      toast("记下了");
      factsView.adding = false;
      await reloadFacts();
    } catch (e) { addBox.querySelector("#faHint").textContent = e.message; }
  };

  addBtn.querySelector("#factPeek").onclick = async () => {
    const box = peek;
    if (!box.classList.contains("hidden")) { box.classList.add("hidden"); return; }
    box.classList.remove("hidden");
    box.textContent = "正在拼…";
    try {
      const r = await api("/api/facts/prompt");
      box.innerHTML = `<div class="fp-head">它每次干活前会先读到这一段（没填的不出现）</div>
        <pre>${esc(r.text || "（档案是空的，所以什么都没有）")}</pre>`;
    } catch (e) { box.textContent = e.message; }
  };
}

function factRow(it) {
  const row = el(`<div class="fact-row ${it.filled ? "" : "unfilled"} ${factsView.editing === it.id ? "editing" : ""}"></div>`);
  const view = el(`<div class="fr-view">
      <div class="fr-head">
        <span class="fr-title">${esc(it.title)}</span>
        ${it.filled ? "" : `<span class="fr-tag">还没填</span>`}
        <span class="fr-when">${esc((it.updated || "").slice(5, 16))}</span>
      </div>
      <div class="fr-val">${it.filled ? esc(it.value) : "点「补上」写清楚，别让它自己猜"}</div>
      <div class="fr-acts">
        <button class="btn btn-sm" data-a="edit">${it.filled ? "改" : "补上"}</button>
        <button class="btn btn-sm" data-a="del">删除</button>
      </div>
    </div>`);
  row.appendChild(view);

  view.querySelector('[data-a="edit"]').onclick = () => {
    factsView.editing = it.id;
    renderFacts();
  };
  view.querySelector('[data-a="del"]').onclick = async () => {
    if (!confirm(`删掉「${it.title}」？删了它就真的不知道这件事了。`)) return;
    try {
      await api(`/api/facts/${it.id}/delete`, { method: "POST", body: {} });
      toast("删了");
      await reloadFacts();
    } catch (e) { toast(e.message, true); }
  };

  if (factsView.editing === it.id) {
    const edit = el(`<div class="fr-edit">
        <input class="input" id="feTitle" maxlength="80" value="${esc(it.title)}">
        <textarea class="input" id="feValue" maxlength="4000">${esc(it.value)}</textarea>
        <div class="fa-actions">
          <span class="fa-hint" id="feHint"></span>
          <button class="btn btn-sm" data-a="cancel">取消</button>
          <button class="btn btn-sm btn-primary" data-a="save">保存</button>
        </div>
      </div>`);
    row.appendChild(edit);
    row.classList.add("editing");
    edit.querySelector('[data-a="cancel"]').onclick = () => {
      factsView.editing = "";
      renderFacts();
    };
    edit.querySelector('[data-a="save"]').onclick = async () => {
      const title = edit.querySelector("#feTitle").value.trim();
      const value = edit.querySelector("#feValue").value;
      try {
        await api(`/api/facts/${it.id}`, { method: "POST", body: { title, value } });
        toast("改好了");
        factsView.editing = "";
        await reloadFacts();
      } catch (e) { edit.querySelector("#feHint").textContent = e.message; }
    };
    setTimeout(() => { const t = edit.querySelector("#feValue"); t && t.focus(); }, 30);
  }
  return row;
}

async function reloadFacts() {
  const data = await api("/api/facts");
  factsView.items = data.items || [];
  factsView.stats = data.stats || {};
  factsView.kinds = (data.stats && data.stats.kinds) || [];
  renderFacts();
}

/* ---- settings ---- */
function panelSettings() {
  const s = state.settings;
  const body = $("#panelBody");
  body.innerHTML = `
    <div class="card">
      <h3>生成参数</h3>
      <div class="field"><label>Temperature · <span id="tempVal">${s.temperature}</span></label>
        <input type="range" id="setTemp" min="0" max="2" step="0.1" value="${s.temperature}" /></div>
      <div class="field"><label>Max tokens</label><input class="input" id="setMax" type="number" value="${s.max_tokens}" /></div>
    </div>
    <div class="card">
      <h3>工作区</h3>
      <p class="sub">智能体只能在这个目录内读写；要浏览着挑，用输入框下方的「工作区」。</p>
      <div class="row" style="gap:8px">
        <input class="input" id="setWs" value="${esc(s.workspace_root)}" style="flex:1" />
        <button class="btn btn-sm" id="setWsBrowse">浏览…</button>
      </div>
      ${state.workspace && state.workspace.fallback_from
        ? `<p class="ws-warn">你之前选的是 <b>${esc(state.workspace.fallback_from)}</b>（整个磁盘），
           程序自动换成了上面这个目录：整盘当工作区，等于让智能体在全盘随便写。
           想在别处放项目，就在那个盘里新建一个文件夹再选它。</p>`
        : ""}
    </div>
    <div class="card">
      <h3>权限</h3>
      <p class="sub">和输入框下方的权限选择是同一个设置，这里只是方便看。</p>
      <div class="kv"><span>当前权限</span><b id="setPermNow">${esc(PERM_TEXT[state.permission] || state.permission)}</b></div>
      <button class="btn btn-sm" id="setPermGo" style="margin-top:8px">去切换权限</button>
    </div>
    <div class="card">
      <h3>自动化</h3>
      <div class="kv"><span>自主闭环（计划 / 验收 / 下一步建议）</span><div class="switch ${s.closed_loop !== false ? "on" : ""}" id="swLoop"></div></div>
      <p class="sub" style="margin:-2px 0 8px">关掉后不再要求先出任务清单，也不再打回「没验收就说完成」的回答。</p>
      <div class="kv"><span>任务完成后自动复盘并记忆</span><div class="switch ${s.auto_evolve ? "on" : ""}" id="swEvolve"></div></div>
      <div class="kv"><span>自动记忆</span><div class="switch ${s.auto_memory ? "on" : ""}" id="swMem"></div></div>
    </div>
    <div class="card">
      <h3>接入的服务 · 已登录应用</h3>
      <p class="sub">8 个服务已经接好：有开放接口的直接调，只有网页的用真浏览器打开。需要登录的站点点「登录」，会弹出真实浏览器窗口——在里面登录完关掉就行，登录态会留在这台机器上，之后智能体能带着它看页面、管后台。</p>
      <div id="svcList" class="svc-list"><div class="empty">正在加载…</div></div>
    </div>
    <button class="btn btn-accent" id="setSave">保存设置</button>`;
  $("#setTemp").oninput = (e) => ($("#tempVal").textContent = e.target.value);
  ["swEvolve", "swMem", "swLoop"].forEach((id) => {
    $("#" + id).onclick = () => $("#" + id).classList.toggle("on");
  });
  $("#setWsBrowse").onclick = () => { closePanel(); openWorkspaceModal(); };
  $("#setPermGo").onclick = () => { closePanel(); setTimeout(() => togglePermMenu(), 130); };
  $("#svcList").innerHTML = `<div class="empty">正在加载…</div>`;
  loadServices();
  $("#setSave").onclick = async () => {
    const patch = {
      temperature: Number($("#setTemp").value),
      max_tokens: Number($("#setMax").value) || 2048,
      workspace_root: $("#setWs").value.trim(),
      allow_shell: state.permission === "full",
      auto_evolve: $("#swEvolve").classList.contains("on"),
      auto_memory: $("#swMem").classList.contains("on"),
      closed_loop: $("#swLoop").classList.contains("on"),
    };
    try {
      const r = await api("/api/settings", { method: "POST", body: patch });
      state.settings = r.settings;
      state.workspace = { ...(state.workspace || {}), path: r.settings.workspace_root };
      renderWorkspaceLabel();
      const perm = await api("/api/permissions").catch(() => null);
      if (perm) { state.permission = perm.current; renderPermLabel(); }
      toast("设置已保存");
    } catch (e) { toast(e.message, true); }
  };
}

/* ---- 接入的服务 / 已登录应用 ---- */
async function loadServices() {
  const box = $("#svcList");
  if (!box) return;
  let r;
  try {
    r = await api("/api/services");
  } catch (e) {
    box.innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
    return;
  }
  box.innerHTML = "";
  for (const s of r.services || []) {
    const badge = s.api_login === false
      ? `<span class="svc-badge on">免登录可用</span>`
      : s.api
        ? `<span class="svc-badge on">接口已连接</span>`
        : s.browser
          ? `<span class="svc-badge on">已登录</span>`
          : `<span class="svc-badge">未登录</span>`;
    const card = el(`<div class="svc-card">
      <div class="svc-top"><b></b>${badge}<span class="svc-tag">${s.kind === "api" ? "开放接口" : "网页"}</span></div>
      <p class="svc-desc"></p>
      <div class="svc-meta"></div>
      <div class="svc-acts">
        <button class="btn btn-sm" data-act="open">打开</button>
        <button class="btn btn-sm" data-act="login">${s.browser ? "管理 / 重新登录" : "登录"}</button>
        <button class="btn btn-sm" data-act="test">测试</button>
        ${(s.browser || s.api) ? `<button class="btn btn-sm btn-danger" data-act="logout">退出登录</button>` : ""}
      </div>
      ${s.id === "mail" ? `<div class="svc-form">
        <input class="input" data-f="email" placeholder="发件邮箱，如 you@qq.com" value="${esc(s.account || "")}" />
        <input class="input" data-f="auth_code" placeholder="SMTP 授权码（不是登录密码）" />
        <button class="btn btn-sm btn-accent" data-act="sender">保存发件箱</button>
      </div>` : ""}
    </div>`);
    card.querySelector("b").textContent = s.name;
    card.querySelector(".svc-desc").textContent = s.tagline;
    card.querySelector(".svc-meta").textContent =
      s.site.replace(/^https?:\/\//, "") + (s.account ? " · " + s.account : "") + (s.updated ? " · " + s.updated : "");

    const act = async (ev) => {
      const btn = ev.target.closest("button[data-act]");
      if (!btn) return;
      const what = btn.dataset.act;
      const label = btn.textContent;
      try {
        if (what === "open" || what === "login") {
          btn.disabled = true;
          btn.textContent = "正在打开…";
          await api("/api/services/open", { method: "POST", body: { id: s.id } });
          toast(what === "login"
            ? `已弹出浏览器，请在里面登录 ${s.name}，登录完关掉窗口即可`
            : `已打开 ${s.name}`);
        } else if (what === "test") {
          btn.disabled = true;
          btn.textContent = "测试中…";
          const t = await api("/api/services/test", { method: "POST", body: { id: s.id } });
          toast(t.ok ? `${s.name}：${t.detail || "正常"}` : `${s.name}：${t.error || "不通"}`, !t.ok);
        } else if (what === "logout") {
          if (!confirm(`退出 ${s.name}？会清掉这台机器上保存的登录态和凭证。`)) return;
          btn.disabled = true;
          await api("/api/services/logout", { method: "POST", body: { id: s.id } });
          toast("已退出登录");
        } else if (what === "sender") {
          const email = card.querySelector('[data-f="email"]').value.trim();
          const code = card.querySelector('[data-f="auth_code"]').value.trim();
          if (!email || !code) { toast("邮箱和授权码都要填", true); return; }
          btn.disabled = true;
          await api("/api/services/credential", { method: "POST",
            body: { id: "mail", email, auth_code: code } });
          toast("发件箱信息已保存，可以点「测试」验证");
        }
        await loadServices();
      } catch (e) {
        toast(e.message || "操作失败", true);
        btn.disabled = false;
        btn.textContent = label;
      }
    };
    card.addEventListener("click", act);
    box.appendChild(card);
  }
}

/* --------------------------------------------------- 内置浏览器（前端）
   内核在后台无头跑（不弹任何窗口），画面由内核**主动推**过来（SSE），
   不是前端定时轮询。面板多大，页面就按多大重排，送来的每一帧都是
   1:1 的真实像素 —— 字是清的，不是把大页面糊成一团塞进来。
   点击 / 拖动 / 滚轮 / 键盘原路送回内核，人和 AI 共用同一个标签页。 */
const bd = {
  open: false, vw: 0, vh: 0, dpr: 1, es: null, fails: 0,
  composing: false, lastUrl: "", lastTitle: "", wheelAt: 0,
  drag: false, lastMove: 0, fitW: 0, fitH: 0, raf: 0, pend: "",
};

const BD_SPECIAL = ["Enter", "Tab", "Escape", "Backspace", "Delete", "Home", "End",
                    "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
                    "PageUp", "PageDown"];

function bdCover(t, s, err) {
  $("#bdCover").classList.remove("hidden");
  $("#bdCover").classList.toggle("err", !!err);
  $("#bdCoverT").textContent = t;
  $("#bdCoverS").textContent = s || "";
}
function bdHideCover() { $("#bdCover").classList.add("hidden"); }

function bdState(text, alive) {
  $("#bdState").textContent = text;
  $("#bdDot").className = "bd-dot" + (alive ? "" : " off");
}

function bdShort(u) {
  if (!u) return "登录一次，AI 也能用";
  try {
    const x = new URL(u);
    return (x.host + x.pathname).replace(/\/$/, "").slice(0, 52);
  } catch { return String(u).slice(0, 52); }
}

/* 面板尺寸 → 页面尺寸。差 10px 以内不重排，免得拖窗口时一直闪。 */
function bdFit(force) {
  if (!bd.open) return;
  const r = $("#bdView").getBoundingClientRect();
  const w = Math.round(r.width), h = Math.round(r.height);
  if (w < 240 || h < 160) return;
  if (!force && Math.abs(w - bd.fitW) < 10 && Math.abs(h - bd.fitH) < 10) return;
  bd.fitW = w; bd.fitH = h;
  api("/api/browser/viewport", { method: "POST", body: { w, h, dpr: bd.dpr } })
    .then((r) => { if (r && r.w) { bd.vw = r.w; bd.vh = r.h; } })
    .catch(() => {});
}

async function bdOpen() {
  if (!bd.open) {
    bd.open = true;
    $("#bdock").classList.remove("hidden");
    document.body.classList.add("bd-open");
    $("#btnBrowser").classList.add("on");
  }
  bdFit(true);
  const st = await api("/api/browser/status").catch(() => null);
  if (!st || !st.running) {
    bdCover("正在启动内置浏览器…", "第一次两三秒，之后秒开 · 不弹任何窗口");
    try {
      const r = await api("/api/browser/open", { method: "POST", body: {} });
      if (!r.ok) {
        bdCover("浏览器内核没起来", (r.error || "") +
          " —— 用的是系统里的 Edge / Chrome，缺了就得先装一个", true);
        return false;
      }
    } catch (e) {
      bdCover("浏览器内核没起来", e.message || "", true);
      return false;
    }
    bdFit(true);
  }
  bdStream();
  return true;
}

function bdClose() {
  bd.open = false;
  bdStopStream();
  $("#bdock").classList.add("hidden");
  document.body.classList.remove("bd-open");
  $("#btnBrowser").classList.remove("on");
}

/* ---------- 画面流 ---------- */
function bdStopStream() {
  if (bd.es) { try { bd.es.close(); } catch (e) {} bd.es = null; }
}

function bdStream() {
  if (bd.es) return;
  bd.fails = 0;
  const es = new EventSource("/api/browser/stream");
  bd.es = es;
  es.onopen = () => { bd.fails = 0; };
  es.onmessage = (e) => {
    let evt;
    try { evt = JSON.parse(e.data); } catch (err) { return; }
    if (evt.t === "f") {
      bd.fails = 0;
      bdPaint(evt.d);
      bdMeta(evt);
    } else if (evt.t === "m") {
      bdMeta(evt);                       // 没有新画面，但地址/标题变了
    } else if (evt.t === "e") {
      bdStopStream();
      bdCover("内核没在跑", "点这里重新启动", true);
    }
  };
  es.onerror = () => {
    bd.fails += 1;
    if (bd.fails < 3) { bdState("画面断了，正在重连…", false); return; }
    bdStopStream();
    if (bd.open) setTimeout(() => { if (bd.open && !bd.es) bdOpen(); }, 1200);
  };
}

/* 一帧一张 JPEG。用 rAF 合并：内核推得比屏幕刷得快时只画最新的那张。 */
function bdPaint(d) {
  if (!d) return;
  bd.pend = "data:image/jpeg;base64," + d;
  if (bd.raf) return;
  bd.raf = requestAnimationFrame(() => {
    bd.raf = 0;
    const s = bd.pend;
    bd.pend = "";
    if (!s) return;
    const img = $("#bdImg");
    img.src = s;
    bdHideCover();
  });
}

function bdMeta(evt) {
  if (evt.w && evt.h) { bd.vw = evt.w; bd.vh = evt.h; }
  const url = evt.url || "";
  const title = evt.title || "";
  if (url !== bd.lastUrl || title !== bd.lastTitle) {
    bd.lastUrl = url; bd.lastTitle = title;
    const box = $("#bdUrl");
    if (document.activeElement !== box && url) box.value = url;
    if (document.activeElement !== box) {
      bdState((title ? title.slice(0, 40) + " · " : "") + bdShort(url), true);
    }
  }
}

/* 面板坐标 → 页面坐标（图片是按页面尺寸等比显示的） */
function bdPoint(ev) {
  const r = $("#bdImg").getBoundingClientRect();
  const vw = bd.vw || r.width || 1;
  const vh = bd.vh || r.height || 1;
  const sx = (r.width || vw) / vw;
  const sy = (r.height || vh) / vh;
  const clamp = (v, hi) => Math.max(0, Math.min(hi, Math.round(v)));
  return { x: clamp((ev.clientX - r.left) / (sx || 1), vw),
           y: clamp((ev.clientY - r.top) / (sy || 1), vh) };
}

function bdSend(body) {
  return api("/api/browser/input", { method: "POST", body }).catch(() => null);
}

function bdGo(url) {
  const q = String(url || "").trim();
  if (!q) return;
  const looksUrl = /^https?:\/\//i.test(q) || /^[\w-]+(\.[\w-]+)+([/?#].*)?$/.test(q);
  const target = looksUrl
    ? (/^https?:\/\//i.test(q) ? q : "https://" + q)
    : "https://cn.bing.com/search?q=" + encodeURIComponent(q);
  bdCover("正在打开…", target);
  return api("/api/browser/nav", { method: "POST", body: { url: target } })
    .then((r) => { bdHideCover(); bd.lastUrl = ""; return r; })
    .catch((e) => { bdCover("打不开这个地址", e.message || "", true); });
}

async function bdTopSearch() {
  const q = $("#tsInput").value.trim();
  if (!q) { $("#tsInput").focus(); return; }
  $("#tsInput").value = "";
  const ok = await bdOpen();
  if (ok) await bdGo(q);
}

async function bdForward() {
  let c = null;
  try { c = await api("/api/browser/context"); } catch (e) { c = null; }
  if (!c || !c.ok) { toast("先在内置浏览器里把要转发的页面打开"); return; }
  const body = (c.selection || c.text || "").slice(0, 900).trim();
  const block = `【网页】${c.title || ""}\n${c.url}\n${body ? "\n" + body : ""}\n`;
  const inp = $("#input");
  inp.value = (inp.value.trim() ? inp.value.trimEnd() + "\n\n" : "") + block + "\n";
  autoResize();
  inp.focus();
  inp.selectionStart = inp.selectionEnd = inp.value.length;
  toast("已转发到输入框，补一句要我做什么");
}

function bindBrowser() {
  // 面板从顶栏下沿开始，顶栏就不会被压变形
  const syncTb = () => {
    const tb = $(".topbar");
    if (tb) document.documentElement.style.setProperty("--tb-h", tb.offsetHeight + "px");
  };
  syncTb();
  window.addEventListener("resize", syncTb);
  setTimeout(syncTb, 300);

  // 面板尺寸一变，页面跟着重排（这才是「内置」而不是「投屏」）
  let fitTimer = 0;
  const onFit = () => {
    clearTimeout(fitTimer);
    fitTimer = setTimeout(() => bdFit(false), 220);
  };
  if (window.ResizeObserver) {
    new ResizeObserver(onFit).observe($("#bdView"));
  }
  window.addEventListener("resize", onFit);

  $("#bdWide").onclick = () => {
    document.body.classList.toggle("bd-wide");
    setTimeout(() => bdFit(true), 240);
  };
  $("#bdCover").onclick = () => {
    if (!$("#bdCover").classList.contains("err")) return;
    bd.fails = 0;
    bdCover("正在重新连接…", "");
    bdOpen();
  };
  $("#btnBrowser").onclick = () => (bd.open ? bdClose() : bdOpen());
  $("#btnLang").onclick = (e) => { e.stopPropagation(); toggleLangMenu(); };
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#btnLang") && !e.target.closest("#langMenu")) {
      $("#langMenu") && $("#langMenu").classList.add("hidden");
    }
  });
  $("#btnForward").onclick = bdForward;
  $("#bdClose").onclick = bdClose;
  $("#bdReconnect").onclick = () => { bdStopStream(); bd.lastUrl = ""; bdOpen(); };

  $("#tsInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); bdTopSearch(); }
    if (e.key === "Escape") e.target.blur();
  });
  $("#bdUrl").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); bdGo($("#bdUrl").value); e.target.blur(); }
  });
  const nav = (action) => api("/api/browser/nav", { method: "POST", body: { action } })
    .then(() => { bd.lastUrl = ""; })
    .catch(() => toast("操作失败", true));
  $("#bdBack").onclick = () => nav("back");
  $("#bdFwd").onclick = () => nav("forward");
  $("#bdReload").onclick = () => nav("reload");
  $("#bdShot").onclick = async () => {
    try {
      const r = await api("/api/browser/shot", { method: "POST", body: {} });
      toast(r.ok ? "已截图：" + (r.path || "") : (r.error || "截图失败"), !r.ok);
    } catch (e) { toast(e.message, true); }
  };
  $("#bdClear").onclick = async () => {
    if (!confirm("清空内置浏览器的登录态？所有站点都要重新登录。")) return;
    try {
      await api("/api/browser/reset", { method: "POST", body: {} });
      bd.lastUrl = ""; bdHideCover(); bdStopStream();
      toast("登录态已清空");
      setTimeout(() => bdOpen(), 500);
    } catch (e) { toast(e.message, true); }
  };

  /* ---------- 指针：按下 / 拖动 / 抬起 分开发，才能选中文字、拖滑块 ---------- */
  const view = $("#bdView");
  let dragging = false;

  view.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    dragging = true;
    bd.drag = true;
    bd.lastMove = 0;
    try { view.setPointerCapture(ev.pointerId); } catch (e) {}
    const p = bdPoint(ev);
    bdSend({ kind: "down", x: p.x, y: p.y, button: "left" });
    $("#bdType").focus({ preventScroll: true });
  });

  view.addEventListener("pointermove", (ev) => {
    if (!dragging) return;
    const now = Date.now();
    if (now - bd.lastMove < 40) return;
    bd.lastMove = now;
    const p = bdPoint(ev);
    bdSend({ kind: "move", x: p.x, y: p.y, buttons: 1 });
  });

  const endDrag = (ev) => {
    if (!dragging) return;
    dragging = false;
    bd.drag = false;
    const p = bdPoint(ev);
    bdSend({ kind: "up", x: p.x, y: p.y, button: "left" });
  };
  view.addEventListener("pointerup", endDrag);
  view.addEventListener("pointercancel", () => { dragging = false; bd.drag = false; });
  view.addEventListener("dblclick", (ev) => {
    const p = bdPoint(ev);
    bdSend({ kind: "click", x: p.x, y: p.y, clickCount: 2 });
  });
  view.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    const p = bdPoint(ev);
    bdSend({ kind: "click", x: p.x, y: p.y, button: "right" });
  });
  view.addEventListener("dragstart", (ev) => ev.preventDefault());

  view.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const now = Date.now();
    if (now - bd.wheelAt < 55) return;
    bd.wheelAt = now;
    const p = bdPoint(ev);
    const k = ev.deltaMode === 1 ? 16 : (ev.deltaMode === 2 ? 400 : 1);
    bdSend({ kind: "wheel", x: p.x, y: p.y,
             dy: Math.round(ev.deltaY * k), dx: Math.round(ev.deltaX * k) });
  }, { passive: false });

  /* ---------- 键盘：字符走 input（输入法也能用），功能键/组合键单独发 ---------- */
  const ty = $("#bdType");
  ty.addEventListener("compositionstart", () => { bd.composing = true; });
  ty.addEventListener("compositionend", (e) => {
    bd.composing = false;
    const t = e.target.value;
    e.target.value = "";
    if (t) bdSend({ kind: "text", text: t });
  });
  ty.addEventListener("input", (e) => {
    if (bd.composing) return;
    const t = e.target.value;
    if (!t) return;
    e.target.value = "";
    bdSend({ kind: "text", text: t });
  });
  ty.addEventListener("paste", (e) => {
    const t = (e.clipboardData || window.clipboardData || {}).getData
      ? (e.clipboardData || window.clipboardData).getData("text") : "";
    if (!t) return;
    e.preventDefault();
    bdSend({ kind: "text", text: t });
  });
  ty.addEventListener("keydown", (e) => {
    if (bd.composing) return;
    const mods = [];
    if (e.ctrlKey) mods.push("ctrl");
    if (e.altKey) mods.push("alt");
    if (e.metaKey) mods.push("meta");
    if (e.key === "Escape") { e.preventDefault(); bdSend({ kind: "key", key: "Escape" }); return; }
    if (mods.length) {
      e.preventDefault();
      bdSend({ kind: "key", key: e.key, modifiers: mods });
      return;
    }
    if (BD_SPECIAL.includes(e.key)) {
      e.preventDefault();
      bdSend({ kind: "key", key: e.key });
    }
  });
  ty.addEventListener("blur", () => { bd.composing = false; });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K")) {
      e.preventDefault();
      $("#tsInput").focus();
      $("#tsInput").select();
    }
  });
}
/* ==================================================================== 文件面板
   图片 / Word / Excel / PPT / PDF / 文本，在应用里直接看，也能直接改。
   渲染全靠浏览器自己：docx 的段落、xlsx 的网格、pptx 的形状都是后端从
   zip+xml 里解出来的结构化数据，前端按 CSS 画出来 —— 不装任何渲染器。
   ==================================================================== */
const fd = {
  path: "", view: null, dirty: new Map(),
  sheet: 0, slide: 0, zoom: 1, loading: false, ro: null, label: "", readonly: false,
};

const FD_ICONS = {
  docx: "📄", xlsx: "📊", pptx: "📽", pdf: "📕",
  image: "🖼", text: "📝", csv: "📊", legacy: "📃", binary: "📃", dir: "📁",
};
const KIND_LABEL = {
  docx: "WORD", xlsx: "EXCEL", pptx: "PPT", pdf: "PDF", image: "图片",
  text: "文本", csv: "CSV", legacy: "旧格式", binary: "文件", dir: "文件夹",
};

function fdBodyEl() { return $("#fdBody"); }
function fdSafePath(p) { return encodeURIComponent(String(p || "")); }

/* ---------------- 打开 / 关闭 ---------------- */
async function fdOpen(path, label) {
  if (!path) { toast("没有可打开的文件", true); return; }
  const same = fd.path === String(path) && !$("#fdock").classList.contains("hidden");
  if (same && fd.dirty.size) {
    // 同一个文件你还改着没保存：别 reload 把你的改动冲掉（AI 只是 doc_view 看一眼也会走到这）
    toast(`这个文件你改的 ${fd.dirty.size} 处还没保存，面板先不动`, true);
    return;
  }
  if (typeof bd !== "undefined" && bd.open) bdClose();      // 两个抽屉不叠着挤
  fd.path = String(path);
  fd.label = label || "";
  document.body.classList.add("fd-open");
  $("#fdock").classList.remove("hidden");
  $("#fdName").textContent = fd.label || fdBaseName(fd.path);
  $("#fdSub").textContent = "正在打开…";
  $("#fdIco").textContent = "📄";
  $("#fdTabs").classList.add("hidden");
  fdBodyEl().className = "fd-body";
  fdBodyEl().innerHTML = '<div class="fd-note"><b>正在打开…</b></div>';
  fd.view = null;
  if ($("#fdEditBadge")) $("#fdEditBadge").classList.add("hidden");
  fdSetDirtyUi();
  await fdLoad();
}

function fdClose() {
  document.body.classList.remove("fd-open", "fd-wide");
  $("#fdock").classList.add("hidden");
  if ($("#fdEditBadge")) $("#fdEditBadge").classList.add("hidden");
  fd.dirty.clear();
  fd.view = null;
}

function fdBaseName(p) {
  return String(p || "").split(/[\\/]/).filter(Boolean).pop() || "文件";
}

async function fdLoad() {
  if (fd.loading) return;
  fd.loading = true;
  try {
    const v = await api("/api/files/view?path=" + fdSafePath(fd.path));
    if (!v || v.ok === false && v.error) throw new Error((v && v.error) || "打不开");
    fd.view = v;
    fd.dirty.clear();
    fd.sheet = 0;
    fd.slide = 0;
    fdRender();
  } catch (e) {
    fd.view = null;
    $("#fdSub").textContent = "打不开";
    fdBodyEl().className = "fd-body";
    fdBodyEl().innerHTML = "";
    fdBodyEl().appendChild(fdNote(
      "这个文件打不开",
      (e && e.message) || "未知原因",
      [["用系统程序打开", () => fdExternal()]],
    ));
    fdState("只读");
  } finally {
    fd.loading = false;
  }
}

function fdNote(title, text, actions) {
  const box = el('<div class="fd-note"></div>');
  box.appendChild(el(`<b>${esc(title)}</b>`));
  box.appendChild(el(`<p>${esc(text || "")}</p>`));
  for (const [label, fn] of actions || []) {
    const b = el(`<button class="fd-btn">${esc(label)}</button>`);
    b.onclick = fn;
    box.appendChild(b);
    box.appendChild(document.createTextNode(" "));
  }
  return box;
}

/* ---------------- 渲染分发 ---------------- */
function fdRender() {
  const v = fd.view;
  if (!v) return;
  if (v.ok === false) {
    $("#fdIco").textContent = "⚠️";
    $("#fdName").textContent = fd.label || v.name || fdBaseName(v.path);
    $("#fdSub").textContent = "打不开";
    fdBodyEl().className = "fd-body";
    fdBodyEl().innerHTML = "";
    fdBodyEl().appendChild(fdNote(v.kind === "dir" ? "这个文件夹打不开" : "这个文件打不开",
      v.warning || "格式不对或者文件损坏了",
      [["用系统程序打开", () => fdExternal()]]));
    fdState("只读");
    $("#fdSave").classList.add("hidden");
    if ($("#fdEditBadge")) $("#fdEditBadge").classList.add("hidden");
    return;
  }
  const kind = v.kind || "binary";
  const isDir = kind === "dir";
  const writable = v.writable !== false && v.editable !== false;
  fd.readonly = !writable || isDir;
  $("#fdSave").classList.toggle("hidden", fd.readonly || !v.editable);
  if ($("#fdDownload")) $("#fdDownload").classList.toggle("hidden", isDir);
  const canEditKind = ["docx", "xlsx", "csv", "pptx", "text"].includes(kind);
  const badge = $("#fdEditBadge");
  if (badge) badge.classList.toggle("hidden", fd.readonly || !v.editable || !canEditKind);

  $("#fdIco").textContent = FD_ICONS[kind] || "📃";
  $("#fdName").textContent = fd.label || v.name || fdBaseName(v.path);
  $("#fdName").title = v.path || "";
  $("#fdSub").textContent = isDir
    ? ["文件夹", v.count != null ? `${v.count} 项` : "",
       v.total ? fmtSize(v.total) : ""].filter(Boolean).join(" · ")
    : [KIND_LABEL[kind] || kind.toUpperCase(),
       v.size ? fmtSize(v.size) : "",
       v.mtime ? new Date(v.mtime * 1000).toLocaleString("zh-CN", { hour12: false }) : ""]
      .filter(Boolean).join(" · ");

  const body = fdBodyEl();
  body.className = "fd-body";
  body.innerHTML = "";
  $("#fdTabs").classList.add("hidden");
  $("#fdTabs").innerHTML = "";
  fdHint("");

  try {
    if (kind === "dir") fdRenderDir(v);
    else if (kind === "docx") fdRenderDocx(v);
    else if (kind === "xlsx" || kind === "csv") fdRenderSheets(v);
    else if (kind === "pptx") fdRenderPpt(v);
    else if (kind === "pdf") fdRenderPdf(v);
    else if (kind === "image") fdRenderImage(v);
    else if (kind === "text") fdRenderText(v);
    else {
      body.appendChild(fdNote(
        v.warning || "这个类型没有内置预览",
        "可以用系统程序打开，或者在对话里让我读它。",
        [["用系统程序打开", () => fdExternal()]],
      ));
    }
  } catch (e) {
    body.innerHTML = "";
    body.appendChild(fdNote("渲染失败", String(e && e.message || e), []));
  }

  if (v.warning && kind !== "binary" && kind !== "legacy") fdHint(v.warning);

  fdSetDirtyUi();
  requestAnimationFrame(fdFit);
}

/* ---------------- 缩放：纸和幻灯片按面板宽度等比缩 ---------------- */
function fdFit() {
  const body = fdBodyEl();
  const v = fd.view;
  if (!body || !v) return;
  let natural = 0;
  if (v.kind === "docx") natural = (v.page && v.page.w) || 794;
  else if (v.kind === "pptx") natural = (v.page && v.page.w) || 1280;
  if (!natural) return;
  let avail = body.clientWidth - 40;
  if (v.kind === "pptx" && window.innerWidth > 900) avail -= 120;
  const z = Math.max(0.4, Math.min(1.35, avail / natural));
  fd.zoom = z;
  document.documentElement.style.setProperty("--fd-zoom", z.toFixed(3));
}

/* ================================================================ 文件夹 */
function fdRenderDir(v) {
  const body = fdBodyEl();
  const wrap = el('<div class="fd-dir"></div>');

  if (v.parent) {
    const up = el('<button class="fd-dir-up" type="button"><span>↑</span> 上一级</button>');
    up.onclick = () => fdOpen(v.parent);
    wrap.appendChild(up);
  }

  const entries = v.entries || [];
  if (!entries.length) {
    wrap.appendChild(el('<div class="fd-empty">这个文件夹是空的</div>'));
  }
  for (const e of entries) {
    const row = el('<button class="fd-dir-row" type="button"></button>');
    row.appendChild(el(`<span class="fd-dir-ico">${e.dir ? "📁" : (FD_ICONS[e.kind] || "📃")}</span>`));
    row.appendChild(el(`<span class="fd-dir-name">${esc(e.name)}</span>`));
    row.appendChild(el(`<span class="fd-dir-meta">${e.dir ? "文件夹" : fmtSize(e.size)}</span>`));
    const when = e.mtime
      ? new Date(e.mtime * 1000).toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
      : "";
    row.appendChild(el(`<span class="fd-dir-time">${esc(when)}</span>`));
    row.title = e.path;
    row.onclick = () => fdOpen(e.path, e.name);
    wrap.appendChild(row);
  }
  if (v.truncated) {
    wrap.appendChild(el('<div class="fd-empty">文件太多，只列了前 800 个</div>'));
  }
  body.appendChild(wrap);
}

/* ================================================================ docx */
function fdRenderDocx(v) {
  const raw = v.page || {};
  const page = (raw.w > 0 && raw.h > 0) ? raw : { w: 794, h: 1123 };
  const m = raw.m || { t: 96, r: 87, b: 96, l: 87 };
  const doc = el('<div class="fd-doc"></div>');
  const paper = el(`<div class="fd-page" style="width:${page.w}px;min-height:${Math.min(page.h * 2, 4000)}px"></div>`);
  const pad = el('<div class="fd-pad"></div>');
  pad.style.setProperty("--fd-pt", m.t + "px");
  pad.style.setProperty("--fd-pr", m.r + "px");
  pad.style.setProperty("--fd-pb", m.b + "px");
  pad.style.setProperty("--fd-pl", m.l + "px");

  for (const b of v.blocks || []) {
    if (b.t === "table") pad.appendChild(fdDocxTable(b));
    else pad.appendChild(fdDocxPara(b));
  }
  paper.appendChild(pad);
  doc.appendChild(paper);
  fdBodyEl().appendChild(doc);
  fdState(fd.readonly ? "只读预览" : "可改：双击段落 / 表格格子", fd.readonly ? "" : "改完 Ctrl+S 存回原文件");
}

const FD_HL = { yellow: "#fff2a8", green: "#c8f0c8", cyan: "#c8f0f4", magenta: "#f8d0f0",
                blue: "#d0e4f8", red: "#f8d0d0", gray: "#e4e4e4" };

function fdDocxPara(b) {
  const p = el('<div class="fd-p"></div>');
  if (b.tt === "title") p.classList.add("title");
  else if (b.lv) p.classList.add("h" + Math.min(b.lv, 6));
  if (b.al) p.style.textAlign = b.al;
  if (b.ind) p.style.paddingLeft = b.ind + "px";
  if (b.bg) p.style.background = b.bg;

  if (b.li !== "" && b.li !== null && b.li !== undefined) {
    const mark = el('<span class="li-mark"></span>');
    mark.textContent = "• ";
    mark.style.paddingLeft = (Number(b.li) || 0) * 18 + "px";
    p.appendChild(mark);
  }
  const override = fd.dirty.get("b" + b.id);
  if (override) {
    p.appendChild(document.createTextNode(override.text));
  } else {
    for (const r of b.runs || []) {
      if (r.t === "img") {
        const img = el(`<img class="fd-inline-img" src="${fdAssetUrl(r.part)}" alt="">`);
        if (r.w) img.style.width = Math.min(r.w, 620) + "px";
        p.appendChild(img);
        continue;
      }
      const s = el('<span></span>');
      s.textContent = r.x;
      if (r.b) s.style.fontWeight = "700";
      if (r.i) s.style.fontStyle = "italic";
      if (r.u) s.style.textDecoration = "underline";
      if (r.st) s.style.textDecoration = "line-through";
      if (r.c) s.style.color = r.c;
      if (r.sz) s.style.fontSize = r.sz + "pt";
      if (r.hl) s.style.background = FD_HL[r.hl] || "#fff2a8";
      p.appendChild(s);
    }
    if (!(b.runs || []).length) p.appendChild(document.createTextNode("\u00a0"));
  }
  p.dataset.block = b.id;
  if (!fd.readonly) {
    p.classList.add("fd-editable");
    p.title = "双击编辑这一段";
    p.ondblclick = () => fdEditPara(p, b);
  }
  return p;
}

function fdDocxTable(b) {
  const t = el('<table class="fd-table"></table>');
  const cols = (b.cols || []).filter((x) => x > 0);
  if (cols.length) {
    const total = cols.reduce((a, x) => a + x, 0);
    const cg = el("<colgroup></colgroup>");
    for (const w of cols) cg.appendChild(el(`<col style="width:${(w / total * 100).toFixed(2)}%">`));
    t.appendChild(cg);
  }
  b.rows = b.rows || [];
  b.rows.forEach((row, ri) => {
    const tr = el("<tr></tr>");
    row.forEach((c, ci) => {
      if (c.vm === "continue") return;              // 纵向合并的续格不占位
      const td = el("<td></td>");
      if (c.span > 1) td.colSpan = c.span;
      let rs = 1;
      if (c.vm === "restart") {
        for (let k = ri + 1; k < b.rows.length; k++) {
          const below = b.rows[k][ci];
          if (below && below.vm === "continue") rs++;
          else break;
        }
      }
      if (rs > 1) td.rowSpan = rs;
      if (c.bg) td.style.background = c.bg;
      if (c.al) td.style.textAlign = c.al;
      const inner = el('<p></p>');
      if (c.lv) inner.style.fontWeight = "650";
      const cellText = fdCellOverride(b, ri, ci) ?? (c.text || "");
      inner.textContent = cellText;
      if (cellText.includes("\n")) inner.style.whiteSpace = "pre-wrap";   // 格子里的换行要显示出来
      td.appendChild(inner);
      if (!fd.readonly) {
        td.classList.add("fd-editable-cell");
        td.title = "双击改这个格子";
        td.ondblclick = () => fdEditDocxCell(td, b, ri, ci);
      }
      tr.appendChild(td);
    });
    t.appendChild(tr);
  });
  return t;
}

function fdCellOverride(b, ri, ci) {
  const hit = fd.dirty.get(`tc${b.tn}-${ri}-${ci}`);
  return hit ? hit.text : null;
}

function fdEditDocxCell(td, b, ri, ci) {
  if (fd.readonly) { toast("这个文件只能看，不能改", true); return; }
  if (fd.editing) return;
  const inner = td.querySelector("p") || td;
  const orig = fdCellOverride(b, ri, ci) ?? (b.rows[ri][ci].text || "");
  td.contentEditable = "true";
  td.classList.add("fd-editing");
  fd.editing = td;
  td.focus();
  const sel = window.getSelection();
  const rng = document.createRange();
  rng.selectNodeContents(inner);
  rng.collapse(false);
  sel.removeAllRanges();
  sel.addRange(rng);

  const finish = (save) => {
    td.onblur = null;
    td.onkeydown = null;
    td.contentEditable = "false";
    td.classList.remove("fd-editing");
    fd.editing = null;
    const text = (td.innerText || "").replace(/\u00a0/g, " ").replace(/\r/g, "").replace(/\n+$/, "");
    if (save && text !== orig) {
      fd.dirty.set(`tc${b.tn}-${ri}-${ci}`, { table: b.tn, row: ri, col: ci, text });
    }
    fdRender();
    if (save && text !== orig) fdSetDirtyUi();
  };
  td.onblur = () => finish(true);
  td.onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); finish(false); }
    if (e.key === "s" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); finish(true); fdSave(); }
  };
}

function fdEditPara(p, b) {
  if (fd.readonly) { toast("这个文件只能看，不能改（位置不允许写入）", true); return; }
  if (p.isContentEditable) return;
  fd.editing = p;
  p.dataset.orig = p.textContent;
  p.contentEditable = "true";
  p.classList.add("fd-editing");
  p.focus();
  const sel = window.getSelection();
  const rng = document.createRange();
  rng.selectNodeContents(p);
  rng.collapse(false);
  sel.removeAllRanges();
  sel.addRange(rng);

  const finish = (save) => {
    p.onblur = null;
    p.onkeydown = null;
    p.contentEditable = "false";
    p.classList.remove("fd-editing");
    fd.editing = null;
    const text = p.textContent.replace(/\u00a0/g, " ").replace(/\n+/g, " ");
    if (!save) { fdRender(); return; }
    if (text !== p.dataset.orig) {
      fd.dirty.set("b" + b.id, { block: b.id, text });
      fdSetDirtyUi();
    }
    fdRender();                                        // 重画以恢复格式
  };
  p.onblur = () => finish(true);
  p.onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); finish(false); }
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); finish(true); }
  };
}

/* ================================================================ xlsx / csv */
const FD_DEFAULT_COL = 92;
const FD_MAX_ROWS = 300;
const FD_MAX_COLS = 40;

function fdRenderSheets(v) {
  const tabs = $("#fdTabs");
  const sheets = v.sheets || [];
  if (sheets.length > 1) {
    tabs.classList.remove("hidden");
    sheets.forEach((s, i) => {
      const b = el(`<button class="fd-tab${i === fd.sheet ? " on" : ""}">${esc(s.name)}</button>`);
      b.onclick = () => { fd.sheet = i; fdRender(); };
      tabs.appendChild(b);
    });
  }
  const s = sheets[Math.min(fd.sheet, sheets.length - 1)];
  if (!s) {
    fdBodyEl().appendChild(fdNote("这个表是空的", "没有可见的工作表。", []));
    return;
  }
  if (!tabs.children.length) {
    const b = el(`<button class="fd-tab on">${esc(s.name)}</button>`);
    tabs.classList.remove("hidden");
    tabs.appendChild(b);
  }
  fdRenderGrid(v, s, fd.sheet);
}

function fdGridGeometry(s) {
  const dim = s.dim || {};
  const maxR = Math.min(Math.max(dim.r2 || 0, 1), FD_MAX_ROWS);
  const maxC = Math.min(Math.max(dim.c2 || 0, 1), FD_MAX_COLS);
  const widths = new Array(maxC).fill(FD_DEFAULT_COL);
  for (const c of s.cols || []) {
    for (let i = 0; i < (c.n || 1); i++) {
      const idx = (c.i || 0) + i;
      if (idx >= 0 && idx < maxC && c.w) widths[idx] = c.w;
    }
  }
  const map = {};
  for (const r of s.rows || []) map[r.r] = r;
  const merges = {};
  const skip = {};
  for (const ref of s.merges || []) {
    const m = /^([A-Z]+)(\d+):([A-Z]+)(\d+)$/.exec(ref);
    if (!m) continue;
    const c1 = fdColIdx(m[1]), r1 = +m[2], c2 = fdColIdx(m[3]), r2 = +m[4];
    merges[`${r1},${c1}`] = { rs: r2 - r1 + 1, cs: c2 - c1 + 1 };
    for (let r = r1; r <= r2; r++) {
      for (let c = c1; c <= c2; c++) {
        if (r !== r1 || c !== c1) skip[`${r},${c}`] = 1;
      }
    }
  }
  return { maxR, maxC, widths, map, merges, skip };
}

function fdColIdx(letters) {
  let n = 0;
  for (const ch of letters) n = n * 26 + (ch.charCodeAt(0) - 64);
  return n - 1;
}
function fdColName(i) {
  let s = "", n = i + 1;
  while (n) { const r = (n - 1) % 26; s = String.fromCharCode(65 + r) + s; n = Math.floor((n - 1) / 26); }
  return s;
}

function fdRenderGrid(v, s, sheetIdx) {
  const g = fdGridGeometry(s);
  const wrap = el('<div class="fd-sheetwrap"></div>');
  const table = el('<table class="fd-grid"></table>');
  const cg = el("<colgroup></colgroup>");
  cg.appendChild(el('<col style="width:42px">'));
  for (let c = 0; c < g.maxC; c++) cg.appendChild(el(`<col style="width:${g.widths[c]}px">`));
  table.appendChild(cg);

  const thead = el("<thead><tr></tr></thead>");
  thead.firstChild.appendChild(el('<th class="fd-corner"></th>'));
  for (let c = 0; c < g.maxC; c++) thead.firstChild.appendChild(el(`<th>${fdColName(c)}</th>`));
  table.appendChild(thead);

  const tbody = el("<tbody></tbody>");
  for (let r = 1; r <= g.maxR; r++) {
    const tr = el("<tr></tr>");
    tr.appendChild(el(`<td class="fd-rn">${r}</td>`));
    const row = g.map[r];
    if (row && row.h) tr.style.height = row.h + "px";
    for (let c = 0; c < g.maxC; c++) {
      if (g.skip[`${r},${c}`]) continue;
      const td = el("<td></td>");
      const cell = row && row.c ? row.c[c] : null;
      const ref = fdColName(c) + r;
      const mg = g.merges[`${r},${c}`];
      if (mg) { if (mg.rs > 1) td.rowSpan = mg.rs; if (mg.cs > 1) td.colSpan = mg.cs; }
      if (cell) {
        td.textContent = cell.v == null ? "" : String(cell.v);
        const st = cell.s || {};
        if (st.b) td.style.fontWeight = "700";
        if (st.i) td.style.fontStyle = "italic";
        if (st.u) td.style.textDecoration = "underline";
        if (st.c) td.style.color = st.c;
        if (st.bg) td.style.background = st.bg;
        if (st.al) td.style.textAlign = st.al;
        if (st.wrap) td.style.whiteSpace = "pre-wrap";
        if (st.sz) td.style.fontSize = Math.min(Math.max(st.sz * 1.05, 10), 26) + "px";
        if (cell.f) {
          td.classList.add("has-f");
          td.title = "公式：" + cell.f;
          const fm = el(`<span class="fd-fm">${esc(cell.f)}</span>`);
          td.appendChild(fm);
        }
      }
      td.dataset.ref = ref;
      td.dataset.sheet = String(sheetIdx);
      if (!fd.readonly) {
        td.classList.add("fd-editable");
        td.ondblclick = () => fdEditCell(td, ref, sheetIdx, cell);
      }
      td.onclick = () => {
        $$("#fdBody td.sel").forEach((x) => x.classList.remove("sel"));
        td.classList.add("sel");
        fdState(null, "选中 " + ref + (cell && cell.f ? "（公式 " + cell.f + "）" : ""));
      };
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  fdBodyEl().appendChild(wrap);

  const dim = s.dim || {};
  if ((dim.r2 || 0) > FD_MAX_ROWS || (dim.c2 || 0) > FD_MAX_COLS) {
    fdHint(`表比屏幕大，只画了前 ${FD_MAX_ROWS} 行 / ${FD_MAX_COLS} 列（数据没动）`);
  } else if (fd.readonly) {
    fdState("只读预览");
  } else {
    fdState("可改：双击单元格", "改完 Ctrl+S 存回原文件");
  }
}

function fdEditCell(td, ref, sheetIdx, cell) {
  if (fd.readonly) { toast("这个文件只能看，不能改（位置不允许写入）", true); return; }
  if (td.isContentEditable) return;
  fd.editing = td;
  const orig = cell ? String(cell.v == null ? "" : cell.v) : "";
  td.dataset.orig = orig;
  td.contentEditable = "true";
  td.classList.add("fd-editing", "sel");
  const f = td.querySelector(".fd-fm");
  if (f) f.style.display = "none";
  td.focus();
  const sel = window.getSelection();
  const rng = document.createRange();
  rng.selectNodeContents(td);
  sel.removeAllRanges();
  sel.addRange(rng);

  const finish = (save) => {
    td.onblur = null;
    td.onkeydown = null;
    td.contentEditable = "false";
    td.classList.remove("fd-editing");
    fd.editing = null;
    if (f) f.style.display = "";
    const text = td.textContent.replace(/\u00a0/g, " ").trim();
    td.textContent = text;
    if (f) td.appendChild(f);
    if (!save) { fdRender(); return; }
    if (text !== orig) {
      fd.dirty.set(`c${sheetIdx}!${ref}`, { sheet: sheetIdx, cell: ref, value: text });
      td.style.background = "#fff8e6";
      fdSetDirtyUi();
    }
  };
  td.onblur = () => finish(true);
  td.onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); finish(false); }
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); finish(true); }
  };
}

/* ================================================================ pptx */
function fdRenderPpt(v) {
  const page = v.page || { w: 1280, h: 720 };
  const slides = v.slides || [];
  if (!slides.length) {
    fdBodyEl().appendChild(fdNote("这份 PPT 里没有幻灯片", "", []));
    return;
  }
  fd.slide = Math.min(fd.slide, slides.length - 1);

  const wrap = el('<div class="fd-pptwrap"></div>');
  const thumbs = el('<div class="fd-thumbs"></div>');
  const stage = el('<div class="fd-stage"></div>');

  slides.forEach((s, i) => {
    const t = el(`<button class="fd-thumb${i === fd.slide ? " on" : ""}"><span>${i + 1}</span></button>`);
    t.style.background = s.bg || "#fff";
    t.onclick = () => { fd.slide = i; fdRender(); };
    if (i < 40) {                                  // 缩略图得看得出是哪一页
      const mini = el('<div class="fd-thumb-mini"></div>');
      const clone = fdSlideEl(v, s);
      const sc = 104 / ((v.page && v.page.w) || 1280);
      clone.style.zoom = 1;
      clone.style.transform = `scale(${sc})`;
      clone.style.transformOrigin = "0 0";
      clone.style.pointerEvents = "none";
      mini.appendChild(clone);
      t.appendChild(mini);
    }
    thumbs.appendChild(t);
  });

  stage.appendChild(fdSlideEl(v, slides[fd.slide]));
  wrap.appendChild(thumbs);
  wrap.appendChild(stage);
  fdBodyEl().appendChild(wrap);
  fdState(fd.readonly ? "只读预览" : "可改：双击文本框", fd.readonly ? "" : "改完 Ctrl+S 存回原文件");
}

function fdSlideEl(v, s) {
  const page = v.page || { w: 1280, h: 720 };
  const box = el(`<div class="fd-slide" style="width:${page.w}px;height:${page.h}px;background:${s.bg || "#fff"}"></div>`);
  for (let i = 0; i < (s.shapes || []).length; i++) {
    const sh = s.shapes[i];
    const d = el('<div class="fd-shape"></div>');
    d.style.left = sh.x + "px";
    d.style.top = sh.y + "px";
    d.style.width = sh.w + "px";
    d.style.height = sh.h + "px";
    if (sh.rot) d.style.transform = `rotate(${sh.rot}deg)`;

    if (sh.t === "img") {
      if (sh.part) {
        const img = el(`<img src="${fdAssetUrl(sh.part)}" alt="">`);
        d.appendChild(img);
      }
      box.appendChild(d);
      continue;
    }
    if (sh.t === "line") {
      d.style.background = sh.c || "#8a8a8a";
      d.style.height = "2px";
      box.appendChild(d);
      continue;
    }
    if (sh.t === "table") {
      const t = el('<table class="fd-table" style="width:100%;height:100%"></table>');
      for (const row of sh.rows) {
        const tr = el("<tr></tr>");
        for (const c of row) {
          const td = el("<td></td>");
          td.textContent = c;
          tr.appendChild(td);
        }
        t.appendChild(tr);
      }
      d.appendChild(t);
      box.appendChild(d);
      continue;
    }

    if (sh.fill) d.style.background = sh.fill;
    if (sh.line) d.style.border = "1px solid " + sh.line;

    const tx = el('<div class="fd-tx"></div>');
    if (sh.va === "ctr") tx.style.justifyContent = "center";
    else if (sh.va === "b") tx.style.justifyContent = "flex-end";

    for (const p of sh.paras || []) {
      const pr = el('<p class="fd-pr"></p>');
      if (p.al === "ctr") pr.style.textAlign = "center";
      else if (p.al === "r") pr.style.textAlign = "right";
      if (p.lv) pr.style.paddingLeft = p.lv * 18 + "px";
      if (p.bu && p.text) {
        const m = el('<span class="fd-bu" style="opacity:.7"></span>');
        m.textContent = p.bu + " ";
        pr.appendChild(m);
      }
      for (const r of p.runs || []) {
        const sp = el("<span></span>");
        sp.textContent = r.x;
        if (r.sz) sp.style.fontSize = (r.sz * 1.333).toFixed(1) + "px";
        if (r.b) sp.style.fontWeight = "700";
        if (r.i) sp.style.fontStyle = "italic";
        if (r.u) sp.style.textDecoration = "underline";
        if (r.c) sp.style.color = r.c;
        pr.appendChild(sp);
      }
      if (!(p.runs || []).length) pr.appendChild(document.createTextNode("\u00a0"));
      tx.appendChild(pr);
    }
    d.appendChild(tx);
    d.dataset.shape = i;
    if (v.editable && (sh.t === "shape")) {
      d.classList.add("fd-editable");
      d.style.cursor = "text";
      // 逐段编辑：整个文本框一起改会把段落结构拍平，改错地方
      d.ondblclick = (ev) => {
        const pr = (ev.target.closest && ev.target.closest(".fd-pr")) || tx.querySelector(".fd-pr");
        if (pr) fdEditShapePara(pr, i, sh);
      };
    }
    box.appendChild(d);
  }
  return box;
}

function fdEditShapePara(pr, shapeIdx, sh) {
  if (fd.readonly) { toast("这个文件只能看，不能改（位置不允许写入）", true); return; }
  if (pr.isContentEditable || fd.editing) return;
  const paraIdx = [...pr.parentNode.querySelectorAll(".fd-pr")].indexOf(pr);
  const bu = pr.querySelector(".fd-bu");
  const buTxt = bu ? bu.textContent : "";
  if (bu) bu.remove();
  const orig = pr.textContent.replace(/\u00a0/g, " ");
  pr.contentEditable = "true";
  pr.classList.add("fd-editing");
  pr.focus();
  const sel = window.getSelection();
  const rng = document.createRange();
  rng.selectNodeContents(pr);
  sel.removeAllRanges();
  sel.addRange(rng);

  const finish = (save) => {
    pr.onblur = null;
    pr.onkeydown = null;
    pr.contentEditable = "false";
    pr.classList.remove("fd-editing");
    fd.editing = null;
    const text = pr.textContent.replace(/\u00a0/g, " ").replace(/\r?\n/g, " ");
    if (!save) { fdRender(); return; }
    if (text.trim() !== orig.trim()) {
      fd.dirty.set(`p${fd.slide}.${shapeIdx}.${paraIdx}`, {
        slide: fd.slide, shape: shapeIdx, para: paraIdx, text: text.trim(),
      });
      fdSetDirtyUi();
    }
    fdRender();
  };
  pr.onblur = () => finish(true);
  pr.onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); finish(false); }
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); finish(true); }
  };
}

/* ================================================================ pdf / image / text */
function fdRenderPdf(v) {
  fdBodyEl().classList.add("center");
  const frame = el(`<iframe class="fd-pdf" src="/api/files/raw?path=${fdSafePath(fd.path)}#zoom=page-width"></iframe>`);
  fdBodyEl().appendChild(frame);
  fdState("PDF 只读（要改请用 Word/WPS 转成 docx）");
  const note = el('<div style="position:absolute;right:14px;bottom:12px;z-index:2"></div>');
  const b = el('<button class="fd-btn">打不开？下载看</button>');
  b.onclick = () => fdDownload();
  note.appendChild(b);
  fdBodyEl().appendChild(note);
}

function fdRenderImage(v) {
  fdBodyEl().classList.add("center");
  const wrap = el('<div class="fd-imgwrap"></div>');
  const src = `/api/files/raw?path=${fdSafePath(fd.path)}`;
  const img = el(`<img class="fd-img" src="${src}" alt="">`);
  img.onclick = () => fdLightbox(src, fd.label || v.name || fdBaseName(fd.path));
  wrap.appendChild(img);
  fdBodyEl().appendChild(wrap);

  const bar = el('<div class="fd-imgbar"></div>');
  const bView = el('<button class="fd-btn">全屏看</button>');
  bView.onclick = () => fdLightbox(src, fd.label || v.name || fdBaseName(fd.path));
  const bSave = el('<button class="fd-btn primary">另存为…</button>');
  bSave.onclick = fdDownload;
  bar.appendChild(bView);
  bar.appendChild(bSave);
  fdBodyEl().appendChild(bar);

  fdState(`只读 · ${v.w || "?"}×${v.h || "?"}px`, "点图片全屏看，可放大、可另存为");
}

/* 看图的浮层：滚轮缩放、拖动平移、双击切 1:1，右上角直接另存为。
   面板里那点地方看不清细节，而「点开大图」是最基本的要求。 */
function fdLightbox(src, title) {
  const mask = el('<div class="fd-light"></div>');
  const head = el('<div class="fd-light-top"></div>');
  const name = el('<span class="fd-light-name"></span>');
  name.textContent = title || "图片";
  const acts = el('<span class="fd-light-acts"></span>');
  const bSave = el('<button class="fd-btn primary">另存为…</button>');
  bSave.onclick = (e) => { e.stopPropagation(); fdSaveUrl(src, title || "图片"); };
  const bClose = el('<button class="fd-ic">✕</button>');
  bClose.onclick = (e) => { e.stopPropagation(); close(); };
  acts.appendChild(bSave);
  acts.appendChild(bClose);
  head.appendChild(name);
  head.appendChild(acts);

  const stage = el('<div class="fd-light-stage"></div>');
  const img = el(`<img src="${src}" alt="">`);
  stage.appendChild(img);
  const tip = el('<div class="fd-light-tip">滚轮缩放 · 拖动平移 · 双击 1:1 · Esc 关闭</div>');
  mask.appendChild(head);
  mask.appendChild(stage);
  mask.appendChild(tip);
  document.body.appendChild(mask);

  let scale = 1, fit = 1, tx = 0, ty = 0, drag = null;
  const apply = () => {
    img.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
  };
  const computeFit = () => {
    const r = stage.getBoundingClientRect();
    const iw = img.naturalWidth || r.width, ih = img.naturalHeight || r.height;
    fit = Math.min(1, (r.width - 40) / iw, (r.height - 40) / ih);
    if (!img.naturalWidth) fit = 1;
    scale = fit;
    tx = ty = 0;
    apply();
  };
  img.onload = computeFit;
  setTimeout(computeFit, 30);

  stage.addEventListener("wheel", (e) => {
    e.preventDefault();
    const k = e.deltaMode === 1 ? 0.05 : 0.0016;
    const next = Math.min(8, Math.max(0.1, scale * (1 - e.deltaY * k)));
    const r = stage.getBoundingClientRect();
    const cx = e.clientX - r.left - r.width / 2;
    const cy = e.clientY - r.top - r.height / 2;
    tx = cx - ((cx - tx) * next) / scale;
    ty = cy - ((cy - ty) * next) / scale;
    scale = next;
    apply();
  }, { passive: false });

  stage.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    drag = { x: e.clientX - tx, y: e.clientY - ty };
    stage.setPointerCapture(e.pointerId);
    stage.classList.add("drag");
  });
  stage.addEventListener("pointermove", (e) => {
    if (!drag) return;
    tx = e.clientX - drag.x;
    ty = e.clientY - drag.y;
    apply();
  });
  stage.addEventListener("pointerup", (e) => {
    drag = null;
    stage.classList.remove("drag");
    try { stage.releasePointerCapture(e.pointerId); } catch (_) {}
  });
  stage.addEventListener("dblclick", () => {
    if (Math.abs(scale - fit) < 0.01) { scale = Math.min(4, 1); tx = ty = 0; }
    else { scale = fit; tx = ty = 0; }
    apply();
  });

  const onKey = (e) => {
    if (e.key === "Escape") { e.preventDefault(); close(); }
    if (e.key === "0") { scale = fit; tx = ty = 0; apply(); }
  };
  function close() {
    document.removeEventListener("keydown", onKey, true);
    mask.remove();
  }
  document.addEventListener("keydown", onKey, true);
}

function fdRenderText(v) {
  const isMd = /\.(md|markdown)$/i.test(fd.path);
  if (isMd) {
    const box = el('<div class="fd-md"></div>');
    box.innerHTML = fdMarkdown(v.text || "");
    if (!fd.readonly) box.ondblclick = () => fdEditText(v, box);
    fdBodyEl().appendChild(box);
  } else {
    const pre = el('<pre class="fd-text"></pre>');
    pre.textContent = v.text || "";
    if (!fd.readonly) pre.ondblclick = () => fdEditText(v, pre);
    pre.style.margin = "0";
    fdBodyEl().appendChild(pre);
  }
  const lines = `${(v.meta && v.meta.lines) || 0} 行${v.encoding ? " · " + v.encoding : ""}`;
  if (fd.readonly) fdState(`只读 · ${lines}`);
  else fdState(`可改 · ${lines}`, "双击开始编辑，改完 Ctrl+S 保存");
}

/* 表格是文档里最常见的东西，聊天用的那个渲染器不认，这里补上 */
function fdMarkdown(text) {
  const tables = [];
  const lines = String(text || "").split("\n");
  const kept = [];
  const cells = (row) => row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((x) => x.trim());
  for (let i = 0; i < lines.length; i++) {
    const head = lines[i].trim();
    const sep = (lines[i + 1] || "").trim();
    if (/^\|.*\|$/.test(head) && /^\|[\s:|-]+\|$/.test(sep) && sep.includes("-")) {
      const headCells = cells(head);
      const rows = [];
      let j = i + 2;
      while (j < lines.length && /^\s*\|/.test(lines[j])) { rows.push(cells(lines[j])); j++; }
      const th = headCells.map((c) => `<th>${esc(c)}</th>`).join("");
      const tb = rows.map((r) => "<tr>" + r.map((c) => `<td>${esc(c)}</td>`).join("") + "</tr>").join("");
      tables.push(`<div class="fd-mdt"><table><thead><tr>${th}</tr></thead><tbody>${tb}</tbody></table></div>`);
      kept.push(`\u0000T${tables.length - 1}\u0000`);
      i = j - 1;
      continue;
    }
    kept.push(lines[i]);
  }
  let html = renderMarkdown(kept.join("\n"));
  html = html.replace(/\u0000T(\d+)\u0000/g, (_, n) => tables[+n]).replace(/<p>\s*<\/p>/g, "");
  return html;
}

function fdEditText(v, node) {
  if (fd.readonly) { toast("这个文件只能看，不能改（位置不允许写入）", true); return; }
  if (fd.editing) return;
  const orig = v.text || "";
  const ta = document.createElement("textarea");
  ta.className = "fd-textarea";
  ta.value = orig;
  ta.spellcheck = false;
  node.style.display = "none";
  node.after(ta);
  fd.editing = ta;
  ta.focus();
  const finish = (save) => {
    ta.onblur = null;
    ta.onkeydown = null;
    fd.editing = null;
    const text = ta.value.replace(/\r\n/g, "\n");
    ta.remove();
    node.style.display = "";
    if (save && text !== orig) {
      fd.dirty.set("t", { text, mode: "replace" });
      fdSetDirtyUi();
      fdState(`<b>1 处未保存</b>`, "Ctrl+S 存回原文件");
    }
  };
  ta.onblur = () => finish(true);
  ta.onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); finish(false); }
    if (e.key === "s" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); finish(true); fdSave(); }
  };
}

/* ================================================================ 资源 URL */
function fdAssetUrl(part) {
  return `/api/files/raw?path=${fdSafePath(fd.path)}&part=${fdSafePath(part)}`;
}

/* ================================================================ 保存 / 撤销 / 外部打开 */
function fdSetDirtyUi() {
  const n = fd.dirty.size;
  const save = $("#fdSave");
  save.classList.toggle("dirty", n > 0);
  save.textContent = n > 0 ? `保存 ${n}` : "保存";
  save.disabled = n === 0;
  $("#fdRevert").classList.toggle("hidden", n === 0);
  const v = fd.view;
  const can = !!(v && v.editable && !fd.readonly);
  save.classList.toggle("hidden", !can);
  if (n > 0) fdState(`<b>${n} 处未保存</b>`, "Ctrl+S 存回原文件");
}

function fdState(html, hint) {
  const s = $("#fdState");
  if (html !== null && html !== undefined) {
    if (String(html).startsWith("<b>")) s.innerHTML = String(html);
    else s.textContent = String(html);
  }
  if (hint !== undefined) fdHint(hint);
}

function fdHint(text) {
  $("#fdHint").textContent = text || "";
}

async function fdSave() {
  if (!fd.dirty.size) return;
  const edits = [...fd.dirty.values()];
  const btn = $("#fdSave");
  btn.disabled = true;
  btn.textContent = "保存中…";
  try {
    const r = await api("/api/files/save", { method: "POST", body: { path: fd.path, edits } });
    fd.view = r.view || fd.view;
    fd.dirty.clear();
    fdRender();
    toast(`已保存 ${r.changed} 处改动${r.backup ? "（旧版已备份）" : ""}`);
  } catch (e) {
    toast("保存失败：" + e.message, true);
    btn.disabled = false;
    fdSetDirtyUi();
  }
}

function fdRevert() {
  fd.dirty.clear();
  fdLoad();
  toast("已放弃未保存的改动");
}

async function fdExternal() {
  try {
    const r = await api("/api/files/open-external", { method: "POST", body: { path: fd.path } });
    if (!r.ok) toast(r.message || "打不开", true);
    else toast(r.message || "已交给系统程序");
  } catch (e) { toast(e.message, true); }
}

function fdDownload() {
  const name = fd.label || (fd.view && fd.view.upload_name) || fdBaseName(fd.path);
  fdSaveUrl(`/api/files/raw?path=${fdSafePath(fd.path)}&download=1`,
            name, `正在另存为「${name}」`);
}

/* 任意图片都能另存为：聊天里的生成结果、文档里嵌的图，都是同一套 */
function fdSaveUrl(url, name, tip) {
  const a = document.createElement("a");
  a.href = url;
  a.download = name || "图片";
  document.body.appendChild(a);
  a.click();
  a.remove();
  if (tip) toast(tip);
}

/* ================================================================ 绑定 */
function bindFilePanel() {
  $("#fdClose").onclick = fdClose;
  $("#fdSave").onclick = fdSave;
  $("#fdRevert").onclick = fdRevert;
  $("#fdExternal").onclick = fdExternal;
  $("#fdDownload").onclick = fdDownload;
  $("#fdWide").onclick = () => {
    document.body.classList.toggle("fd-wide");
    $("#fdWide").textContent = document.body.classList.contains("fd-wide") ? "还原" : "放大";
    requestAnimationFrame(fdFit);
  };

  document.addEventListener("keydown", (e) => {
    const open = !$("#fdock").classList.contains("hidden");
    if (!open) return;
    if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S")) {
      e.preventDefault();
      fdSave();
    } else if (e.key === "Escape" && !fd.editing) {
      fdClose();
    }
  });

  // 聊天里提到的文件 / 文件夹路径：点一下就在这个面板里打开
  document.addEventListener("click", (e) => {
    const a = e.target && e.target.closest && e.target.closest("a.path-link");
    if (!a) return;
    e.preventDefault();
    fdOpen(a.dataset.path);
  });

  // 聊天里生成的图、文档里嵌的图，点一下都能摊开看大图（以前点了没反应）
  document.addEventListener("click", (e) => {
    const img = e.target && e.target.closest && e.target.closest("img.gen-img, img.fd-inline-img");
    if (!img) return;
    if (e.target.closest(".fd-shape")) return;
    e.preventDefault();
    fdLightbox(img.src, img.alt || "图片");
  });

  if (window.ResizeObserver) {
    fd.ro = new ResizeObserver(() => fdFit());
    fd.ro.observe(fdBodyEl());
  }
}

/* ------------------------------------------------------------------ 人格 */
// 这一页是它「这个人」的档案：名字、性格、记得的事、替我回。
// 记忆的可见范围（who）是真在用的：起草回复时按对方身份过滤，不是标签。
const SOUL_TABS = [
  ["who", "soul.tab_who", "我是谁"],
  ["mem", "soul.tab_mem", "我记得"],
  ["traits", "soul.tab_traits", "我这个人"],
  ["reply", "soul.tab_reply", "替我回"],
  ["log", "soul.tab_log", "我做过什么"],
];

async function panelSoul(force = false) {
  const body = $("#panelBody");
  // /?panel=soul&tab=mem 可以直接落到某一页
  const qTab = new URLSearchParams(location.search).get("tab");
  if (qTab && SOUL_TABS.some((x) => x[0] === qTab)) state.soulTab = qTab;
  body.innerHTML = `<div class="empty">正在读它的人格…</div>`;
  let d;
  try {
    d = await api("/api/soul" + (state.soulPass ? "?pass=" + encodeURIComponent(state.soulPass) : ""));
  } catch (e) {
    body.innerHTML = `<div class="empty">读不到：${esc(e.message)}</div>`;
    return;
  }
  state.soulData = d;
  if (d.locked === true) return renderSoulLock(body);
  renderSoul(body);
}

function renderSoulLock(body) {
  body.innerHTML = "";
  const c = el(`<div class="card soul-lock">
    <div class="sl-ico">🔒</div>
    <h3>${esc(t("soul.locked", "这一页被专用密码锁着，输一次才能看"))}</h3>
    <p class="sub">密码只用来开这一页。它记的事、它替你起草的话，全在这后面。</p>
    <div class="row" style="gap:8px;margin-top:10px">
      <input class="input" id="soulPw" type="password" placeholder="专用密码" style="flex:1" />
      <button class="btn btn-accent" id="soulGo">${esc(t("soul.unlock", "解锁"))}</button>
    </div>
  </div>`);
  body.appendChild(c);
  const go = async () => {
    const pw = c.querySelector("#soulPw").value;
    if (!pw) return;
    try {
      const r = await api("/api/soul?pass=" + encodeURIComponent(pw));
      if (r.locked) { toast("密码不对", true); return; }
      state.soulPass = pw;
      sessionStorage.setItem("soulPass", pw);
      state.soulData = r;
      renderSoul($("#panelBody"));
    } catch (e) { toast(e.message, true); }
  };
  c.querySelector("#soulGo").onclick = go;
  c.querySelector("#soulPw").onkeydown = (e) => { if (e.key === "Enter") go(); };
}

function soulApi(action, payload = {}) {
  return api("/api/soul", { method: "POST", body: { action, pass: state.soulPass, ...payload } });
}

function renderSoul(body) {
  const d = state.soulData || {};
  const me = d.identity || {};
  const b = d.body || {};
  body.innerHTML = "";

  // ---- 头：名字 + 现在的我（el() 只取第一个元素，所以两块必须包在同一层里）
  const head = el(`<div class="soul-headwrap"><div class="soul-head">
    <div class="sh-ava">${esc((me.name || "A").slice(0, 1).toUpperCase())}</div>
    <div class="sh-t">
      <div class="sh-name">
        <input class="sh-in" id="soulName" value="${esc(me.name || "")}" maxlength="24" />
        <button class="btn btn-sm" id="soulRename">${esc(t("soul.rename", "改名"))}</button>
      </div>
      <div class="sh-sub">${esc(me.user_name ? "替 " + me.user_name + " 干活" : "还没写它是谁的人")}
        <span class="sh-sep">·</span> 记得 ${d.stats?.memories || 0} 件
        <span class="sh-sep">·</span> ${d.stats?.traits || 0} 项性格分</div>
    </div>
    <button class="btn btn-sm ghost" id="soulSay" title="让它随口说一句（具身状态）">${esc(t("soul.say", "说一句"))}</button>
  </div>
  <div class="soul-body-card">
    <div class="sbc-l"><span class="sbc-dot ${b.working ? "on" : ""}"></span>
      <b>${esc(b.doing || "待命")}</b>
      <span class="sbc-where">${esc(b.where || "")}</span></div>
    <div class="sbc-r"><span>${esc(b.mood || "平静")}</span>
      <div class="sbc-bar"><i style="width:${Math.max(4, Math.min(100, b.energy || 0))}%"></i></div>
      <span class="sbc-e">${b.energy || 0}</span></div>
  </div></div>`);
  body.appendChild(head);
  head.querySelector("#soulRename").onclick = async () => {
    const nv = head.querySelector("#soulName").value.trim();
    if (!nv) return;
    try {
      state.soulData = await soulApi("rename", { name: nv });
      toast("好，它现在叫 " + nv);
      $("#brandName").textContent = nv;
      $("#welcomeName").textContent = nv;
      renderSoul(body);
    } catch (e) { toast(e.message, true); }
  };
  head.querySelector("#soulSay").onclick = async () => {
    try {
      const r = await api("/api/soul", { method: "POST",
        body: { action: "chatter", pass: state.soulPass } });
      toast(t("soul.say_toast", "它说：") + (r.text || "…"));
    } catch (e) { toast(e.message, true); }
  };

  // ---- 五个页签
  const tabs = el(`<div class="soul-tabs"></div>`);
  for (const [id, key, fb] of SOUL_TABS) {
    const b2 = el(`<button class="${state.soulTab === id ? "on" : ""}" data-id="${id}">${esc(t(key, fb))}</button>`);
    b2.onclick = () => { state.soulTab = id; renderSoul(body); };
    tabs.appendChild(b2);
  }
  body.appendChild(tabs);
  const pane = el(`<div class="soul-pane"></div>`);
  body.appendChild(pane);
  ({ who: soulWho, mem: soulMem, traits: soulTraits, reply: soulReply, log: soulLog })[state.soulTab](pane);
}

function soulWho(pane) {
  const d = state.soulData || {};
  const me = d.identity || {};
  pane.innerHTML = `
    <div class="card">
      <h3>${esc(t("soul.work_for", "它替谁干活"))}</h3>
      <p class="sub">${esc(t("soul.work_for_sub", "这一段会进系统提示：它每次说话、替你回，都按这个口径来。"))}</p>
      <div class="field"><label>${esc(t("soul.f_user", "你的称呼"))}</label>
        <input class="input" id="swUser" value="${esc(me.user_name || "")}" placeholder="比如：老周" /></div>
      <div class="field"><label>${esc(t("soul.f_persona", "它是谁（性格自述）"))}</label>
        <textarea class="input" id="swPersona" rows="3" placeholder="比如：话不多，先想再做；看不惯糊弄；对熟人有点贫">${esc(me.persona || "")}</textarea></div>
      <div class="field"><label>${esc(t("soul.f_tone", "说话方式"))}</label>
        <input class="input" id="swTone" value="${esc(me.tone || "")}" placeholder="比如：句子短，少用感叹号，先说结论" /></div>
      <div class="field"><label>${esc(t("soul.f_values", "底线与看重的东西"))}</label>
        <textarea class="input" id="swValues" rows="3" placeholder="比如：不替人做决定；不承诺做不到的时间；答应的事有回音">${esc(me.values || "")}</textarea></div>
      <button class="btn btn-accent" id="swSave">${esc(t("soul.save", "保存"))}</button>
    </div>
    <div class="card">
      <h3>${esc(t("soul.lock_h", "这一页的锁"))}</h3>
      <p class="sub">${esc(t("soul.lock_sub", "设了密码，打开「人格」就要输一次；它记的私事、替你起草的话都在后面。"))}</p>
      <div class="row" style="gap:8px">
        <input class="input" id="swPass" type="password" placeholder="${me.locked ? "原密码" : "新密码（至少 4 位）"}" style="flex:1" />
        <input class="input" id="swPass2" type="password" placeholder="新密码；留空=取消锁" style="flex:1" />
        <button class="btn btn-sm" id="swPassGo">${me.locked ? "修改" : "设置"}</button>
      </div>
    </div>`;
  pane.querySelector("#swSave").onclick = async () => {
    try {
      state.soulData = await soulApi("identity", {
        user_name: pane.querySelector("#swUser").value.trim(),
        persona: pane.querySelector("#swPersona").value.trim(),
        tone: pane.querySelector("#swTone").value.trim(),
        values: pane.querySelector("#swValues").value.trim(),
      });
      toast("记住了");
      renderSoul($("#panelBody"));
    } catch (e) { toast(e.message, true); }
  };
  pane.querySelector("#swPassGo").onclick = async () => {
    const old = me.locked ? pane.querySelector("#swPass").value : "";
    const nw = me.locked ? pane.querySelector("#swPass2").value : pane.querySelector("#swPass").value;
    try {
      const r = await api("/api/soul/pass", { method: "POST", body: { old, new: nw, pass: state.soulPass } });
      state.soulPass = nw || "";
      sessionStorage.setItem("soulPass", state.soulPass);
      state.soulData = r;
      toast(nw ? "锁上了，下次要输密码" : "锁已取消");
      renderSoul($("#panelBody"));
    } catch (e) { toast(e.message, true); }
  };
}

function soulMem(pane) {
  const d = state.soulData || {};
  const mems = d.memories || [];
  const topics = d.topics || [];
  const scopes = d.scopes || [];
  const filter = state.soulMemFilter || "";
  pane.innerHTML = `
    <div class="card soul-add">
      <h3>${esc(t("soul.mem_h", "记一件事"))}</h3>
      <textarea class="input" id="smWhat" rows="2" placeholder="一句话说清：谁、什么时候、什么事。比如：上周三在滨江见了王工，谈网关重试上限"></textarea>
      <div class="sm-row">
        <select class="input" id="smTopic">${topics.map((x) =>
          `<option value="${x.key}">${esc(x.label)}</option>`).join("")}</select>
        <input class="input" id="smAt" type="date" />
        <input class="input" id="smFeel" placeholder="当时的感受（可选）" />
      </div>
      <div class="sm-who"><span>${esc(t("soul.who_can", "谁能知道："))}</span>${scopes.map((s) => `
        <label><input type="checkbox" value="${s.key}" ${s.key === "self" ? "" : ""} />${esc(s.label)}</label>`).join("")}
      </div>
      <p class="sm-tip">不勾就等于「只有我自己」。选了类别会自动带上这一类默认给谁看。</p>
      <button class="btn btn-accent" id="smAdd">${esc(t("soul.add", "记一件事"))}</button>
    </div>
    <div class="sm-filter">
      <button class="chip ${!filter ? "on" : ""}" data-t="">${esc(t("soul.all", "全部"))} ${mems.length}</button>
      ${topics.map((x) => `<button class="chip ${filter === x.key ? "on" : ""}" data-t="${x.key}">${esc(x.label)}
        ${mems.filter((m) => m.topic === x.key).length}</button>`).join("")}
    </div>
    <div class="sm-list"></div>`;
  const list = pane.querySelector(".sm-list");
  const shown = filter ? mems.filter((m) => m.topic === filter) : mems;
  if (!shown.length) {
    list.appendChild(el(`<div class="empty">${esc(t("soul.empty", "还空着"))} —— 点上面记一件。</div>`));
  }
  for (const m of shown) {
    const row = el(`<div class="sm-item">
      <div class="smi-top"><span class="smi-at">${esc(m.at || "")}</span>
        <span class="smi-topic">${esc(m.topic_label || "未分类")}</span>
        <span class="smi-who">${esc((m.who_labels || []).join("、") || "只有我自己")}</span>
        <button class="smi-del" title="删掉这条">×</button></div>
      <div class="smi-what">${esc(m.what)}</div>
      ${m.feel ? `<div class="smi-feel">当时：${esc(m.feel)}</div>` : ""}
      ${m.src === "chat" ? `<div class="smi-src">从聊天里记住的</div>` : ""}
    </div>`);
    row.querySelector(".smi-del").onclick = async () => {
      if (!confirm("删掉这条记忆？")) return;
      try {
        state.soulData = await soulApi("forget", { id: m.id });
        renderSoul($("#panelBody"));
      } catch (e) { toast(e.message, true); }
    };
    list.appendChild(row);
  }
  pane.querySelectorAll(".sm-filter .chip").forEach((b) => {
    b.onclick = () => { state.soulMemFilter = b.dataset.t; renderSoul($("#panelBody")); };
  });
  pane.querySelector("#smAdd").onclick = async () => {
    const what = pane.querySelector("#smWhat").value.trim();
    if (!what) { toast("先写要记什么", true); return; }
    const who = [...pane.querySelectorAll(".sm-who input:checked")].map((x) => x.value);
    try {
      state.soulData = await soulApi("remember", {
        what, topic: pane.querySelector("#smTopic").value,
        at: pane.querySelector("#smAt").value,
        feel: pane.querySelector("#smFeel").value.trim(),
        who: who.length ? who : null,
        kind: "thing",
      });
      toast("记住了");
      renderSoul($("#panelBody"));
    } catch (e) { toast(e.message, true); }
  };
}

function soulTraits(pane) {
  const d = state.soulData || {};
  const groups = d.traits || [];
  pane.innerHTML = `<p class="sm-tip" style="margin:0 0 10px">
    ${esc(t("soul.traits_hint", "48 项，1–100。它自己会在对话里调，你也可以直接拖。没动过的按 50 算，不写进提示词。"))}</p>
    <div class="st-groups"></div>`;
  const wrap = pane.querySelector(".st-groups");
  for (const g of groups) {
    const card = el(`<div class="card st-card">
      <div class="st-hd"><b>${esc(g.label)}</b><span>${g.known}/${g.items.length} · 均 ${g.avg}</span></div>
      <div class="st-rows"></div></div>`);
    const rows = card.querySelector(".st-rows");
    for (const it of g.items) {
      const row = el(`<div class="st-row">
        <span class="st-lb" title="${esc(it.lo)} / ${esc(it.hi)}">${esc(it.label)}</span>
        <input type="range" min="1" max="100" value="${it.value}" />
        <span class="st-v">${it.value}</span>
        <span class="st-d">${it.data ? esc(it.value < 40 ? it.lo : it.value > 60 ? it.hi : "看情况") : "没定"}</span>
      </div>`);
      const rng = row.querySelector("input");
      const val = row.querySelector(".st-v");
      const desc = row.querySelector(".st-d");
      rng.oninput = () => {
        val.textContent = rng.value;
        desc.textContent = +rng.value < 40 ? it.lo : +rng.value > 60 ? it.hi : "看情况";
      };
      rng.onchange = async () => {
        try {
          await soulApi("trait", { key: it.key, value: +rng.value });
          it.value = +rng.value;
          it.data = true;
        } catch (e) { toast(e.message, true); }
      };
      rows.appendChild(row);
    }
    wrap.appendChild(card);
  }
}

function soulReply(pane) {
  const d = state.soulData || {};
  const scopes = d.scopes || [];
  const hist = d.replies || [];
  pane.innerHTML = `
    <div class="card">
      <h3>${esc(t("soul.reply_h", "替我回一条"))}</h3>
      <p class="sub">${esc(t("soul.reply_sub", "它按你的性格和记忆起草，只起草。发不发、改不改，你自己定。"))}</p>
      <textarea class="input" id="srIn" rows="3" placeholder="把对方的话粘进来。比如：王工问「那个网关重试到底怎么定的，今天能给个准话吗」"></textarea>
      <div class="sm-row">
        <select class="input" id="srWho">${scopes.map((s) =>
          `<option value="${s.key}" ${s.key === "colleague" ? "selected" : ""}>对方是：${esc(s.label)}</option>`).join("")}</select>
        <input class="input" id="srTone" placeholder="这次的口吻（可选）：客气但不松口" />
      </div>
      <button class="btn btn-accent" id="srGo">${esc(t("soul.draft", "起草回复"))}</button>
      <div class="sr-out hidden" id="srOut"></div>
    </div>
    ${hist.length ? `<div class="card"><h3>最近替你说过的</h3><div class="sr-hist"></div></div>` : ""}`;
  const out = pane.querySelector("#srOut");
  pane.querySelector("#srGo").onclick = async () => {
    const incoming = pane.querySelector("#srIn").value.trim();
    if (!incoming) { toast("先粘对方说的话", true); return; }
    const btn = pane.querySelector("#srGo");
    btn.disabled = true; btn.textContent = "在写…";
    try {
      const r = await api("/api/soul/reply", { method: "POST", body: {
        incoming, to_who: pane.querySelector("#srWho").value,
        tone: pane.querySelector("#srTone").value.trim(), pass: state.soulPass } });
      out.classList.remove("hidden");
      out.innerHTML = `<div class="sr-draft">${esc(r.draft)}</div>
        ${(r.risks || []).length ? `<div class="sr-risk">⚠ ${esc(r.risks.join("；"))}</div>` : ""}
        ${(r.used_memories || []).length ? `<div class="sr-used">用到了：${r.used_memories.map((m) => esc(m.what.slice(0, 28))).join(" · ")}</div>` : ""}
        <div class="row" style="gap:8px;margin-top:8px">
          <button class="btn btn-sm" id="srCopy">${esc(t("soul.copy", "复制"))}</button>
          <span class="sm-tip" style="margin:0">${esc(t("soul.reply_note", "它只起草，不会替你发出去 —— 发之前你看一遍。"))}</span>
        </div>`;
      out.querySelector("#srCopy").onclick = () => copyText(r.draft);
      state.soulData.replies = r.replies || hist;
    } catch (e) { toast(e.message, true); }
    btn.disabled = false; btn.textContent = t("soul.draft", "起草回复");
  };
  const histBox = pane.querySelector(".sr-hist");
  if (histBox) {
    for (const h of hist.slice(0, 8)) {
      histBox.appendChild(el(`<div class="sr-h">
        <div class="sr-hi">${esc((h.incoming || "").slice(0, 60))}</div>
        <div class="sr-hd">${esc((h.draft || "").slice(0, 120))}</div>
        <div class="sr-hm">${esc(h.channel || "")} ${h.sent ? "· 已发出" : "· 草稿"}</div>
      </div>`));
    }
  }
}

function soulLog(pane) {
  const d = state.soulData || {};
  const logs = d.logs || [];
  pane.innerHTML = `
    <div class="card">
      <h3>${esc(t("soul.log_h", "它自己的成长记录"))}</h3>
      <p class="sub">${esc(t("soul.log_sub", "干了什么、学到什么、什么时候改的名 —— 这些是「进化」的底账，也可以喂给训练。"))}</p>
      <div class="row" style="gap:8px">
        <input class="input" id="slText" placeholder="补一条：这次我学到……" style="flex:1" />
        <button class="btn btn-sm" id="slAdd">记下</button>
      </div>
    </div>
    <div class="sl-list"></div>`;
  const list = pane.querySelector(".sl-list");
  if (!logs.length) list.appendChild(el(`<div class="empty">还没有记录。</div>`));
  for (const g of logs) {
    const when = g.at ? new Date(g.at * 1000).toLocaleString() : "";
    list.appendChild(el(`<div class="sl-item">
      <span class="sl-k">${esc(g.kind || "")}</span>
      <span class="sl-t">${esc(g.text || "")}</span>
      <span class="sl-w">${esc(when)}</span></div>`));
  }
  pane.querySelector("#slAdd").onclick = async () => {
    const text = pane.querySelector("#slText").value.trim();
    if (!text) return;
    try {
      state.soulData = await soulApi("log", { text });
      renderSoul($("#panelBody"));
    } catch (e) { toast(e.message, true); }
  };
}

/* --------------------------------------------------------------------- run */
init();
