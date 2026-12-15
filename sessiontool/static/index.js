// 索引页交互：项目/账号/来源筛选、全文搜索、键盘导航、视图过渡与实时热替换
(() => {
  'use strict';
  const ST = window.ST;
  const { body, $, $$, el } = ST;
  const q = $('#q'), ar = $('#ar'), tl = $('#tl'), hits = $('#hits'), cnt = $('#cnt'), list = $('#list');
  const SRC_ATTRS = Object.values(ST.SRC).map(s => s.attr);
  const WHO = { user: ['你', 'who-you'], asst: ['Claude', 'who-claude'], tool: ['工具', ''] };

  let project = '', account = '', seq = 0, searchCtrl = null;
  let rowList = [], rowByPage = Object.create(null), bucketList = [];

  const indexRows = () => {
    rowList = [];
    rowByPage = Object.create(null);
    bucketList = $$('#list .bucket');
    bucketList.forEach((bEl, bi) => {
      for (const r of $$('.row', bEl)) {
        const d = r.dataset;
        const rec = { el: r, page: d.page || '', src: d.src || '', p: d.p || '', acct: d.acct || '', a: !!d.a, t: d.t || '', bi };
        rowList.push(rec);
        rowByPage[rec.page] = rec;
      }
    });
  };
  const remember = () => ST.tab('idx', { p: project, a: account, ar: ar.checked, tl: tl.checked, q: q.value });

  // 项目、账号两组标签各自计数：只数当前来源的会话，没有的就不显示
  const count = t => {
    const src = ST.source();
    if (src !== 'all') return ST.SRC[src] ? (+t.dataset[ST.SRC[src].attr] || 0) : 0;
    let sum = 0;
    for (const attr of SRC_ATTRS) sum += +t.dataset[attr] || 0;
    return sum;
  };
  const paintTabs = () => {
    for (const t of $$('#pj .tab, #ac .tab')) {
      const n = count(t), small = $('small', t), all = t.dataset.p === '' || t.dataset.acct === '';
      if (small) small.textContent = n;
      t.hidden = !all && !n;
    }
    const acctWrap = $('.side-acct');
    if (acctWrap) acctWrap.hidden = !$$('#ac .tab').some(t => t.dataset.acct !== '' && !t.hidden);
    pick(project);
    pickAcct(account);
  };
  const pick = p => {
    const tabs = $$('#pj .tab');
    if (!tabs.some(x => x.dataset.p === p && !x.hidden)) p = '';
    project = p;
    for (const x of tabs) x.classList.toggle('on', x.dataset.p === p);
  };
  const pickAcct = a => {
    const tabs = $$('#ac .tab');
    if (!tabs.some(x => x.dataset.acct === a && !x.hidden)) a = '';
    account = a;
    ST.syncAcctSummary($('#ac'), account, $('#ac-name'), $('#ac-dot'), $('#ac-cnt'));
  };

  const shownRec = rec => {
    const src = ST.source();
    return (src === 'all' || rec.src === src) && (!project || rec.p === project)
      && (!account || rec.acct === account) && (ar.checked || !rec.a);
  };
  // 有搜索词时列表只留标题命中的会话：内容命中的已经在上面的结果里
  const filter = () => {
    const words = ST.terms(q.value), bCnt = new Int32Array(bucketList.length);
    let n = 0;
    for (const rec of rowList) {
      const ok = shownRec(rec) && (!words.length || words.every(w => rec.t.includes(w)));
      if (rec.el.hidden !== !ok) rec.el.hidden = !ok;
      if (ok) { n++; bCnt[rec.bi]++; }
    }
    bucketList.forEach((bEl, k) => {
      const hide = !bCnt[k];
      if (bEl.hidden !== hide) bEl.hidden = hide;
    });
    cnt.textContent = n;
    return n;
  };
  const allowed = pg => { const rec = rowByPage[pg]; return !rec || shownRec(rec); };

  const show = j => {
    const frag = document.createDocumentFragment();
    const found = j.sessions.filter(s => allowed(s.page));
    const total = found.reduce((n, s) => n + s.n, 0);
    frag.appendChild(el('div', 'meta', found.length
      ? `对话内容：${total} 处，分布在 ${found.length} 个会话`
      : `对话内容里没有找到“${j.q}”。`));
    for (const s of found) {
      const box = el('div', 'hs'), base = `/s/${s.page}?q=${encodeURIComponent(j.q)}`;
      const a = el('a', null, s.title);
      a.href = base;
      const ul = el('ul'), p = ST.SRC[s.src];
      for (const h of s.hits) {
        const li = el('li'), link = el('a'), who = WHO[h.who];
        const wname = h.who === 'asst' && p ? p.name : who[0];
        const wcls = h.who === 'asst' && p ? p.who : who[1];
        link.href = `${base}#${h.anchor}`;
        link.append(
          el('small', null, h.time + '　'), el('small', wcls, wname + '　'),
          document.createTextNode('…' + h.pre), el('mark', null, h.hit), document.createTextNode(h.post + '…'),
        );
        li.appendChild(link);
        ul.appendChild(li);
      }
      if (s.n > s.hits.length) {
        const more = el('li'), ml = el('a', null, `还有 ${s.n - s.hits.length} 处，进入会话查看 →`);
        ml.href = base;
        more.appendChild(ml);
        ul.appendChild(more);
      }
      box.append(a, el('small', null, `　${s.n} 处`), ul);
      frag.appendChild(box);
    }
    if (filter() > 0) frag.appendChild(el('div', 'meta', '标题匹配的会话：'));
    hits.textContent = '';
    hits.appendChild(frag);
  };

  const run = async () => {
    const v = q.value.trim(), mine = ++seq;
    remember();
    searchCtrl?.abort();
    searchCtrl = null;
    if (!v) { hits.textContent = ''; filter(); return; }
    searchCtrl = new AbortController();
    try {
      const j = await ST.fetchJSON(`/api/search?q=${encodeURIComponent(v)}&tools=${tl.checked ? 1 : 0}&src=${ST.srcParam()}`, { signal: searchCtrl.signal });
      if (mine === seq) show(j);
    } catch (err) {
      if (err?.name === 'AbortError') return;
      if (mine === seq) hits.textContent = '搜索失败：本地服务没有响应，请确认 Sessiontool 的窗口还开着。';
    }
  };

  // 键盘在搜索结果和会话之间移动：用真正的焦点，Enter 就是浏览器自己的“打开链接”
  const stops = () => $$('#hits .hs a, #list .row .cover').filter(a => a.offsetParent !== null);
  const move = dir => {
    const items = stops(), i = items.indexOf(document.activeElement);
    const next = i < 0 ? items[dir > 0 ? 0 : items.length - 1] : items[Math.max(0, Math.min(items.length - 1, i + dir))];
    if (next) { next.focus(); next.scrollIntoView({ block: 'nearest' }); }
  };
  const focusedRow = () => document.activeElement?.closest?.('.row') || null;

  ST.actions.info = b => ST.openInfo(b.closest('.row').dataset.page);

  const patchList = nlist => {
    const oldBuckets = $$('#list > .bucket'), newBuckets = $$('.bucket', nlist);
    if (!oldBuckets.length || !newBuckets.length || oldBuckets.length !== newBuckets.length) {
      list.innerHTML = nlist.innerHTML;
      return;
    }
    newBuckets.forEach((nb, i) => {
      if (oldBuckets[i].innerHTML !== nb.innerHTML) oldBuckets[i].innerHTML = nb.innerHTML;
    });
  };
  const swap = doc => {
    const nb = doc.body;
    $('#synced').textContent = $('#synced', doc).textContent;
    if (nb.dataset.sig === body.dataset.sig) return { changed: false };
    const fp = focusedRow()?.dataset.page;
    const sideScroll = $('#side-scroll'), sst = sideScroll ? sideScroll.scrollTop : 0, mst = ST.scrollYOf();
    list.classList.add('still');            // 换进来的行不再播放入场动画
    patchList($('#list', doc));
    indexRows();
    const npj = $('#pj', doc);
    if (npj && $('#pj').innerHTML !== npj.innerHTML) $('#pj').innerHTML = npj.innerHTML;
    const ac = $('#ac'), nac = $('#ac', doc);
    if (ac && nac) {
      const odiv = $('div', ac), ndiv = $('div', nac);
      if (odiv && ndiv && odiv.innerHTML !== ndiv.innerHTML) odiv.innerHTML = ndiv.innerHTML;
    } else if (!ac && $('.side-acct', doc) && $('.side-head')) {
      $('.side-head').appendChild($('.side-acct', doc));
    }
    const curSeg = ST.srcSeg(), nsrc = $('#src', doc);
    if (curSeg && nsrc) {
      if (curSeg.innerHTML !== nsrc.innerHTML) {
        curSeg.innerHTML = nsrc.innerHTML;
        ST.pickSource(ST.source());
      }
    } else if (!curSeg && nsrc && $('.side-top')) {
      $('.side-top').insertAdjacentElement('afterend', nsrc);
      ST.bindSrcSeg($('#src'));
      ST.pickSource(ST.store('src') || 'all');
    }
    $('#totals').textContent = $('#totals', doc).textContent;
    body.dataset.sig = nb.dataset.sig;
    paintTabs();
    run();
    if (sideScroll) sideScroll.scrollTop = sst;
    ST.scrollToY(mst);
    const back = fp && rowByPage[fp] && $('.cover', rowByPage[fp].el);
    back?.focus({ preventScroll: true });
    return { changed: true, text: '会话列表已更新' };
  };
  let deferredPull = false;
  q.addEventListener('blur', () => {
    if (deferredPull) { deferredPull = false; ST.refresh(false); }
  });
  ST.setPull(async fresh => {
    if (!fresh && document.activeElement === q && q.value.trim()) {
      deferredPull = true;
      return { changed: false };
    }
    const r = await fetch(fresh ? '/?fresh=1' : '/');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return swap(new DOMParser().parseFromString(await r.text(), 'text/html'));
  });

  document.addEventListener('click', e => {
    let t = e.target.closest('#pj .tab');
    if (t) { pick(t.dataset.p); ST.scrollToY(0); run(); return; }
    t = e.target.closest('#ac .tab');
    if (t) {
      pickAcct(t.dataset.acct);
      const ac = $('#ac');
      if (ac) ac.open = false;
      ST.scrollToY(0);
      run();
      return;
    }
    // 点进会话时给标题起个过渡名字，新页面的大标题会从这里“长”出来
    const cover = e.target.closest('.cover');
    if (cover) {
      for (const x of $$('#list .title')) x.style.viewTransitionName = '';
      $('.title', cover.parentNode).style.viewTransitionName = 'title';
    }
  });
  q.oninput = ST.debounce(run, 200);
  ar.onchange = tl.onchange = run;
  ST.onSource = () => { paintTabs(); run(); };
  ST.keys = () => [
    ['J  K  ↓  ↑', '在会话和搜索结果之间移动'], ['Enter', '打开选中的会话'],
    ['I', '选中会话的详情'], ['C', '复制选中会话的 ID'], ['S', ST.srcHint()],
  ];

  document.addEventListener('keydown', e => {
    if (ST.hasModal() || e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key;
    if (e.target === q) {
      if (k === 'Escape') { q.value = ''; run(); }
      else if (k === 'ArrowDown') { e.preventDefault(); move(1); }
      return;
    }
    if (ST.typing(e)) return;
    const row = focusedRow();
    if (k === '/') { e.preventDefault(); q.focus(); q.select(); }
    else if (k === 'j' || k === 'ArrowDown') { e.preventDefault(); move(1); }
    else if (k === 'k' || k === 'ArrowUp') { e.preventDefault(); move(-1); }
    else if (k === 'i' && row) ST.openInfo(row.dataset.page);
    else if (k === 'c' && row) {
      const b = $('[data-copy]', row);
      ST.copyFrom(b, b.dataset.copy, b.dataset.copied);
    }
  });

  // 回到列表时恢复刚才的筛选和搜索；从会话页回来的，连滚动位置和来处的标题一起恢复
  indexRows();
  const saved = ST.tab('idx') || {};
  if (saved.ar === false) ar.checked = false;
  if (saved.tl) tl.checked = true;
  if (saved.q && !q.value) q.value = saved.q;
  project = saved.p || '';
  account = saved.a || '';
  ST.pickSource(ST.store('src') || 'all');
  paintTabs();
  const from = /\/s\/([0-9a-f]+)/.exec(document.referrer || '');
  if (from) {
    const backRec = rowByPage[from[1]];
    const back = backRec && $('.title', backRec.el);
    if (back) back.style.viewTransitionName = 'title';
    list.classList.add('still');
  }
  if (q.value) run(); else filter();
  if (from) ST.scrollToY(ST.tab('idx-y') || 0);
  else q.focus({ preventScroll: true });    // 新打开时光标直接在搜索框里，可以马上输入
  window.addEventListener('pagehide', () => ST.tab('idx-y', ST.scrollYOf()));
})();
