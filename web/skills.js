/* 技能市场前端。纯原生，没有构建步骤 —— 这个页面要能单独部署、单独打开。

   两块内容：上面是「官方技能库」的分类目录，下面是列表。
   目录和列表读的是同一张表，官方条目只是 official=1 而已，
   所以分类里点进去看到的就是列表本身，不需要第二套接口。 */
(function () {
  'use strict';

  var state = {
    sort: 'hot',
    scope: 'all',
    q: '',
    cat: '',
    page: 1,
    size: 24,
    items: [],
    total: 0,
    cats: [],
    loading: false
  };
  var $ = function (id) { return document.getElementById(id); };

  /* 所有用户提交的内容都要走这里再进 DOM。
     技能名、简介、标签都是别人填的，直接拼 HTML 等于把 XSS 送给第一个来访者。 */
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok || d.ok === false) {
          throw new Error(d.error || ('HTTP ' + r.status));
        }
        return d;
      });
    });
  }

  var toastTimer;
  function toast(msg) {
    var t = $('toast');
    t.textContent = msg;
    t.classList.add('on');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove('on'); }, 2600);
  }

  function num(n) {
    n = Number(n) || 0;
    if (n >= 10000) return (n / 10000).toFixed(1).replace(/\.0$/, '') + 'w';
    if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return String(n);
  }

  function timeAgo(sec) {
    var d = Date.now() / 1000 - (Number(sec) || 0);
    if (d < 3600) return Math.max(1, Math.round(d / 60)) + ' 分钟前';
    if (d < 86400) return Math.round(d / 3600) + ' 小时前';
    if (d < 2592000) return Math.round(d / 86400) + ' 天前';
    return new Date((Number(sec) || 0) * 1000).toLocaleDateString('zh-CN');
  }

  /* ---------------- 分类目录 ---------------- */
  function loadCats() {
    api('/api/skills/cats').then(function (d) {
      state.cats = d.cats || [];
      renderCats();
      fillCatSelect();
      $('libN').textContent = '精选 ' + num(d.picked_total || 0) + ' · 收录 ' +
        num((d.official_total || 0) - (d.picked_total || 0)) + ' · ' +
        state.cats.length + ' 个分类';
      if ($('guideOff')) $('guideOff').textContent = num(d.official_total) + ' 条';
    }).catch(function (e) {
      $('cats').innerHTML = '<div class="cat-card"><div class="cat-ico">⚠️</div>' +
        '<div class="cat-body"><div class="cat-name">目录没拉住</div>' +
        '<p class="cat-desc">' + esc(e.message) + '</p></div></div>';
    });
  }

  function renderCats() {
    var box = $('cats');
    box.innerHTML = state.cats.map(function (c) {
      return '<button class="cat-card' + (state.cat === c.id ? ' on' : '') +
        '" data-cat="' + esc(c.id) + '" type="button">' +
          '<span class="cat-ico">' + esc(c.icon) + '</span>' +
          '<span class="cat-body">' +
            '<span class="cat-name">' + esc(c.name) +
              '<em>' + num(c.count) + ' 个</em></span>' +
            '<span class="cat-desc">' + esc(c.desc) + '</span>' +
          '</span>' +
        '</button>';
    }).join('');
  }

  function fillCatSelect() {
    var sel = $('fCat');
    if (!sel) return;
    var cur = sel.value;
    sel.innerHTML = '<option value="">选一个分类…</option>' +
      state.cats.map(function (c) {
        return '<option value="' + esc(c.id) + '">' + esc(c.icon) + ' ' +
          esc(c.name) + '（' + num(c.count) + '）</option>';
      }).join('');
    sel.value = cur;
  }

  /* ---------------- 列表 ---------------- */
  function load() {
    if (state.loading) return;
    state.loading = true;
    var pages = Math.max(1, Math.ceil(state.total / state.size));
    if (state.page > pages) state.page = pages;
    var offset = (state.page - 1) * state.size;
    var url = '/api/skills/pub?sort=' + encodeURIComponent(state.sort) +
              '&scope=' + encodeURIComponent(state.scope) +
              '&cat=' + encodeURIComponent(state.cat) +
              '&limit=' + state.size + '&offset=' + offset +
              '&q=' + encodeURIComponent(state.q);
    api(url).then(function (d) {
      state.items = d.items || [];
      state.total = d.total || 0;
      renderScopes(d.scopes || []);
      renderSorts(d.sorts || []);
      renderNow();
      renderList();
      renderPager();
    }).catch(function (e) {
      $('list').innerHTML = '<div class="empty"><h2>列表没拉住</h2><p>' +
        esc(e.message) + '</p><button class="btn" onclick="location.reload()">重试</button></div>';
    }).then(function () { state.loading = false; });
  }

  function loadStats() {
    api('/api/skills/pub/stats').then(function (d) {
      $('kpi').innerHTML =
        '<div>技能<b>' + num(d.skills) + '</b></div>' +
        '<div>点赞<b>' + num(d.likes) + '</b></div>' +
        '<div>安装<b>' + num(d.uses) + '</b></div>';
    }).catch(function () { /* 统计挂了不影响列表 */ });
  }

  function renderScopes(list) {
    if (!list.length) list = [{ id: 'all', label: '全部' }];
    $('scopes').innerHTML = list.map(function (s) {
      return '<button class="tab' + (s.id === state.scope ? ' on' : '') +
             '" data-scope="' + esc(s.id) + '">' + esc(s.label) + '</button>';
    }).join('');
  }

  function renderSorts(list) {
    if (!list.length) list = [{ id: 'hot', label: '热门' }, { id: 'new', label: '最新' }];
    $('sorts').innerHTML = list.map(function (s) {
      return '<button class="tab' + (s.id === state.sort ? ' on' : '') +
             '" data-sort="' + esc(s.id) + '">' + esc(s.label) + '</button>';
    }).join('');
  }

  function renderNow() {
    var cat = state.cats.filter(function (c) { return c.id === state.cat; })[0];
    var now = $('now');
    if (cat) {
      $('nowText').textContent = cat.icon + ' ' + cat.name;
      now.classList.add('on');
    } else {
      now.classList.remove('on');
    }
    $('cnt').textContent = state.total ? ('共 ' + num(state.total) + ' 个' +
      (state.q ? '，关键词「' + state.q + '」' : '')) : '';
  }

  function card(it) {
    var top3 = it.rank <= 3 && state.scope !== 'official' ? ' top' : '';
    var tags = (it.tag_list || []).map(function (t) {
      return '<span class="tag">' + esc(t) + '</span>';
    }).join('');
    var badge = '';
    if (it.tier === 1) {
      badge = '<span class="official" title="精选：仓库逐条看过，可以直接装">精选</span>';
    } else if (it.tier === 2) {
      badge = '<span class="picked" title="目录收录：来自公开索引，没逐条核验，装前会让你确认">收录</span>';
    } else if (it.host) {
      badge = '<span class="host">' + esc(it.host) + '</span>';
    }
    return '' +
      '<article class="card" data-id="' + esc(it.id) + '">' +
        '<span class="rank' + top3 + '">#' + it.rank + '</span>' +
        '<div class="head">' +
          '<div class="name">' + esc(it.name) + '</div>' + badge +
        '</div>' +
        '<div class="catline"><span class="i">' + esc(it.cat_icon || '📦') + '</span>' +
          esc(it.cat_name || '其他') +
          (it.tier && it.host ? ' · ' + esc(it.host) : '') + '</div>' +
        '<p class="summary">' + esc(it.summary) + '</p>' +
        (tags ? '<div class="tags">' + tags + '</div>' : '') +
        '<div class="meta">' +
          (it.author ? '<span class="who" title="' + esc(it.author) + '">@' + esc(it.author) + '</span>' : '') +
          '<span class="num" title="有多少人来用过（同一人只算一次）">人在用 <b>' + num(it.users) + '</b></span>' +
          '<span class="num" title="被安装的次数（同一人重复安装也计次）">装机 <b>' + num(it.uses) + '</b></span>' +
          '<div class="acts">' +
            '<button class="like' + (it.liked ? ' on' : '') + '" data-like="' + esc(it.id) +
              '" title="点赞"><span class="heart">' + (it.liked ? '♥' : '♡') + '</span>' +
              '<b>' + num(it.likes) + '</b></button>' +
            '<button class="btn sm accent" data-use="' + esc(it.id) + '">' +
              (it.tier >= 1 ? '安装' : '获取') + '</button>' +
          '</div>' +
        '</div>' +
      '</article>';
  }

  function renderList() {
    var box = $('list');
    if (!state.items.length) {
      var cat = state.cats.filter(function (c) { return c.id === state.cat; })[0];
      box.innerHTML = '<div class="empty">' +
        '<h2>' + (state.q ? '没有匹配的技能' : (cat ? cat.name + ' 下面还没有技能'
          : '这一类还没有人发布，你会是第一个')) + '</h2>' +
        '<p>' + (state.q ? '换个词试试，或者直接发布一个。'
          : '你的仓库留在自己手上，这里只登记地址和排行。') + '</p>' +
        '<button class="btn accent" onclick="document.getElementById(\'btnPublish\').click()">发布技能</button>' +
        '</div>';
      return;
    }
    box.innerHTML = state.items.map(card).join('');
  }

  /* ---------------- 翻页 ----------------
     一万五千条摊在一页里，浏览器会先跪。每页 24 条，页码最多摊 7 个，
     中间用「…」跳过 —— 页码铺满一行比翻页本身更难用。 */
  function renderPager() {
    var box = $('pager');
    if (!box) return;
    var pages = Math.max(1, Math.ceil(state.total / state.size));
    if (state.total <= state.size) {
      box.innerHTML = '';
      box.classList.remove('on');
      return;
    }
    box.classList.add('on');

    var cur = state.page;
    var nums = [];
    var add = function (n) { if (nums.indexOf(n) < 0 && n >= 1 && n <= pages) nums.push(n); };
    add(1);
    for (var i = cur - 2; i <= cur + 2; i++) add(i);
    add(pages);
    nums.sort(function (a, b) { return a - b; });

    var html = '<button class="pg" data-page="' + (cur - 1) + '"' +
      (cur <= 1 ? ' disabled' : '') + '>← 上一页</button>';
    var last = 0;
    nums.forEach(function (n) {
      if (last && n - last > 1) html += '<span class="gap">…</span>';
      html += '<button class="pg' + (n === cur ? ' on' : '') + '" data-page="' + n + '">' + n + '</button>';
      last = n;
    });
    html += '<button class="pg" data-page="' + (cur + 1) + '"' +
      (cur >= pages ? ' disabled' : '') + '>下一页 →</button>';
    html += '<span class="pginfo">第 ' + cur + ' / ' + pages + ' 页 · 共 ' +
      num(state.total) + ' 个</span>';
    box.innerHTML = html;
  }

  function goPage(n) {
    var pages = Math.max(1, Math.ceil(state.total / state.size));
    n = Math.min(Math.max(1, n), pages);
    if (n === state.page) return;
    state.page = n;
    load();
    var list = $('list');
    if (list) list.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  // 换筛选条件时回第一页 —— 否则筛完只剩 3 条，却停在第 40 页，看到一片空白。
  function resetPage() { state.page = 1; }

  /* ---------------- 点赞 ---------------- */
  function toggleLike(id, btn) {
    api('/api/skills/pub/' + encodeURIComponent(id) + '/like', { method: 'POST' })
      .then(function (d) {
        btn.classList.toggle('on', !!d.liked);
        btn.querySelector('.heart').textContent = d.liked ? '♥' : '♡';
        btn.querySelector('b').textContent = num(d.likes);
        var it = state.items.filter(function (x) { return x.id === id; })[0];
        if (it) { it.liked = d.liked; it.likes = d.likes; }
      })
      .catch(function (e) { toast(e.message); });
  }

  /* ---------------- 安装面板 ---------------- */
  function openUse(id) {
    var it = state.items.filter(function (x) { return x.id === id; })[0];
    if (!it) return;
    $('useName').textContent = (it.tier >= 1 ? '安装 · ' : '获取 · ') + it.name;
    $('useSub').textContent = it.tier === 1
      ? '精选：仓库逐条看过，可以直接装，也可以自己去看代码。'
      : (it.tier === 2
        ? '收录：来自公开索引，仓库没逐条核验。装之前会让你确认一次。'
        : '这个技能的代码在作者仓库里，我们只把地址交给你。');
    $('useRepo').textContent = it.repo;
    $('useOpen').href = it.repo;
    $('useOfficial').classList.toggle('hidden', it.tier < 1);
    $('useSteps').classList.toggle('hidden', it.tier >= 1);
    $('btnInstallNow').dataset.tier = it.tier || 0;
    $('installOut').textContent = '';
    $('btnInstallNow').dataset.id = it.id;
    $('btnInstallNow').disabled = false;
    $('btnInstallNow').textContent = '一键装进这台智能体';
    $('mUse').classList.add('on');
    // 记一次使用：这是「使用人数」的来源，也是排行里最贵的一票。
    api('/api/skills/pub/' + encodeURIComponent(id) + '/use', { method: 'POST' })
      .then(function (d) {
        it.uses = d.uses; it.users = d.users;
        var b = document.querySelector('[data-use="' + id + '"]');
        if (b) {
          var m = b.closest('.meta');
          var nums = m ? m.querySelectorAll('.num b') : [];
          if (nums[0]) nums[0].textContent = num(d.users);
          if (nums[1]) nums[1].textContent = num(d.uses);
        }
      })
      .catch(function () { /* 统计失败不该挡住安装 */ });
  }

  function installNow() {
    var btn = $('btnInstallNow');
    var id = btn.dataset.id;
    if (!id) return;
    // 收录条目没逐条核验：装进去的说明会进系统提示，等于让别人往你脑子里塞话。
    // 所以多问一句，且后端也要求 ack=1 才放行 —— 前端拦不住的，后端也要拦。
    var ack = 0;
    if (btn.dataset.tier === '2') {
      if (!confirm('这条是「目录收录」的仓库，没有逐条核验过。\n\n' +
                   '装进去的 SKILL.md 会进入系统提示，等于它会教你的智能体怎么做事。\n' +
                   '确认要装吗？（装完可以随时在技能库里停用）')) return;
      ack = 1;
    }
    btn.disabled = true;
    btn.textContent = '安装中…（要读一次仓库，通常几秒）';
    $('installOut').textContent = '';
    api('/api/skills/pub/' + encodeURIComponent(id) + '/install',
        { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ack: ack }) })
      .then(function (d) {
        var names = (d.installed || []).map(function (x) { return x.name; }).join('、');
        var had = (d.existing || []).join('、');
        if (names) {
          $('installOut').innerHTML = '✅ 已装进技能库：<b>' + esc(names) + '</b>。' +
            '回到智能体面板的「技能库」就能看到并启用它。';
          btn.textContent = '已安装';
          toast('装好了：' + names);
        } else if (had) {
          $('installOut').innerHTML = '✅ 这些技能之前就装过了：<b>' + esc(had) + '</b>。' +
            '不用重复装，去「技能库」里启用即可。';
          btn.textContent = '已装过';
        } else {
          $('installOut').textContent = '✅ 装完了，但这个仓库里没有可用的 SKILL.md。';
          btn.textContent = '已安装';
        }
      })
      .catch(function (e) {
        $('installOut').textContent = '❌ ' + e.message;
        btn.disabled = false;
        btn.textContent = '再试一次';
      });
  }

  /* ---------------- 发布 ---------------- */
  function pubErr(msg) {
    var e = $('pubErr');
    if (!msg) { e.classList.remove('on'); e.textContent = ''; return; }
    e.textContent = msg;
    e.classList.add('on');
  }

  function submit() {
    var body = {
      name: $('fName').value.trim(),
      summary: $('fSummary').value.trim(),
      category: $('fCat').value,
      repo: $('fRepo').value.trim(),
      author: $('fAuthor').value.trim(),
      tags: $('fTags').value.trim(),
      license: $('fLicense').value.trim(),
      version: $('fVersion').value.trim(),
      homepage: $('fHome').value.trim(),
      howto: $('fHowto').value.trim()
    };
    // 前端先拦一遍，是为了让错误出现在按钮旁边，而不是弹一个 toast 就没了。
    if (body.name.length < 2) return pubErr('技能名至少 2 个字。');
    if (body.summary.length < 6) return pubErr('简介至少 6 个字，说清它解决什么问题。');
    if (!body.category) return pubErr('请选一个分类 —— 目录按分类组织，不选就等于没人翻得到。');
    if (!/^https:\/\/.+\..+/.test(body.repo)) {
      return pubErr('仓库地址必须是 https:// 开头的完整链接，要具体到某个仓库。');
    }
    pubErr('');
    var btn = $('btnSubmit');
    btn.disabled = true;
    btn.textContent = '提交中…';
    api('/api/skills/pub', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (d) {
      $('mPub').classList.remove('on');
      ['fName', 'fSummary', 'fRepo', 'fAuthor', 'fTags', 'fLicense', 'fVersion', 'fHome', 'fHowto']
        .forEach(function (k) { $(k).value = ''; });
      $('fCat').value = '';
      toast('已上线：' + (d.item && d.item.name || body.name));
      // 提交完直接跳到「社区发布 · 最新」，让他看见自己那条真的在
      state.cat = '';
      state.scope = 'community';
      state.sort = 'new';
      state.page = 1;
      loadCats();
      load();
      loadStats();
    }).catch(function (e) {
      pubErr(e.message);
    }).then(function () {
      btn.disabled = false;
      btn.textContent = '提交并上线';
    });
  }

  /* ---------------- 事件 ---------------- */
  document.addEventListener('click', function (ev) {
    var t = ev.target;

    var pg = t.closest('[data-page]');
    if (pg) {
      goPage(parseInt(pg.getAttribute('data-page'), 10) || 1);
      return;
    }

    var cc = t.closest('[data-cat]');
    if (cc) {
      var id = cc.getAttribute('data-cat');
      state.cat = (state.cat === id) ? '' : id;   // 再点一次＝取消筛选
      resetPage();
      renderCats();
      load();
      var lib = document.querySelector('.bar');
      if (lib && state.cat) {
        lib.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
      return;
    }

    var sc = t.closest('[data-scope]');
    if (sc) {
      state.scope = sc.getAttribute('data-scope');
      resetPage();
      load();
      return;
    }

    var tab = t.closest('[data-sort]');
    if (tab) {
      state.sort = tab.getAttribute('data-sort');
      resetPage();
      load();
      return;
    }

    var like = t.closest('[data-like]');
    if (like) {
      toggleLike(like.getAttribute('data-like'), like);
      return;
    }

    var use = t.closest('[data-use]');
    if (use) {
      openUse(use.getAttribute('data-use'));
      return;
    }

    if (t.closest('[data-close]')) {
      document.getElementById(t.closest('[data-close]').getAttribute('data-close'))
        .classList.remove('on');
      return;
    }

    // 点遮罩关闭
    if (t.classList.contains('modal')) t.classList.remove('on');
  });

  var qTimer;
  $('q').addEventListener('input', function (e) {
    clearTimeout(qTimer);
    var v = e.target.value.trim();
    qTimer = setTimeout(function () { state.q = v; resetPage(); load(); }, 260);
  });

  $('nowClear').addEventListener('click', function () {
    state.cat = '';
    resetPage();
    renderCats();
    load();
  });

  $('btnPublish').addEventListener('click', function () {
    pubErr('');
    if (!state.cats.length) loadCats();
    $('mPub').classList.add('on');
    setTimeout(function () { $('fName').focus(); }, 60);
  });

  $('btnSubmit').addEventListener('click', submit);
  $('btnInstallNow').addEventListener('click', installNow);

  $('btnCopy').addEventListener('click', function () {
    var txt = $('useRepo').textContent;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(function () { toast('地址已复制'); },
                                             function () { toast('复制失败，手动选中吧'); });
    } else {
      var r = document.createRange();
      r.selectNodeContents($('useRepo'));
      var s = window.getSelection();
      s.removeAllRanges(); s.addRange(r);
      toast('已选中，按 Ctrl+C');
    }
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      document.querySelectorAll('.modal.on').forEach(function (m) { m.classList.remove('on'); });
    }
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && $('mPub').classList.contains('on')) {
      submit();
    }
  });

  loadCats();
  load();
  loadStats();
})();
