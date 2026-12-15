// 共享基础设施：DOM/格式工具、来源元数据、主题、图片放大、浮层、实时更新与全局交互分发
(() => {
  'use strict';

  const body = document.body;
  const root = document.documentElement;
  const live = !!body.dataset.state;            // 支持 SSE 实时更新（主会话页 / 列表页 / 统计页）
  const served = live || !!body.dataset.served; // 由本地服务提供（含子代理独立页；导出的离线文件为 false）
  const SVG = 'http://www.w3.org/2000/svg';
  const WEEK = '一二三四五六日';
  const SRC = {
    claude: {
      name: 'Claude', attr: 'c', cls: '', badge: 'cl', who: 'who-claude', idLabel: '记录 ID',
      idHint: '当前记录文件的编号，可以用来恢复会话', verLabel: 'Claude Code 版本', permLabel: '权限模式',
    },
    codex: {
      name: 'Codex', attr: 'x', cls: 'cx', badge: 'cx', who: 'who-codex', idLabel: '线程 ID',
      idHint: 'Codex 用它找到这个会话', verLabel: 'Codex 版本', permLabel: '审批',
    },
    gemini: {
      name: 'Gemini', attr: 'g', cls: 'gm', badge: 'gm', who: 'who-gemini', idLabel: '会话 ID',
      idHint: 'Antigravity 用它标识这个会话', verLabel: 'Antigravity 版本', permLabel: '权限模式',
    },
  };

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  const mainEl = $('main');
  let mainIsScroller = false;
  const refreshScroller = () => { mainIsScroller = !!(mainEl && getComputedStyle(mainEl).overflowY === 'auto'); };
  refreshScroller();
  window.addEventListener('resize', refreshScroller, { passive: true });

  const reduceMQ = window.matchMedia?.('(prefers-reduced-motion: reduce)') ?? null;
  let reducedMotionVal = !!reduceMQ?.matches;
  reduceMQ?.addEventListener?.('change', e => { reducedMotionVal = e.matches; });

  const reducedMotion = () => reducedMotionVal;
  const mainScroller = () => (mainIsScroller ? mainEl : window);
  const scrollYOf = () => (mainIsScroller ? mainEl.scrollTop : window.scrollY);
  const viewHOf = () => (mainIsScroller ? mainEl.clientHeight : window.innerHeight);
  const scrollHOf = () => (mainIsScroller ? mainEl.scrollHeight : root.scrollHeight);
  const scrollToY = y => { if (mainIsScroller) mainEl.scrollTop = y; else window.scrollTo(0, y); };
  const scrollByY = dy => { if (mainIsScroller) mainEl.scrollTop += dy; else window.scrollBy(0, dy); };
  const onMainScroll = fn => {
    window.addEventListener('scroll', fn, { passive: true });
    mainEl?.addEventListener('scroll', fn, { passive: true });
  };

  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const svg = (tag, attrs, text) => {
    const e = document.createElementNS(SVG, tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text != null) e.textContent = text;
    return e;
  };
  const icon = name => {
    const s = svg('svg', { class: 'ic', 'aria-hidden': 'true' });
    s.appendChild(svg('use', { href: '#i-' + name }));
    return s;
  };
  const ibtn = (name, title, cls) => {
    const b = el('button', cls ? 'ib ' + cls : 'ib');
    b.type = 'button';
    b.title = title;
    b.setAttribute('aria-label', title);
    b.appendChild(icon(name));
    return b;
  };
  const debounce = (fn, ms) => {
    let t = 0;
    return () => { clearTimeout(t); t = setTimeout(fn, ms); };
  };
  const store = (k, v) => {                    // 长期记住的选择：主题、视图、来源、实时更新、读到哪了
    try {
      if (v === undefined) return localStorage.getItem(k);
      if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v);
    } catch { return null; }
  };
  const tab = (k, v) => {                      // 只在这个标签页里记住的状态：列表的筛选和搜索词
    try {
      if (v === undefined) return JSON.parse(sessionStorage.getItem(k) || 'null');
      sessionStorage.setItem(k, JSON.stringify(v));
    } catch { return null; }
  };
  const typing = e => {
    const t = e.target;
    return t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable;
  };
  const terms = q => q.toLowerCase().split(/\s+/).filter(Boolean);
  const pad = n => String(n).padStart(2, '0');
  const clock = d => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const stamp = v => {
    if (!v) return '';
    const d = new Date(v);
    if (Number.isNaN(d.getTime())) return '';
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  const compact = (n = 0) => {
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 1 : 2) + 'M';
    if (n >= 1e4) return (n / 1e3).toFixed(n >= 1e5 ? 0 : 1) + 'k';
    return String(n);
  };
  const money = x => {                         // 按 API 价格估算的美元数，和服务端的写法一致
    if (x == null) return '—';
    if (x > 0 && x < 0.01) return '$' + x.toFixed(3);
    return '$' + x.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  };
  const cost = u => (u.cost ? money(u.cost) + (u.unpriced ? '+' : '') : u.unpriced ? '暂缺价格' : money(0));
  const unpricedNote = u => {
    if (!u?.unpriced) return '';
    if (u.unpriced_models?.length) {
      return `${u.unpriced} 次回复暂缺价格（${u.unpriced_models.join('、')}），可在 prices.json 补充`;
    }
    return `${u.unpriced} 次回复未记录模型，未计入`;
  };
  const pct = (x, digits = 1) => (x == null ? '—' : (x * 100).toFixed(digits) + '%');
  const bytes = n => {
    if (n < 1024) return `${n} B`;
    if (n < 1048576) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
    if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`;
    return `${(n / 1073741824).toFixed(1)} GB`;
  };
  const span = (a, b) => {
    const ms = new Date(b) - new Date(a);
    if (!(ms >= 0)) return '';
    const m = Math.floor(ms / 60000), h = Math.floor(m / 60), d = Math.floor(h / 24);
    if (d >= 1) return `${d} 天 ${h % 24} 小时`;
    if (h >= 1) return `${h} 小时 ${m % 60} 分`;
    return `${Math.max(m, 1)} 分钟`;
  };
  const ago = ms => {
    const m = Math.round((Date.now() - ms) / 60000);
    if (m < 1) return '刚刚';
    if (m < 60) return m + ' 分钟前';
    if (m < 1440) return Math.round(m / 60) + ' 小时前';
    return Math.round(m / 1440) + ' 天前';
  };
  const reveal = node => {
    for (let p = node; p; p = p.parentNode) if (p.tagName === 'DETAILS') p.open = true;
  };
  const flash = node => {
    if (!node) return;
    node.classList.remove('flash');
    void node.offsetWidth;
    node.classList.add('flash');
  };
  let bulkRaf1 = 0, bulkRaf2 = 0;
  const bulk = fn => {
    if (bulkRaf1) { cancelAnimationFrame(bulkRaf1); bulkRaf1 = 0; }
    if (bulkRaf2) { cancelAnimationFrame(bulkRaf2); bulkRaf2 = 0; }
    body.classList.add('bulk');
    fn();
    bulkRaf1 = requestAnimationFrame(() => {
      bulkRaf1 = 0;
      bulkRaf2 = requestAnimationFrame(() => {
        bulkRaf2 = 0;
        body.classList.remove('bulk');
      });
    });
  };
  let CRC = null;
  const hue = s => {                           // 和服务端的 zlib.crc32 一致
    if (!CRC) {
      CRC = new Uint32Array(256);
      for (let n = 0; n < 256; n++) {
        let c = n;
        for (let k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
        CRC[n] = c >>> 0;
      }
    }
    let x = 0xFFFFFFFF;
    for (const byte of new TextEncoder().encode(s || '')) x = CRC[(x ^ byte) & 0xFF] ^ (x >>> 8);
    return ((x ^ 0xFFFFFFFF) >>> 0) % 360;
  };
  const acctChip = a => {
    const c = el('span', 'acct');
    c.style.setProperty('--h', hue(a.email || a.key));
    c.title = '账号：' + (a.email || a.name);
    c.append(el('i'), document.createTextNode(a.name));
    return c;
  };
  const effortLabel = effort => {
    if (effort === 'default') {
      const sp = el('span', null, 'default');
      sp.title = '该来源或模型使用默认推理强度，原始记录未细分档位';
      return sp;
    }
    if (!effort) {
      const sp = el('span', null, '（未记录）');
      sp.title = '该来源或版本的记录里未写入推理强度';
      return sp;
    }
    return effort;
  };
  const agentState = state => (state === 'running' ? '运行中' : state === 'waiting' ? '待命' : (state === 'killed' || state === 'finished') ? '已结束' : '');
  const fetchJSON = async (url, opt) => {
    const r = await fetch(url, opt);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  };
  const parse = html => {                      // 服务端渲染好的片段 → 节点（template 里的脚本不会执行）
    const t = document.createElement('template');
    t.innerHTML = html;
    return Array.from(t.content.children);
  };
  const syncAcctSummary = (menu, val, nameEl, dotEl, cntEl) => {
    if (!menu) return;
    let chosen = null;
    for (const x of $$('.tab', menu)) {
      const on = (x.dataset.acct || '') === val;
      x.classList.toggle('on', on);
      if (on) chosen = x;
    }
    if (nameEl) nameEl.textContent = (chosen && $('span', chosen)?.textContent) || '全部账号';
    if (dotEl) {
      const ic = chosen && $('i', chosen);
      if (ic && val) {
        dotEl.style.background = ic.style.background;
        dotEl.hidden = false;
      } else {
        dotEl.hidden = true;
      }
    }
    if (cntEl) cntEl.textContent = (chosen && $('small', chosen)?.textContent) || '';
  };

  /* ================= 提示条 ================= */

  let toasts = null;
  const toast = (text, opt = {}) => {
    if (!toasts) { toasts = el('div', 'toasts'); body.appendChild(toasts); }
    const t = el('div', 'toast');
    t.setAttribute('role', 'status');
    t.appendChild(el('span', null, text));
    const close = () => {
      if (!t.parentNode || t.classList.contains('out')) return;
      t.classList.add('out');
      setTimeout(() => t.remove(), 220);
    };
    if (opt.action) {
      const b = el('button', null, opt.action);
      b.onclick = () => { close(); opt.run(); };
      t.appendChild(b);
    }
    if (opt.sticky) {
      const x = ibtn('x', '关闭', 'sm');
      x.onclick = close;
      t.appendChild(x);
    } else {
      setTimeout(close, opt.ms || (opt.action ? 7000 : 2400));
    }
    toasts.appendChild(t);
    t.close = close;
    return t;
  };

  /* ================= 复制 ================= */

  const copyText = text => {
    const legacy = () => new Promise((ok, fail) => {
      const ta = el('textarea'), had = document.activeElement;
      ta.value = text;
      ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
      body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy') ? ok() : fail(); } catch (e) { fail(e); }
      ta.remove();
      had?.focus?.({ preventScroll: true });
    });
    return navigator.clipboard?.writeText ? navigator.clipboard.writeText(text).catch(legacy) : legacy();
  };
  const copied = (btn, label) => {
    const use = $('use', btn);
    if (use) {
      use.setAttribute('href', '#i-check');
      btn.classList.add('ok');
      setTimeout(() => { use.setAttribute('href', '#i-copy'); btn.classList.remove('ok'); }, 1400);
    } else {
      const old = btn.textContent;
      btn.textContent = '已复制';
      setTimeout(() => { btn.textContent = old; }, 1400);
    }
    if (label) toast('已复制' + label);
  };
  const copyFrom = (btn, text, label) => {
    copyText(text).then(() => copied(btn, label), () => toast('复制失败：浏览器没有给剪贴板权限'));
  };

  /* ================= 主题 ================= */

  const themeBtn = $('#theme');
  const THEMES = [[null, 'auto', '跟随系统'], ['light', 'sun', '浅色'], ['dark', 'moon', '深色']];
  const themeIndex = () => {
    const cur = root.dataset.theme || null;
    const idx = THEMES.findIndex(t => t[0] === cur);
    return idx < 0 ? 0 : idx;
  };
  const paintTheme = () => {
    const t = THEMES[themeIndex()];
    themeBtn.textContent = '';
    themeBtn.appendChild(icon(t[1]));
    themeBtn.title = `主题：${t[2]}（点击切换）`;
  };
  const nextTheme = () => {
    const next = THEMES[(themeIndex() + 1) % THEMES.length];
    root.classList.add('theming');
    if (next[0]) root.dataset.theme = next[0]; else delete root.dataset.theme;
    store('theme', next[0]);
    paintTheme();
    setTimeout(() => root.classList.remove('theming'), 340);
  };
  if (themeBtn) { paintTheme(); themeBtn.onclick = nextTheme; }

  /* ================= 图片：淡入、放大浏览 ================= */

  const awaitImages = scope => {
    for (const i of $$('img.pic', scope)) if (!(i.complete && i.naturalWidth)) i.classList.add('wait');
  };
  document.addEventListener('load', e => {
    const t = e.target;
    if (t.tagName === 'IMG' && t.classList.contains('pic')) t.classList.remove('wait');
  }, true);
  document.addEventListener('error', e => {
    const t = e.target;
    if (t.tagName === 'IMG' && t.classList.contains('pic')) t.remove();
  }, true);
  awaitImages(document);

  let box = null, boxList = [], boxAt = 0, boxFocus = null;
  const showBox = i => {
    boxAt = (i + boxList.length) % boxList.length;
    const im = $('img', box);
    im.classList.remove('in');
    im.onload = () => im.classList.add('in');
    im.src = boxList[boxAt].currentSrc || boxList[boxAt].src;
    if (im.complete) im.classList.add('in');
    $('.box-n', box).textContent = `${boxAt + 1} / ${boxList.length}`;
  };
  const openBox = img => {
    boxList = $$('main img.pic, .drawer img.pic').filter(i => i.isConnected);
    if (!boxList.includes(img)) boxList = [img];
    box = el('div', 'box');
    box.setAttribute('role', 'dialog');
    box.appendChild(el('img'));
    const bar = el('div', 'box-bar');
    const prev = ibtn('left', '上一张（←）'), next = ibtn('right', '下一张（→）'), x = ibtn('x', '关闭（Esc）');
    prev.onclick = () => showBox(boxAt - 1);
    next.onclick = () => showBox(boxAt + 1);
    x.onclick = closeBox;
    if (boxList.length > 1) bar.appendChild(prev);
    bar.appendChild(el('span', 'box-n'));
    if (boxList.length > 1) bar.appendChild(next);
    bar.appendChild(x);
    box.appendChild(bar);
    box.onclick = e => { if (e.target === box || e.target.tagName === 'IMG') closeBox(); };
    boxFocus = document.activeElement;
    body.appendChild(box);
    showBox(boxList.indexOf(img));
    x.focus({ preventScroll: true });
  };
  const closeBox = () => {
    if (!box) return;
    const b = box, prev = boxFocus;
    box = null;
    boxFocus = null;
    b.classList.add('out');
    setTimeout(() => b.remove(), 180);
    if (prev?.focus && prev.isConnected) prev.focus({ preventScroll: true });
  };

  /* ================= 浮层（Drawer + Modal 双层并存栈）与通用数据展示块 ================= */

  let drawerLayer = null, modalLayer = null;
  const dismissLayer = l => {
    if (!l) return;
    l.nodes.forEach(n => n.classList.remove('in'));
    setTimeout(() => l.nodes.forEach(n => n.remove()), 260);
    if (l.focus?.focus && l.focus.isConnected) l.focus.focus();
  };
  const closeLayer = kind => {
    if (kind === 'modal' || (!kind && modalLayer)) {
      const l = modalLayer;
      modalLayer = null;
      dismissLayer(l);
      ST.onLayerClosed?.('modal');
      return;
    }
    if (drawerLayer) {
      const l = drawerLayer;
      drawerLayer = null;
      dismissLayer(l);
      ST.onLayerClosed?.('drawer');
    }
  };
  const openLayer = (cls, title) => {
    ST.onBeforeLayer?.();
    const isModal = cls.split(/\s+/).includes('modal');
    if (isModal) closeLayer('modal');
    else closeLayer('drawer');
    const scrim = el('div', isModal ? 'scrim modal-scrim' : 'scrim'), panel = el('div', cls);
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', title);
    const h = el('header'), x = ibtn('x', '关闭（Esc）');
    const closeThis = () => closeLayer(isModal ? 'modal' : 'drawer');
    x.onclick = closeThis;
    h.append(el('h2', null, title), x);
    const content = el('div', 'dbody');
    panel.append(h, content);
    scrim.onclick = closeThis;
    body.append(scrim, panel);
    const rec = { nodes: [scrim, panel], focus: document.activeElement };
    if (isModal) modalLayer = rec; else drawerLayer = rec;
    requestAnimationFrame(() => { scrim.classList.add('in'); panel.classList.add('in'); });
    x.focus({ preventScroll: true });
    return content;
  };

  const field = (label, value, opt = {}) => {
    const f = el('div', 'field'), v = el('div', 'val');
    f.appendChild(el('label', null, label));
    v.appendChild(el(opt.plain ? 'span' : 'code', null, value));
    if (opt.note) v.appendChild(el('small', null, opt.note));
    if (opt.copy !== false) {
      const b = ibtn('copy', '复制', 'sm');
      b.dataset.copy = value;
      v.appendChild(b);
    }
    f.appendChild(v);
    if (opt.hint) f.appendChild(el('small', 'hint', opt.hint));
    return f;
  };
  const section = (parent, title) => {
    const s = el('section');
    s.appendChild(el('h3', null, title));
    parent.appendChild(s);
    return s;
  };
  const pairs = (parent, list) => {
    const boxEl = el('div', 'rows');
    for (const [k, v] of list) {
      if (!v) continue;
      const r = el('div');
      r.append(el('span', null, k), el('span', null, v));
      boxEl.appendChild(r);
    }
    parent.appendChild(boxEl);
  };
  const tiles = (parent, list) => {
    const boxEl = el('div', 'tiles');
    for (const [label, val, hideZero] of list) {
      if (hideZero && !val) continue;
      const t = el('div', 'tile');
      t.append(el('b', null, typeof val === 'number' ? compact(val) : val), el('span', null, label));
      if (typeof val === 'number' && val >= 1e4) t.title = val.toLocaleString();
      boxEl.appendChild(t);
    }
    parent.appendChild(boxEl);
  };
  const grid = (heads, rows, opt = {}) => {
    const t = el('table', 'grid'), tr = el('tr');
    heads.forEach((h, i) => tr.appendChild(el('th', i ? 'n' : null, h)));
    if (opt.share) tr.appendChild(el('th', 'share', '占比'));
    const thead = el('thead'), tb = el('tbody');
    thead.appendChild(tr);
    rows.forEach((r, k) => {
      const row = el('tr');
      r.forEach((v, i) => {
        const td = el('td', i ? 'n' : null);
        if (v?.nodeType) td.appendChild(v); else td.textContent = v;
        row.appendChild(td);
      });
      if (opt.share) {
        const td = el('td', 'share'), track = el('span', 'track'), fill = el('i');
        const x = opt.share[k];
        fill.style.width = Math.max(x > 0 ? 1.5 : 0, Math.round(x * 1000) / 10) + '%';
        if (opt.colors) fill.style.background = opt.colors[k];
        track.appendChild(fill);
        td.appendChild(track);
        td.title = pct(x);
        row.appendChild(td);
      }
      tb.appendChild(row);
    });
    t.append(thead, tb);
    const w = el('div', 'tw');
    w.appendChild(t);
    return w;
  };
  const swatch = (cls, text) => {
    const s = el('span', 'sw');
    s.append(el('i', cls), document.createTextNode(text));
    return s;
  };
  const PARTS = ['输入', '输出', '读缓存', '写缓存', '网页搜索'];
  const costBar = (parent, parts) => {
    const total = parts.reduce((a, b) => a + b, 0);
    if (!total) return;
    const bar = el('div', 'stack'), legend = el('div', 'legend');
    parts.forEach((x, i) => {
      if (!x) return;
      const seg = el('i', 'c' + (i + 1));
      seg.style.flexGrow = x / total;
      seg.title = `${PARTS[i]}：${money(x)}（${pct(x / total)}）`;
      bar.appendChild(seg);
      const item = swatch('c' + (i + 1), PARTS[i] + ' ');
      item.appendChild(el('b', null, money(x)));
      legend.appendChild(item);
    });
    parent.append(bar, legend);
  };

  /* ================= 实时更新（SSE） ================= */

  let pull = null, pulling = false, again = false, lastPull = 0, hint = null;
  let liveOn = store('live') !== '0', es = null, failures = 0, timer = 0;
  const GAP = body.classList.contains('stats') ? 4000 : body.classList.contains('index') ? 1500 : 800;

  const refresh = manual => {
    if (!live || !pull) return;
    if (pulling) { again = again || !manual; return; }
    pulling = true;
    lastPull = Date.now();
    const btn = manual && $('[data-act="refresh"]'), t0 = Date.now();
    btn?.classList.add('spin');
    if (hint) { hint.close(); hint = null; }
    pull(manual).then(res => {
      if (manual) toast(res?.changed ? res.text : '已是最新 · ' + clock(new Date()), res?.changed && res.action ? res.action : undefined);
    }).catch(() => {
      if (manual) toast('刷新失败：本地服务没有响应，请确认 Sessiontool 的窗口还开着。', { ms: 5000 });
    }).finally(() => {
      setTimeout(() => {
        pulling = false;
        btn?.classList.remove('spin');
        if (again) { again = false; later(); }
      }, btn ? Math.max(0, 500 - (Date.now() - t0)) : 0);
    });
  };
  const later = () => {
    if (timer) return;
    timer = setTimeout(() => { timer = 0; refresh(false); }, Math.max(0, GAP - (Date.now() - lastPull)));
  };
  const paintLive = state => {
    for (const b of $$('[data-act="live"]')) {
      b.classList.toggle('on', state === 'on');
      b.classList.toggle('off', state === 'off');
      b.classList.toggle('err', state === 'err');
      b.setAttribute('aria-pressed', state !== 'off');
      $('span', b).textContent = state === 'off' ? '已暂停' : state === 'err' ? '未连接' : '实时';
    }
  };
  const changed = e => {
    const j = JSON.parse(e.data);
    failures = 0;
    paintLive(liveOn ? 'on' : 'off');
    if (j.sig === body.dataset.sig) return;
    if (body.classList.contains('stats')) body.dataset.sig = j.sig;
    if (liveOn) { ST.onLiveChange?.(j); later(); return; }
    if (!hint) hint = toast('有新的记录', { action: '更新', run: () => { hint = null; refresh(true); }, sticky: true });
  };
  const disconnect = () => { if (es) { es.close(); es = null; } };
  const connect = () => {
    if (!live || es || document.hidden || !window.EventSource) return;
    const pg = body.classList.contains('session') ? '?page=' + encodeURIComponent(body.dataset.page) : '';
    es = new EventSource('/api/live' + pg);
    es.addEventListener('hello', changed);
    es.addEventListener('change', changed);
    es.onerror = () => {
      paintLive('err');
      if (++failures > 20) disconnect();
    };
  };
  const setLive = on => {
    liveOn = on;
    store('live', on ? '1' : '0');
    paintLive(on ? 'on' : 'off');
    if (on && es && hint) refresh(false);
  };
  if (live) {
    paintLive(liveOn ? 'on' : 'off');
    document.addEventListener('visibilitychange', () => (document.hidden ? disconnect() : connect()));
    window.addEventListener('pagehide', disconnect);
    setTimeout(connect, 300);
  }

  /* ================= 来源切换（Claude / Codex / Gemini / 全部） ================= */

  let srcSeg = $('#src'), curSource = 'all';
  const srcOrder = () => (srcSeg ? $$('button', srcSeg).map(b => b.dataset.s) : ['all']);
  const pickSource = (v, user) => {
    if (!srcSeg) return;
    const order = srcOrder();
    if (!order.includes(v)) v = order[0] || 'all';
    curSource = v;
    body.dataset.src = v;
    for (const b of $$('button', srcSeg)) b.classList.toggle('on', b.dataset.s === v);
    if (user) {
      store('src', v);
      ST.onSource?.(v);
    }
  };
  const bindSrcSeg = elSeg => {
    srcSeg = elSeg;
    if (!elSeg || elSeg.dataset.bound) return;
    elSeg.dataset.bound = '1';
    elSeg.addEventListener('click', e => {
      const b = e.target.closest('button');
      if (b) pickSource(b.dataset.s, true);
    });
  };
  bindSrcSeg(srcSeg);
  const srcParam = () => (curSource === 'all' ? '' : curSource);
  const srcHint = () => (srcSeg
    ? '切换 ' + srcOrder().map(k => (k === 'all' ? '全部' : (SRC[k]?.name || k))).join(' / ')
    : '切换 Claude / Codex / Gemini / 全部');

  /* ================= 快捷键说明与统一点击/按键入口 ================= */

  const openKeys = () => {
    const extra = typeof ST.keys === 'function' ? ST.keys() : (ST.keys || []);
    const rows = [
      ['/', '聚焦搜索框'], ['R', '立刻重读磁盘'], ['L', '暂停或继续实时更新'],
      ['?', '打开这张快捷键表'], ['Esc', '关闭浮层、清空搜索'], ...extra,
    ];
    const b = openLayer('modal', '键盘快捷键'), list = el('div', 'keys');
    for (const [keys, desc] of rows) {
      const d = el('div'), k = el('span');
      for (const key of keys.split('  ')) k.appendChild(el('kbd', null, key));
      d.append(el('span', null, desc), k);
      list.appendChild(d);
    }
    b.appendChild(list);
  };

  const actions = {
    refresh: () => refresh(true),
    keys: openKeys,
    live: () => { setLive(!liveOn); toast(liveOn ? '已开启实时更新：有新记录时自动显示' : '已暂停实时更新'); },
  };

  document.addEventListener('click', e => {
    const t = e.target;
    for (const m of $$('details.menu[open]')) if (!m.contains(t)) m.open = false;
    const c = t.closest('[data-copy]');
    if (c) { e.preventDefault(); copyFrom(c, c.dataset.copy, c.dataset.copied); return; }
    const a = t.closest('[data-act]');
    if (a && actions[a.dataset.act]) { e.preventDefault(); actions[a.dataset.act](a, e); return; }
    if (t.classList.contains('pic')) { openBox(t); return; }
    if (t.classList.contains('copy')) {
      const src = $('.body', t.closest('.msg'));
      copyFrom(t, src ? src.innerText : '');
      return;
    }
    const cc = t.closest('.cc');
    if (cc) copyFrom(cc, $('pre', cc.parentNode).textContent);
  });

  document.addEventListener('keydown', e => {
    if (box) {
      if (e.key === 'Escape') closeBox();
      else if (e.key === 'ArrowLeft') showBox(boxAt - 1);
      else if (e.key === 'ArrowRight') showBox(boxAt + 1);
      else return;
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    if (e.key === 'Escape') {
      if (modalLayer || drawerLayer) { closeLayer(); e.stopImmediatePropagation(); return; }
      for (const m of $$('details.menu[open]')) m.open = false;
      return;
    }
    if (typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === '?') { e.preventDefault(); openKeys(); }
    else if (modalLayer || drawerLayer) return;
    else if (e.key === 'r' && live) { e.preventDefault(); refresh(true); }
    else if (e.key === 'l' && live) { e.preventDefault(); actions.live(); }
    else if (e.key === 's' && srcSeg) {
      e.preventDefault();
      const order = srcOrder();
      pickSource(order[(order.indexOf(curSource) + 1) % order.length], true);
    }
  }, true);

  const ST = window.ST = {
    body, root, mainEl, live, served, SVG, WEEK, SRC,
    $, $$, mainScroller, scrollYOf, viewHOf, scrollHOf,
    scrollToY, scrollByY, onMainScroll, reducedMotion,
    el, svg, icon, ibtn, debounce, store, tab, typing, terms,
    pad, clock, stamp, compact, money, cost, unpricedNote,
    pct, bytes, span, ago, reveal, bulk, flash, hue, acctChip, effortLabel, agentState, fetchJSON, parse,
    syncAcctSummary, toast, copyFrom, awaitImages,
    openLayer, closeLayer, onBeforeLayer: null, onLayerClosed: null, hasModal: () => !!(box || modalLayer || drawerLayer),
    field, section, pairs, tiles, grid, swatch, costBar,
    refresh, setPull: fn => { pull = fn; }, onLiveChange: null,
    srcSeg: () => srcSeg, bindSrcSeg, source: () => curSource,
    srcOrder, pickSource, srcParam, srcHint, onSource: null,
    actions, keys: null, onToolLoaded: null,
  };
})();
