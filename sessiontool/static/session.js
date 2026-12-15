// 会话页交互：视图切换、会话内搜索、窗口化分块加载、目录正倒序与精准跟随、阅读位置记忆、增量块更新
(() => {
  'use strict';
  const ST = window.ST;
  const { body, $, $$, el, ibtn } = ST;
  const flow = $('#flow'), page = body.dataset.page || '', isChunked = body.dataset.chunked === '1';
  const posKey = 'pos:' + (page || location.pathname);

  const scrollerTop = () => {
    const s = ST.mainScroller();
    return s === window ? 0 : s.getBoundingClientRect().top;
  };
  const isSlot = n => !!n?.classList?.contains('slot');
  const blockIndexOf = n => {
    const blk = n?.closest('#flow > *');
    return blk ? Array.prototype.indexOf.call(flow.children, blk) : -1;
  };
  const findSlotByAnchor = id => $(`#flow > .slot[data-a="${id.replace(/["\\]/g, '')}"]`);

  /* ================= 窗口化分块挂载（超长会话专用） ================= */

  const blockCache = new Map();     // bi -> { html, bytes, k, a, h }
  const inflight = new Map();       // bi -> Promise
  const MAX_CACHE = 80, MAX_MOUNTED = 20, MAX_MOUNTED_BYTES = 1500000;
  let toolsExpanded = false, thinkFolded = ST.store('think-fold') === '1', jumping = false, jumpSeq = 0;

  const cachePut = (bi, rec) => {
    if (blockCache.has(bi)) blockCache.delete(bi);
    blockCache.set(bi, rec);
    while (blockCache.size > MAX_CACHE) blockCache.delete(blockCache.keys().next().value);
  };
  const defaultSlotHeight = (slot, v) => {
    if (slot.dataset.mv === v && slot.dataset.mh) return +slot.dataset.mh;
    if (v === 'result') return 160;
    if (v === 'chat') return 300;
    return +(slot.dataset.h || 320);
  };
  const makeSlot = (bi, k, a, estH, measuredH) => {
    const d = el('div', 'slot');
    d.dataset.k = k || '';
    d.dataset.bi = String(bi);
    if (a) d.dataset.a = a;
    d.dataset.h = String(estH || 320);
    if (measuredH > 0) {
      d.dataset.mh = String(measuredH);
      d.dataset.mv = view;
      d.style.minHeight = measuredH + 'px';
    } else {
      d.style.minHeight = defaultSlotHeight(d, view) + 'px';
    }
    return d;
  };
  const findAnchorBlockForComp = excludeSet => {
    const clear = scrollerTop() + barClearance(), ch = flow.children, at = firstBlockAt(clear);
    if (at < 0) return null;
    for (let i = at; i < ch.length; i++) {
      if (!excludeSet.has(i)) return { node: ch[i], top: ch[i].getBoundingClientRect().top };
    }
    return null;
  };
  const finishLayoutMutation = comp => {
    if (comp?.node.isConnected) {
      const delta = comp.node.getBoundingClientRect().top - comp.top;
      if (Math.abs(delta) >= 1) ST.scrollByY(delta);
    }
    collectBlocks();
    syncProgress();
  };
  const applyMountedBatch = (entries, preserveAnchor) => {
    if (!entries.length) return false;
    const ch = flow.children, valid = [], idxSet = new Set();
    for (const e of entries) {
      const curEl = ch[e.bi];
      if (!curEl || !isSlot(curEl)) continue;
      valid.push(e);
      idxSet.add(e.bi);
    }
    if (!valid.length) return false;
    const comp = preserveAnchor ? findAnchorBlockForComp(idxSet) : null;
    ST.bulk(() => {
      for (const item of valid) {
        const old = flow.children[item.bi];
        if (!old || !isSlot(old)) continue;
        const parsed = ST.parse(item.html)[0];
        if (!parsed) continue;
        parsed.dataset.bi = String(item.bi);
        parsed.dataset.h = old.dataset.h || String(item.h || 320);
        parsed.dataset.bytes = String(item.html.length);
        if (toolsExpanded) {
          for (const x of $$('details.tools', parsed)) {
            ST.hydrate?.(x);
            x.open = true;
          }
        }
        if (thinkFolded) {
          for (const x of $$('details.think', parsed)) x.open = false;
        }
        ST.awaitImages(parsed);
        flow.replaceChild(parsed, old);
      }
    });
    finishLayoutMutation(comp);
    return true;
  };
  const ingestChunk = (j, preserveAnchor) => {
    const blocks = j.blocks || [], keys = j.keys || [], entries = [];
    blocks.forEach((html, k) => {
      const bi = j.start + k, curEl = flow.children[bi];
      const rec = { html, bytes: html.length, k: keys[k] || '', a: curEl?.dataset.a || '', h: +(curEl?.dataset.h || 320) };
      cachePut(bi, rec);
      entries.push({ bi, html, h: rec.h });
    });
    applyMountedBatch(entries, preserveAnchor);
  };
  const fetchChunkRange = (start, end, preserveAnchor) => {
    const url = `/api/chunk?page=${encodeURIComponent(page)}&start=${start}&end=${end}`;
    const p = ST.fetchJSON(url)
      .then(j => ingestChunk(j, preserveAnchor))
      .catch(() => {})
      .finally(() => {
        for (let idx = start; idx < end; idx++) if (inflight.get(idx) === p) inflight.delete(idx);
      });
    for (let idx = start; idx < end; idx++) inflight.set(idx, p);
    return p;
  };
  const mountRange = (start, end, opt = {}) => {
    if (!isChunked || !flow.children.length) return Promise.resolve();
    const ch = flow.children, n = ch.length;
    start = Math.max(0, Math.min(n, start));
    end = Math.max(start, Math.min(n, end));
    const cachedEntries = [], waitList = [], miss = [];
    for (let i = start; i < end; i++) {
      if (!isSlot(ch[i])) continue;
      const hit = blockCache.get(i);
      if (hit && hit.k === (ch[i].dataset.k || '')) {
        cachedEntries.push({ bi: i, html: hit.html, h: hit.h });
      } else if (inflight.has(i)) {
        const pr = inflight.get(i);
        if (!waitList.includes(pr)) waitList.push(pr);
      } else {
        miss.push(i);
      }
    }
    if (cachedEntries.length) applyMountedBatch(cachedEntries, !!opt.preserveAnchor);
    if (miss.length) {
      let runStart = miss[0], runPrev = miss[0];
      for (let m = 1; m <= miss.length; m++) {
        if (m < miss.length && miss[m] <= runPrev + 2 && miss[m] - runStart < 36) {
          runPrev = miss[m];
        } else {
          waitList.push(fetchChunkRange(runStart, runPrev + 1, !!opt.preserveAnchor));
          if (m < miss.length) runStart = runPrev = miss[m];
        }
      }
    }
    return waitList.length ? Promise.all(waitList) : Promise.resolve();
  };
  const fetchAnchorChunk = async h => {
    try {
      const j = await ST.fetchJSON(`/api/chunk?page=${encodeURIComponent(page)}&anchor=${encodeURIComponent(h)}`);
      if (j.bi < 0 || !j.blocks?.length) return -1;
      ingestChunk(j, false);
      return j.bi;
    } catch { return -1; }
  };
  const mountAnchorBlock = async id => {
    const slot = findSlotByAnchor(id);
    if (slot) {
      const sbi = +slot.dataset.bi;
      await mountRange(Math.max(0, sbi - 2), Math.min(flow.children.length, sbi + 5), { preserveAnchor: false });
      return sbi;
    }
    return fetchAnchorChunk(id);
  };
  const evictFar = (v0, v1, protectBi) => {
    if (!isChunked) return;
    const ch = flow.children, center = (v0 + v1) * 0.5, cands = [];
    let mountedCount = 0, mountedBytes = 0;
    for (let i = 0; i < ch.length; i++) {
      const node = ch[i];
      if (isSlot(node)) continue;
      mountedCount++;
      const b = +(node.dataset.bytes || 40000);
      mountedBytes += b;
      if (i >= v0 - 5 && i <= v1 + 7) continue;
      if (protectBi != null && Math.abs(i - protectBi) <= 2) continue;
      if ($('details.tool[open], mark.cur', node)) continue;
      cands.push({ bi: i, node, bytes: b, dist: Math.abs(i - center) });
    }
    if (mountedCount <= MAX_MOUNTED && mountedBytes <= MAX_MOUNTED_BYTES) return;
    cands.sort((a, b) => b.dist - a.dist);
    const drop = [], dropSet = new Set();
    for (const cand of cands) {
      if (mountedCount <= MAX_MOUNTED && mountedBytes <= MAX_MOUNTED_BYTES) break;
      drop.push(cand);
      dropSet.add(cand.bi);
      mountedCount--;
      mountedBytes -= cand.bytes;
    }
    if (!drop.length) return;
    const comp = findAnchorBlockForComp(dropSet);
    const measured = drop.map(d => Math.max(40, Math.round(d.node.getBoundingClientRect().height)));
    ST.bulk(() => {
      drop.forEach((d, k) => {
        if (!d.node.isConnected || d.node.parentNode !== flow) return;
        flow.replaceChild(makeSlot(d.bi, d.node.dataset.k, d.node.dataset.a, +(d.node.dataset.h || 320), measured[k]), d.node);
      });
    });
    finishLayoutMutation(comp);
  };
  const lastBlockAt = bottomEdge => {
    const ch = flow.children;
    let lo = 0, hi = ch.length - 1, hit = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (ch[mid].getBoundingClientRect().top < bottomEdge) { hit = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    return hit;
  };
  const syncWindow = protectBi => {
    if (!isChunked || !flow.children.length || jumping) return;
    const topEdge = scrollerTop(), bottomEdge = topEdge + ST.viewHOf();
    const v0 = Math.max(0, firstBlockAt(topEdge)), v1 = Math.max(v0, lastBlockAt(bottomEdge));
    mountRange(Math.max(0, v0 - 2), Math.min(flow.children.length, v1 + 4), { preserveAnchor: true }).then(() => {
      if (jumping) return;
      evictFar(v0, v1, protectBi);
      if (activeQ) highlightMounted(activeQ, null, true);
    });
  };
  const syncWindowLater = ST.debounce(() => syncWindow(), 45);

  /* ================= 会话内搜索 ================= */

  let marks = [], cur = -1, findBar = null, activeQ = '', view = 'full', marksCapped = false;
  let chunkFindHits = [], chunkFindPos = -1, chunkFindCtrl = null, chunkFindSeq = 0;
  const MAX_MARKS = 2500;

  const clearMarks = keepBar => {
    const parents = new Set();
    for (const m of marks) {
      const p = m.parentNode;
      if (!p) continue;
      p.replaceChild(document.createTextNode(m.textContent), m);
      parents.add(p);
    }
    for (const p of parents) p.normalize();
    marks = []; cur = -1; marksCapped = false;
    if (!keepBar && findBar) { findBar.remove(); findBar = null; }
  };
  const updateFindLabel = () => {
    if (!findBar) return;
    if (marks.length) {
      const suffix = isChunked && chunkFindHits.length > 1 ? ` · 共 ${chunkFindHits.length} 轮命中` : '';
      findBar.firstChild.textContent = `${cur + 1} / ${marks.length}${marksCapped ? '+' : ''}${suffix}`;
    } else if (isChunked && chunkFindHits.length) {
      findBar.firstChild.textContent = `共 ${chunkFindHits.length} 轮命中，按 Enter 跳转`;
    } else {
      findBar.firstChild.textContent = '对话文字里没有找到（工具调用展开后才会被搜索）';
    }
  };
  const ensureFindBar = () => {
    if (findBar) return;
    findBar = el('div', 'find');
    const up = ibtn('up', '上一处（Shift+Enter）', 'sm'), down = ibtn('down', '下一处（Enter）', 'sm');
    up.onclick = () => go(-1);
    down.onclick = () => go(1);
    findBar.append(el('span'), up, down);
    body.appendChild(findBar);
  };
  const jumpToChunkHit = async (pos, pickLast) => {
    if (!chunkFindHits.length) return;
    chunkFindPos = (pos + chunkFindHits.length) % chunkFindHits.length;
    const bi = chunkFindHits[chunkFindPos], seq = ++jumpSeq;
    jumping = true;
    await mountRange(Math.max(0, bi - 1), Math.min(flow.children.length, bi + 3), { preserveAnchor: false });
    if (seq !== jumpSeq) return;
    jumping = false;
    const host = flow.children[bi];
    highlightMounted(activeQ, host, true);
    if (!marks.length) return;
    let idx = -1;
    if (host) {
      for (let k = 0; k < marks.length; k++) {
        if (host.contains(marks[k])) {
          idx = k;
          if (!pickLast) break;
        }
      }
    }
    if (idx < 0) idx = pickLast ? marks.length - 1 : 0;
    if (cur >= 0 && marks[cur]) marks[cur].classList.remove('cur');
    cur = idx;
    const m = marks[cur];
    m.classList.add('cur');
    ST.reveal(m);
    m.scrollIntoView({ block: 'center' });
    updateFindLabel();
    spy(false, true);
    evictFar(bi, bi, bi);
  };
  const go = (stepDir, quiet) => {
    if (!marks.length) {
      if (isChunked && chunkFindHits.length) jumpToChunkHit(stepDir > 0 ? 0 : chunkFindHits.length - 1, stepDir < 0);
      return;
    }
    const next = cur + stepDir;
    if (isChunked && chunkFindHits.length > 1 && (next >= marks.length || next < 0)) {
      const curBi = cur >= 0 && marks[cur] ? blockIndexOf(marks[cur]) : -1;
      let p = chunkFindHits.indexOf(curBi);
      if (p < 0) p = chunkFindPos >= 0 ? chunkFindPos : 0;
      jumpToChunkHit(p + (stepDir > 0 ? 1 : -1), stepDir < 0);
      return;
    }
    if (cur >= 0 && marks[cur]) marks[cur].classList.remove('cur');
    cur = (next + marks.length) % marks.length;
    const m = marks[cur];
    m.classList.add('cur');
    if (!quiet) { ST.reveal(m); m.scrollIntoView({ block: 'center' }); }
    updateFindLabel();
  };
  const escRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const markRegex = (scope, re) => {
    const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT), nodes = [];
    let n;
    while ((n = walker.nextNode())) {
      if (n.parentNode.tagName !== 'MARK' && !n.parentNode.closest?.('.dn, .ds')) {
        re.lastIndex = 0;
        if (re.test(n.nodeValue)) nodes.push(n);
      }
    }
    for (const node of nodes) {
      if (marksCapped) break;
      const text = node.nodeValue, frag = document.createDocumentFragment();
      let last = 0, m;
      re.lastIndex = 0;
      while ((m = re.exec(text)) && m[0].length) {
        if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
        const mk = el('mark', null, m[0]);
        frag.appendChild(mk);
        marks.push(mk);
        last = m.index + m[0].length;
        if (marks.length >= MAX_MARKS) { marksCapped = true; break; }
      }
      if (last > 0) {
        if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
        node.parentNode.replaceChild(frag, node);
      }
    }
  };
  const highlightMounted = (q, near, quiet) => {
    const keep = quiet ? cur : -1;
    clearMarks(true);
    const words = ST.terms(q);
    if (!words.length) {
      if (findBar) { findBar.remove(); findBar = null; }
      return;
    }
    const uniq = Array.from(new Set(words)).sort((a, b) => b.length - a.length);
    const re = new RegExp(uniq.map(escRe).join('|'), 'gi');
    const skipSel = view === 'result'
      ? 'details.steps, .step, details.tools, details.think, details.sys, details.branch, details.fold'
      : 'details.tools, details.think, details.sys';
    for (const scope of $$('main .msg .body, main .step > .body, main .sent, main details.fold > .body, main details.tool[open] > .tc')) {
      if (marksCapped) break;
      if (view !== 'full' && scope.closest(skipSel)) continue;
      re.lastIndex = 0;
      if (re.test(scope.textContent)) markRegex(scope, re);
    }
    ensureFindBar();
    const hasAny = marks.length > 0 || (isChunked && chunkFindHits.length > 0);
    for (const b of $$('button', findBar)) b.hidden = !hasAny;
    if (!marks.length) { updateFindLabel(); return; }
    let start = 0;
    if (keep >= 0) start = Math.min(keep, marks.length - 1);
    else if (near) {
      const hitIdx = marks.findIndex(m => near.contains(m));
      if (hitIdx >= 0) start = hitIdx;
    }
    cur = start - 1;
    go(1, quiet);
  };
  const highlight = (q, near, quiet) => {
    activeQ = q;
    chunkFindHits = [];
    chunkFindPos = -1;
    chunkFindCtrl?.abort();
    chunkFindCtrl = null;
    if (!ST.terms(q).length) { clearMarks(false); return; }
    highlightMounted(q, near, quiet);
    if (!isChunked) return;
    const seq = ++chunkFindSeq;
    chunkFindCtrl = new AbortController();
    ST.fetchJSON(`/api/find?page=${encodeURIComponent(page)}&q=${encodeURIComponent(q)}&view=${encodeURIComponent(view)}`, { signal: chunkFindCtrl.signal })
      .then(j => {
        if (!j || seq !== chunkFindSeq || activeQ !== q) return;
        chunkFindHits = j.blocks || [];
        const hasAny = marks.length > 0 || chunkFindHits.length > 0;
        if (findBar) for (const b of $$('button', findBar)) b.hidden = !hasAny;
        updateFindLabel();
        if (!marks.length && chunkFindHits.length && !quiet && !jumping) {
          const v0 = Math.max(0, firstBlockAt(scrollerTop()));
          const pick = chunkFindHits.findIndex(bi => bi >= v0);
          jumpToChunkHit(pick < 0 ? 0 : pick, false);
        }
      }).catch(() => {});
  };
  ST.onToolLoaded = d => { if (activeQ) highlightMounted(activeQ, d, false); };

  /* ================= 视图与滚动 ================= */

  const VIEWS = ['full', 'chat', 'result'];
  const views = $$('#view button');
  const setView = (v, keep) => {
    if (!VIEWS.includes(v)) v = 'full';
    view = v;
    for (const b of views) b.classList.toggle('on', b.dataset.v === v);
    body.classList.toggle('chat', v === 'chat');
    body.classList.toggle('result', v === 'result');
    if (isChunked) {
      for (const slot of $$('#flow > .slot')) slot.style.minHeight = defaultSlotHeight(slot, v) + 'px';
    }
    if (keep) {
      ST.store('view', v);
      if (activeQ) highlight(activeQ, null, true);
    }
  };
  const switchView = v => {
    if (!VIEWS.includes(v)) v = 'full';
    if (v === view) return;
    keepPlace(() => setView(v, true));
    if (isChunked) syncWindow();
  };
  for (const b of views) b.onclick = () => switchView(b.dataset.v);

  const progEl = $('.progress'), floats = el('div', 'floats');
  const totop = ibtn('up', '回到开头'), toend = ibtn('down', '滑到底部');
  totop.dataset.act = 'top';
  toend.dataset.act = 'end';
  floats.append(totop, toend);
  body.appendChild(floats);

  let scrollAnim = 0, progRaf = 0;
  const stopSmoothScroll = () => { if (scrollAnim) { cancelAnimationFrame(scrollAnim); scrollAnim = 0; } };
  const barClearance = () => ($('.bar')?.offsetHeight || 56) + 20;
  const smoothScrollTo = (destY, animate, onDone) => {
    stopSmoothScroll();
    const maxY = Math.max(0, ST.scrollHOf() - ST.viewHOf());
    const targetY = Math.max(0, Math.min(maxY, destY));
    const startY = ST.scrollYOf(), diff = targetY - startY, dist = Math.abs(diff);
    if (!animate || ST.reducedMotion() || dist < 4) {
      ST.scrollToY(targetY);
      syncProgress();
      onDone?.();
      return;
    }
    const dur = Math.min(380, Math.max(200, 160 + Math.sqrt(dist) * 2.0)), t0 = performance.now();
    const frame = now => {
      const p = Math.min(1, (now - t0) / dur);
      ST.scrollToY(startY + diff * (1 - (1 - p) ** 3));
      syncProgress();
      if (p < 1) scrollAnim = requestAnimationFrame(frame);
      else { scrollAnim = 0; onDone?.(); }
    };
    scrollAnim = requestAnimationFrame(frame);
  };
  const alignNode = (node, animate, onDone) => {
    const clear = barClearance(), diff = (node.getBoundingClientRect().top - scrollerTop()) - clear;
    const doAnim = !!animate && Math.abs(diff) <= ST.viewHOf() * 2.2;
    smoothScrollTo(ST.scrollYOf() + diff, doAnim, () => {
      requestAnimationFrame(() => {
        if (!node.isConnected) return;
        const err = (node.getBoundingClientRect().top - scrollerTop()) - barClearance();
        if (Math.abs(err) > 2) ST.scrollByY(err);
        syncProgress();
        onDone?.();
      });
    });
  };
  if (ST.mainEl) {
    ST.mainEl.addEventListener('wheel', stopSmoothScroll, { passive: true });
    ST.mainEl.addEventListener('touchstart', stopSmoothScroll, { passive: true });
    ST.mainEl.addEventListener('pointerdown', e => { if (e.target === ST.mainEl) stopSmoothScroll(); });
  }
  window.addEventListener('wheel', stopSmoothScroll, { passive: true });
  window.addEventListener('touchstart', stopSmoothScroll, { passive: true });

  const syncProgress = () => {
    const y = ST.scrollYOf(), vh = ST.viewHOf(), sh = ST.scrollHOf(), max = Math.max(0, sh - vh);
    if (progEl) progEl.style.transform = `scaleX(${max > 0 ? Math.min(1, Math.max(0, y / max)) : 0})`;
    totop.classList.toggle('on', y > 120);
    toend.classList.toggle('on', sh - (y + vh) > 120);
  };
  const syncProgressSoon = () => {
    if (progRaf) return;
    progRaf = requestAnimationFrame(() => { progRaf = 0; syncProgress(); });
  };

  const firstBlockAt = clear => {
    const ch = flow.children;
    let lo = 0, hi = ch.length - 1, hit = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (ch[mid].getBoundingClientRect().bottom > clear) { hit = mid; hi = mid - 1; }
      else lo = mid + 1;
    }
    return hit;
  };
  const keepPlace = fn => {
    stopSmoothScroll();
    const clear = scrollerTop() + barClearance(), at = firstBlockAt(clear);
    let blk = at >= 0 ? flow.children[at] : null, ref = blk, childIdx = -1, top = 0;
    if (blk) {
      if (blk.classList.contains('turn')) {
        for (let i = 0; i < blk.children.length; i++) {
          const cr = blk.children[i].getBoundingClientRect();
          if (cr.height > 0 && cr.bottom > clear) { ref = blk.children[i]; childIdx = i; top = cr.top; break; }
        }
      }
      if (ref === blk) top = blk.getBoundingClientRect().top;
    }
    fn();
    if (!blk) { syncProgress(); return; }
    if (!blk.isConnected) {
      blk = flow.children[at];
      ref = (blk && childIdx >= 0 && blk.children[childIdx]) || blk;
    }
    if (ref) {
      const nr = ref.getBoundingClientRect();
      if (nr.height > 0 || nr.width > 0) {
        ST.scrollByY(nr.top - top);
      } else if (blk) {
        let fb = null;
        for (let j = Math.max(0, childIdx); j < blk.children.length; j++) {
          if (blk.children[j].getBoundingClientRect().height > 0) { fb = blk.children[j]; break; }
        }
        if (!fb) {
          for (let k = childIdx - 1; k >= 0; k--) {
            if (blk.children[k].getBoundingClientRect().height > 0) { fb = blk.children[k]; break; }
          }
        }
        ST.scrollByY((fb || blk).getBoundingClientRect().top - clear);
      }
    }
    syncProgress();
  };

  /* ================= 左侧提问目录与阅读位置记忆 ================= */

  const navEl = $('.layout > nav'), tocEl = $('nav .toc'), sortBtn = $('.toc-sort');
  let rawToc = tocEl ? tocEl.innerHTML : '', tocSort = ST.store('toc-sort') === 'desc' ? 'desc' : 'asc';

  const buildDescToc = html => {
    const groups = [];
    let curDay = null, curGroup = null;
    for (const n of ST.parse(html)) {
      if (n.classList.contains('fk')) {
        groups.push({ fk: n });
        curGroup = null;
      } else if (n.classList.contains('d')) {
        curDay = n;
        curGroup = { day: n, items: [] };
        groups.push(curGroup);
      } else {
        if (!curGroup) {
          curGroup = { day: curDay ? curDay.cloneNode(true) : null, items: [] };
          groups.push(curGroup);
        }
        curGroup.items.push(n);
      }
    }
    const frag = document.createDocumentFragment();
    for (const g of groups.reverse()) {
      if (g.fk) {
        frag.appendChild(g.fk);
      } else if (g.items.length) {
        if (g.day) frag.appendChild(g.day);
        for (const a of g.items.reverse()) frag.appendChild(a);
      }
    }
    return frag;
  };
  const renderToc = () => {
    if (!tocEl) return;
    if (tocSort === 'desc') {
      tocEl.textContent = '';
      tocEl.appendChild(buildDescToc(rawToc));
    } else {
      tocEl.innerHTML = rawToc;
    }
    if (sortBtn) {
      const lbl = $('span', sortBtn);
      if (lbl) lbl.textContent = tocSort === 'desc' ? '倒序' : '正序';
      sortBtn.classList.toggle('desc', tocSort === 'desc');
      sortBtn.title = tocSort === 'desc' ? '当前倒序（最新提问在上），点击切为正序' : '当前正序（最早提问在上），点击切为倒序';
    }
  };
  const scrollTocTo = a => {
    if (!tocEl || !a) return;
    const tr = tocEl.getBoundingClientRect(), ar = a.getBoundingClientRect();
    if (ar.top < tr.top + 28) tocEl.scrollTop += ar.top - (tr.top + 28);
    else if (ar.bottom > tr.bottom - 28) tocEl.scrollTop += ar.bottom - (tr.bottom - 28);
  };

  const inspEl = $('#insp'), inspBody = $('#insp-body');
  let inspTab = 'ws', inspOpen = false, inspScrim = null, inspUser = ST.store('insp');
  const isWide = () => window.innerWidth >= 1240;
  const readInfo = () => {
    const node = $('#info');
    if (!node) return null;
    try { return JSON.parse(node.textContent); } catch { return null; }
  };
  const hasWorkspaceItems = d => !!(d && (d.subagents?.length || d.collab_summary || d.plan?.items?.length || d.changed?.length || d.web_sources?.length));
  const closeInspScrim = () => {
    if (!inspScrim) return;
    const s = inspScrim;
    inspScrim = null;
    s.classList.remove('in');
    setTimeout(() => s.remove(), 200);
  };
  const paintInspector = () => {
    if (!inspEl || !inspBody) return;
    const d = readInfo();
    const collabTab = $('[data-it="collab"]', inspEl);
    if (collabTab) collabTab.hidden = !d?.collab_summary;
    const runDot = $('.tab-dot', inspEl);
    if (runDot) runDot.hidden = !(d?.subagents || []).some(a => a.state === 'running');
    if (inspTab === 'collab' && !d?.collab_summary) inspTab = 'ws';
    for (const b of $$('[data-it]', inspEl)) {
      const on = b.dataset.it === inspTab;
      b.classList.toggle('on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    }
    if (!inspOpen || !d) return;
    const prevTop = inspBody.scrollTop;
    const prevFilt = $('.sub-filter', inspBody)?.value || '';
    if (inspTab === 'ws') {
      ST.renderWorkspace?.(inspBody, d);
      if (prevFilt) {
        const nf = $('.sub-filter', inspBody);
        if (nf) { nf.value = prevFilt; nf.dispatchEvent(new Event('input', { bubbles: true })); }
      }
      inspBody.scrollTop = prevTop;
    } else if (inspTab === 'info') {
      inspBody.textContent = '';
      ST.fillInfo?.(inspBody, d, { docked: true });
      inspBody.scrollTop = prevTop;
    } else if (inspTab === 'collab') {
      inspBody.textContent = '';
      inspBody.appendChild(el('div', 'shimmer'));
      ST.loadCollab?.(page, body.dataset.sig || '').then(data => {
        if (inspTab === 'collab' && inspOpen) ST.renderCollabView?.(inspBody, data, { compact: true });
      }).catch(() => {
        if (inspTab === 'collab' && inspOpen) inspBody.textContent = '读取协作数据失败：本地服务没有响应。';
      });
    }
  };
  const setInspector = (open, userSet) => {
    if (!inspEl) return;
    inspOpen = !!open;
    if (userSet && isWide()) {
      inspUser = inspOpen ? '1' : '0';
      ST.store('insp', inspUser);
    }
    body.classList.toggle('insp-open', inspOpen);
    body.classList.toggle('insp-docked', inspOpen && isWide());
    const btn = $('.bar [data-act="panel"]');
    if (btn) {
      btn.classList.toggle('on', inspOpen);
      btn.setAttribute('aria-expanded', inspOpen ? 'true' : 'false');
    }
    if (inspOpen && !isWide()) {
      closeNavDrawer();
      if (!inspScrim) {
        inspScrim = el('div', 'insp-scrim');
        inspScrim.onclick = () => setInspector(false, false);
        body.appendChild(inspScrim);
        requestAnimationFrame(() => inspScrim?.classList.add('in'));
      }
    } else {
      closeInspScrim();
    }
    if (inspOpen) paintInspector();
    syncProgress();
  };
  if (inspEl) {
    inspEl.addEventListener('click', e => {
      const tb = e.target.closest?.('[data-it]');
      if (tb) {
        if (tb.dataset.it === inspTab) return;
        inspTab = tb.dataset.it;
        paintInspector();
        return;
      }
      const anc = e.target.closest?.('a[href^="#"]');
      if (anc && !isWide()) setInspector(false, false);
    });
  }

  ST.actions.panel = () => setInspector(!inspOpen, true);
  ST.actions.info = () => {
    if (!inspEl) { ST.openInfo(page); return; }
    if (inspOpen && inspTab === 'info') { setInspector(false, true); return; }
    inspTab = 'info';
    setInspector(true, false);
  };
  let navScrim = null;
  const syncTocBtn = open => {
    const b = $('[data-act="toc"]');
    if (b) b.setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  const closeNavDrawer = () => {
    if (!navEl?.classList.contains('open')) return;
    navEl.classList.remove('open');
    syncTocBtn(false);
    if (navScrim) {
      const s = navScrim;
      navScrim = null;
      s.classList.remove('in');
      setTimeout(() => s.remove(), 200);
    }
  };
  ST.onBeforeLayer = () => {
    closeNavDrawer();
    if (!isWide() && inspOpen) setInspector(false, false);
  };
  ST.actions.toc = () => {
    if (!navEl) return;
    if (navEl.classList.contains('open')) { closeNavDrawer(); return; }
    if (!isWide() && inspOpen) setInspector(false, false);
    navScrim = el('div', 'nav-scrim');
    navScrim.onclick = closeNavDrawer;
    body.appendChild(navScrim);
    navEl.classList.add('open');
    syncTocBtn(true);
    requestAnimationFrame(() => navScrim?.classList.add('in'));
    const curA = $('nav .toc a.on');
    if (curA) scrollTocTo(curA);
  };
  ST.actions.subagents = () => {
    const d = readInfo();
    const subs = d?.subagents || [];
    if (!subs.length && !d?.collab_summary) return;
    if (subs.length === 1 && !d?.collab_summary?.is_swarm && ST.openAgent) {
      ST.openAgent(subs[0].id, false);
      return;
    }
    if (inspEl) {
      inspTab = (inspOpen && inspTab === 'ws' && d?.collab_summary) ? 'collab' : 'ws';
      setInspector(true, false);
      const card = $('.ic-ag', inspBody);
      if (card) ST.flash(card);
    }
  };
  ST.actions.swarm = b => {
    if (b?.dataset?.wide === '1' || !inspEl) {
      ST.openSwarm?.(page);
      return;
    }
    inspTab = 'collab';
    setInspector(true, false);
  };
  ST.actions.submore = b => {
    const strip = b.closest('.sub-strip');
    if (!strip) return;
    const expanded = strip.classList.toggle('all');
    const extra = $$('.sub-chip.extra', strip).length;
    b.textContent = expanded ? '收起' : `+${extra} 更多`;
    b.setAttribute('aria-expanded', expanded ? 'true' : 'false');
  };
  const syncThinkBtn = () => {
    const btn = $('[data-act="thinks"]');
    if (btn) btn.textContent = thinkFolded ? '展开全部思考' : '折叠全部思考';
  };
  ST.actions.thinks = b => {
    thinkFolded = !thinkFolded;
    ST.store('think-fold', thinkFolded ? '1' : '0');
    if (!thinkFolded && view !== 'full') setView('full', true);
    ST.bulk(() => {
      for (const d of $$('details.think', flow)) d.open = !thinkFolded;
    });
    syncThinkBtn();
    const m = b?.closest('details');
    if (m) m.open = false;
    syncProgress();
  };
  ST.actions.top = () => {
    if (!isChunked) { smoothScrollTo(0, true); return; }
    const seq = ++jumpSeq;
    jumping = true;
    mountRange(0, Math.min(flow.children.length, 6), { preserveAnchor: false }).then(() => {
      if (seq !== jumpSeq) return;
      jumping = false;
      smoothScrollTo(0, false, () => { spy(false, true); evictFar(0, 5); });
    });
  };
  ST.actions.end = () => {
    if (!isChunked) { smoothScrollTo(ST.scrollHOf(), true); return; }
    const seq = ++jumpSeq, n = flow.children.length;
    jumping = true;
    mountRange(Math.max(0, n - 6), n, { preserveAnchor: false }).then(() => {
      if (seq !== jumpSeq) return;
      jumping = false;
      smoothScrollTo(ST.scrollHOf(), false, () => {
        requestAnimationFrame(() => {
          ST.scrollToY(ST.scrollHOf());
          spy(false, true);
          evictFar(Math.max(0, n - 6), n - 1);
        });
      });
    });
  };
  ST.actions.tocsort = () => {
    tocSort = tocSort === 'desc' ? 'asc' : 'desc';
    ST.store('toc-sort', tocSort);
    renderToc();
    collect();
    spy(false, false);
    if (tocEl) tocEl.scrollTop = 0;
  };
  ST.actions.tools = b => {
    const all = $$('details.tools', flow), open = isChunked ? !toolsExpanded : !all.some(x => x.open);
    toolsExpanded = open;
    if (open && view !== 'full') setView('full', true);
    ST.bulk(() => {
      if (open) for (const d of $$('details.steps', flow)) d.open = true;
      for (const x of all) {
        if (open) ST.hydrate?.(x);
        x.open = open;
      }
    });
    b.firstChild.textContent = open ? '收起全部工具调用' : '展开全部工具调用';
    b.closest('details').open = false;
    syncProgress();
  };
  ST.actions.fold = b => {
    const d = b.closest('details.steps');
    ST.bulk(() => { d.open = false; });
    d.scrollIntoView({ block: 'center' });
    syncProgress();
  };

  let promptBlocks = [], links = Object.create(null), active = null, pinnedId = '', pinnedUntil = 0;
  const setActiveLink = (a, syncToc) => {
    if (a === active) return;
    active?.classList.remove('on');
    active = a || null;
    if (a) {
      a.classList.add('on');
      if (syncToc && !navEl?.matches(':hover')) scrollTocTo(a);
    }
  };
  const pinTarget = id => {
    pinnedId = id || '';
    pinnedUntil = Date.now() + 500;
    if (id && links[id]) setActiveLink(links[id], true);
  };
  const collectBlocks = () => {
    // 始终只取 #flow 顶层带 data-a 的块（兼容已挂载的 .turn 与未挂载的 .slot），保证坐标严格单调递增
    promptBlocks = $$('#flow > [data-a]');
    if (!promptBlocks.length) promptBlocks = $$('#flow > .turn > .msg.user[id]');
  };
  const collect = () => {
    collectBlocks();
    links = Object.create(null);
    for (const a of $$('nav .toc a')) links[a.getAttribute('href').slice(1)] = a;
    if (active?.isConnected) active.classList.remove('on');
    active = $('nav .toc a.on') || null;
  };
  const promptIdOf = node => node?.dataset.a || node?.id || '';
  const current = () => {
    if (!promptBlocks.length) return null;
    const baseTop = scrollerTop(), vh = ST.viewHOf(), lastBlk = promptBlocks[promptBlocks.length - 1];
    if (ST.scrollYOf() > 40 && ST.scrollYOf() + vh >= ST.scrollHOf() - 16 && lastBlk.getBoundingClientRect().top < baseTop + vh) {
      return lastBlk;
    }
    const line = baseTop + barClearance() + 40;
    let lo = 0, hi = promptBlocks.length - 1, best = null;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (promptBlocks[mid].getBoundingClientRect().top <= line) { best = promptBlocks[mid]; lo = mid + 1; }
      else hi = mid - 1;
    }
    return best || promptBlocks[0];
  };
  const atEnd = () => ST.viewHOf() + ST.scrollYOf() >= ST.scrollHOf() - 200;

  const spy = (moved, syncToc) => {
    syncProgress();
    if (pill && atEnd()) pill.classList.remove('on');
    if (pinnedId && Date.now() < pinnedUntil && links[pinnedId]) {
      setActiveLink(links[pinnedId], false);
      return;
    }
    pinnedId = '';
    const best = current();
    setActiveLink(best && links[promptIdOf(best)], moved || syncToc);
  };
  const savePos = () => {
    const sy = Math.round(ST.scrollYOf());
    if (sy < 80) { ST.store(posKey, null); return; }
    const clear = scrollerTop() + barClearance(), at = firstBlockAt(clear);
    let anchorTop = 0, anchorId = '';
    for (let idx = at; idx >= 0 && idx < flow.children.length && !anchorId; idx++) {
      const blk = flow.children[idx];
      if (isSlot(blk)) {
        if (blk.dataset.a) { anchorId = blk.dataset.a; anchorTop = blk.getBoundingClientRect().top; break; }
        continue;
      }
      const candidates = [
        ...(blk.id ? [blk] : []),
        ...$$('.msg[id], .step[id], .sent[id], details.fold[id], .line[id], details.tools[open] details.tool[id]', blk),
      ];
      for (const cand of candidates) {
        const r = cand.getBoundingClientRect();
        if (r.height > 0 && r.bottom > clear) { anchorId = cand.id; anchorTop = r.top; break; }
      }
      if (!anchorId && blk.dataset.a) { anchorId = blk.dataset.a; anchorTop = blk.getBoundingClientRect().top; }
    }
    ST.store(posKey, JSON.stringify(anchorId ? { id: anchorId, y: Math.round(anchorTop), sy } : { id: '', y: 0, sy }));
  };
  const applyRestoredAnchor = (anchor, rec) => {
    if (!anchor.offsetHeight) ST.bulk(() => ST.reveal(anchor));
    if (!anchor.offsetHeight) {
      const host = anchor.closest('.turn');
      anchor = (host && ($('.msg.asst', host) || $('.msg.user', host))) || null;
      rec.y = scrollerTop() + barClearance();
    }
    if (anchor?.offsetHeight) {
      ST.scrollByY(anchor.getBoundingClientRect().top - rec.y);
      requestAnimationFrame(() => {
        if (!userMoved && anchor.isConnected && anchor.offsetHeight) {
          ST.scrollByY(anchor.getBoundingClientRect().top - rec.y);
          spy(false, true);
        }
      });
      return true;
    }
    return false;
  };
  const restorePos = () => {
    const raw = ST.store(posKey);
    if (!raw) return false;
    let rec = null;
    if (raw.startsWith('{')) {
      try { rec = JSON.parse(raw); } catch { return false; }
    } else {
      rec = { id: raw, y: 76, sy: 0 };
    }
    if (!rec) return false;
    const anchor = rec.id ? findAnchorTarget(rec.id) : null;
    if (anchor && applyRestoredAnchor(anchor, rec)) return true;
    if (isChunked && rec.id) {
      const seq = ++jumpSeq;
      jumping = true;
      mountAnchorBlock(rec.id).then(() => {
        if (seq !== jumpSeq) return;
        jumping = false;
        const t = findAnchorTarget(rec.id);
        if (t) {
          applyRestoredAnchor(t, rec);
          const bi = blockIndexOf(t);
          if (bi >= 0) evictFar(bi, bi, bi);
        } else if (rec.sy > 0) {
          ST.scrollToY(rec.sy);
          syncWindow();
        }
      });
      return true;
    }
    if (rec.sy > 0) { ST.scrollToY(rec.sy); if (isChunked) syncWindow(); return true; }
    return false;
  };

  const step = dir => {
    if (!promptBlocks.length) return;
    const clear = scrollerTop() + barClearance() + 10;
    let idx = -1, lo = 0, hi = promptBlocks.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (promptBlocks[mid].getBoundingClientRect().top <= clear) { idx = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    const nextIdx = dir > 0 ? idx + 1 : (idx >= 0 && promptBlocks[idx].getBoundingClientRect().top < clear - 28 ? idx : idx - 1);
    const next = promptBlocks[Math.max(0, Math.min(promptBlocks.length - 1, nextIdx))];
    if (!next) return;
    const aid = promptIdOf(next);
    if (aid && isSlot(next)) {
      if (location.hash !== '#' + aid) history.replaceState(null, '', '#' + aid);
      jump(true);
    } else {
      if (aid) pinTarget(aid);
      alignNode(next, true, () => { if (isChunked) syncWindow(); });
    }
  };
  const turnInView = () => {
    const y = scrollerTop() + barClearance() + 40, at = firstBlockAt(y);
    if (at < 0) return null;
    const blk = flow.children[at];
    return blk.classList.contains('turn') && blk.getBoundingClientRect().top <= y ? blk : null;
  };
  const findAnchorTarget = h => {
    if (!h) return null;
    const isR = h.startsWith('r-'), ru = isR ? h.slice(2).replace(/[^\w]/g, '') : '';
    let t = document.getElementById(h) || (isR && ru ? $(`[data-r="${ru}"]`) : null);
    if (t) return t;
    // 目标可能在折叠工具组/压缩摘要/系统通知的惰性 <template class="lazy-b"> 内：精准定位并仅水合该块
    const sel = isR && ru ? `[data-r="${ru}"]` : `[id="${h.replace(/["\\]/g, '')}"]`;
    for (const tpl of $$('template.lazy-b', flow)) {
      const c = tpl.content;
      if ((!isR && c.getElementById) ? c.getElementById(h) : c.querySelector(sel)) {
        ST.hydrate?.(tpl.parentNode);
        return document.getElementById(h) || (isR && ru ? $(`[data-r="${ru}"]`) : null);
      }
    }
    return null;
  };
  const finishJump = (t, h, animate, protectBi) => {
    ST.bulk(() => { ST.hydrate?.(t); ST.reveal(t); });
    if (!t.offsetHeight && view !== 'full') {
      setView(view === 'result' && t.closest('.step') ? 'chat' : 'full', false);
    }
    const pid = t.closest('#flow > [data-a]')?.dataset.a || (links[h] ? h : '');
    if (pid) pinTarget(pid);
    if (activeQ) highlightMounted(activeQ, t, true);
    alignNode(t, animate, () => {
      if (isChunked && protectBi != null && protectBi >= 0) evictFar(protectBi, protectBi, protectBi);
      else if (isChunked) syncWindow();
    });
    for (const x of $$('.flash')) x.classList.remove('flash');
    ST.flash(t);
    return t;
  };
  const jump = animate => {
    const h = decodeURIComponent(location.hash.slice(1));
    if (!h) return null;
    const seq = ++jumpSeq;
    if (links[h]) pinTarget(h);
    const t = findAnchorTarget(h);
    if (t) return finishJump(t, h, !!animate, blockIndexOf(t));
    if (!isChunked) return null;
    jumping = true;
    const slot = findSlotByAnchor(h);
    mountAnchorBlock(h).then(bi => {
      if (seq !== jumpSeq) return;
      jumping = false;
      const target = findAnchorTarget(h);
      if (target) finishJump(target, h, false, bi);
    });
    return slot || true;
  };

  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest('a[href^="#"]');
    if (!a || a.closest('.agent-drawer')) return;
    const href = a.getAttribute('href');
    if (!href || href === '#') return;
    const h = decodeURIComponent(href.slice(1));
    if (!isChunked && !findAnchorTarget(h)) return;
    e.preventDefault();
    if (a.closest('.layout > nav')) closeNavDrawer();
    if (location.hash !== href) history.pushState(null, '', href);
    jump(true);
  });

  /* ================= 增量更新 ================= */

  let pill = null;
  const showPill = () => {
    if (!pill) {
      pill = el('button', 'newpill');
      pill.type = 'button';
      pill.append(el('span', null, '有新内容'), ST.icon('down'));
      pill.onclick = () => { pill.classList.remove('on'); ST.actions.end(); };
      body.appendChild(pill);
    }
    requestAnimationFrame(() => pill.classList.add('on'));
  };
  const keepOpen = (o, n) => {
    if (isSlot(o) || isSlot(n)) return;
    const os = $('details.steps', o), ns = $('details.steps', n);
    if (os && ns) ns.open = os.open;
    for (const t of $$('details.tools[open] > details.tool:first-of-type, details.tool[open]', o)) {
      if (!t.dataset.u) continue;
      const sel = `details.tool[data-u="${t.dataset.u.replace(/"/g, '')}"]`;
      let m = $(sel, n);
      if (!m) {
        for (const tpl of $$('details.tools > template.lazy-b', n)) {
          if (tpl.content.querySelector(sel)) {
            ST.hydrate?.(tpl.parentNode);
            m = $(sel, n);
            if (m) break;
          }
        }
      }
      if (!m) continue;
      m.parentNode.open = true;
      if (t.open) m.open = true;
    }
    const nthinks = $$('details.think', n);
    $$('details.think', o).forEach((t, i) => { if (nthinks[i]) nthinks[i].open = t.open; });
  };
  const countTurns = nodes => nodes.reduce((n, node) => n + (node.classList.contains('turn') || (isSlot(node) && node.dataset.a) ? 1 : 0), 0);
  const apply = (j, manual) => {
    const olds = Array.from(flow.children);
    if (j.sig === body.dataset.sig && j.start === olds.length && !j.blocks.length) return { changed: false };
    for (const k of Array.from(blockCache.keys())) if (k >= j.start) blockCache.delete(k);
    const news = ST.parse(j.blocks.join('\n')), end = atEnd();
    const removedTurns = countTurns(olds.slice(j.start)), addedTurns = countTurns(news);
    keepPlace(() => {
      const head = $('main .head'), nhead = ST.parse(j.head)[0];
      const filesOpen = !!$('.files:not(.subagents)[open]', head);
      const subsOpen = !!$('.files.subagents[open]', head);
      const stripAll = !!$('.sub-strip.all', head);
      const subFilter = $('.sub-filter', head)?.value || '';
      head.replaceWith(nhead);
      if (filesOpen && $('.files:not(.subagents)', nhead)) $('.files:not(.subagents)', nhead).open = true;
      if (subsOpen && $('.files.subagents', nhead)) $('.files.subagents', nhead).open = true;
      if (stripAll) {
        const st = $('.sub-strip', nhead), more = $('.sub-more', nhead);
        if (st) st.classList.add('all');
        if (more) { more.textContent = '收起'; more.setAttribute('aria-expanded', 'true'); }
      }
      if (subFilter) {
        const sf = $('.sub-filter', nhead);
        if (sf) { sf.value = subFilter; sf.dispatchEvent(new Event('input', { bubbles: true })); }
      }
      news.forEach((n, k) => {
        const o = olds[j.start + k];
        n.dataset.bi = String(j.start + k);
        if (isSlot(n)) {
          if (o && o.dataset.k === n.dataset.k && o.dataset.mh) {
            n.dataset.mh = o.dataset.mh;
            n.dataset.mv = o.dataset.mv || '';
          }
          n.style.minHeight = defaultSlotHeight(n, view) + 'px';
          return;
        }
        n.dataset.bytes = String((j.blocks[k] || '').length);
        if (o && !isSlot(o)) keepOpen(o, n);
        else {
          if (thinkFolded) for (const x of $$('details.think', n)) x.open = false;
          if (!o && !j.sparse) n.classList.add('new');
        }
      });
      ST.bulk(() => {
        for (let i = j.start; i < olds.length; i++) olds[i].remove();
        const frag = document.createDocumentFragment();
        for (const n of news) { ST.awaitImages(n); frag.appendChild(n); }
        flow.appendChild(frag);
      });
    });
    if ($('#info') && j.info) $('#info').textContent = JSON.stringify(j.info);
    ST.clearCollabCache?.();
    if (j.info) {
      const subs = j.info.subagents || [], cs = j.info.collab_summary;
      const pillBtn = $('.bar .sub-pill');
      if (subs.length || cs) {
        const runN = subs.filter(a => a.state === 'running').length;
        const btn = pillBtn || (() => {
          const b = el('button', 'sub-pill');
          b.type = 'button';
          b.dataset.act = 'subagents';
          b.title = '查看子代理与协作（G）';
          const vSeg = $('.bar #view');
          if (vSeg) vSeg.after(b);
          return b;
        })();
        btn.classList.toggle('run', runN > 0);
        btn.textContent = '';
        const isCollabNet = !!(cs?.is_swarm || cs?.edges > 0 || subs.length >= 2);
        btn.append(ST.icon(isCollabNet ? 'swarm' : 'agents'), el('span', null, cs?.is_swarm ? `Swarm · ${subs.length}` : `${subs.length} 个子代理`));
        if (runN) btn.appendChild(el('span', 'sp-run', `${runN} 运行中`));
      } else if (pillBtn) {
        pillBtn.remove();
      }
    }
    if (tocEl && j.toc !== rawToc) {
      const tst = tocEl.scrollTop;
      rawToc = j.toc;
      renderToc();
      tocEl.scrollTop = tst;
    }
    body.dataset.sig = j.sig;
    document.title = j.title;
    paintInspector();
    collect();
    spy(false, false);
    if (activeQ) highlight(activeQ, null, true);
    if (end) ST.scrollToY(ST.scrollHOf());
    else if (!manual && news.length) showPill();
    syncProgress();
    if (isChunked) syncWindowLater();
    const more = addedTurns - removedTurns;
    return {
      changed: true,
      text: more > 0 ? `已更新 · 新增 ${more} 轮对话` : '已更新到最新内容',
      action: end ? null : { action: '跳到最新', run: ST.actions.end },
    };
  };
  ST.actions.reload = () => {
    const u = new URL(location.href);
    u.searchParams.set('fresh', '1');
    location.href = u.toString();
  };
  ST.setPull(async fresh => {
    const ch = Array.from(flow.children);
    const payload = { page, keys: ch.map(n => n.dataset.k || '') };
    if (isChunked) {
      payload.chunked = true;
      payload.mounted = [];
      ch.forEach((n, idx) => { if (!isSlot(n)) payload.mounted.push(idx); });
    }
    const j = await ST.fetchJSON('/api/blocks' + (fresh ? '?fresh=1' : ''), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    return apply(j, fresh);
  });

  ST.keys = [
    ['J  K', '下一条 / 上一条你的提问'], ['1  2  3', '完整 / 对话 / 结果视图'],
    ['E', '折起或展开当前这一轮的过程'], ['G', '子代理与协作图'], [']', '展开或收起右侧工作区面板'], ['I', '会话详情'],
    ['Enter  Shift+Enter', '搜索时跳到下一处 / 上一处'], ['←  →', '放大图片时切换上一张 / 下一张'],
  ];

  let ready = false, userMoved = false;
  const savePosLater = ST.debounce(savePos, 140), spyLater = ST.debounce(() => spy(true), 45);
  setView(ST.store('view') || 'full', false);
  if (thinkFolded) {
    ST.bulk(() => { for (const d of $$('details.think', flow)) d.open = false; });
  }
  syncThinkBtn();
  renderToc();
  collect();
  if (inspEl) {
    const d0 = readInfo();
    const shouldOpen = isWide() && (inspUser === '1' || (inspUser == null && hasWorkspaceItems(d0)));
    setInspector(shouldOpen, false);
    if (!shouldOpen) paintInspector();
  }

  const fq = $('#fq'), target = jump(false);
  let q0 = '';
  if (fq) {
    q0 = new URLSearchParams(location.search).get('q') || '';
    if (q0) { fq.value = q0; highlight(q0, target?.nodeType ? target : null); }
    fq.oninput = ST.debounce(() => highlight(fq.value.trim(), null), 250);
    fq.onkeydown = e => {
      if (e.key === 'Enter') go(e.shiftKey ? -1 : 1);
      if (e.key === 'Escape') { fq.value = ''; highlight('', null); fq.blur(); }
    };
  }
  window.addEventListener('hashchange', () => jump(true));

  const restored = !target && !q0 && restorePos();
  spy(false, restored || !!target);
  requestAnimationFrame(() => {
    ready = true;
    syncProgress();
    if (isChunked && !jumping) syncWindow();
  });

  ST.onMainScroll(() => {
    syncProgressSoon();
    if (!ready) return;
    userMoved = true;
    if (pinnedId && Date.now() >= pinnedUntil) pinnedId = '';
    spyLater();
    savePosLater();
    if (isChunked) syncWindowLater();
  });
  window.addEventListener('resize', ST.debounce(() => {
    if (window.innerWidth > 1020) closeNavDrawer();
    if (inspEl) {
      if (isWide()) {
        closeInspScrim();
        body.classList.toggle('insp-docked', inspOpen);
      } else {
        body.classList.remove('insp-docked');
        if (inspOpen) setInspector(false, false);
      }
    }
    syncProgress();
    if (isChunked) syncWindow();
  }, 120));
  window.addEventListener('pagehide', () => { if (userMoved) savePos(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden && userMoved) savePos(); });

  document.addEventListener('keydown', e => {
    if (navEl?.classList.contains('open')) {
      if (e.key === 'Escape') closeNavDrawer();
      return;
    }
    if (inspOpen && !isWide() && e.key === 'Escape' && !ST.hasModal()) {
      setInspector(false, false);
      return;
    }
    if (ST.hasModal() || ST.typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key;
    if (k === 'j') step(1);
    else if (k === 'k') step(-1);
    else if (k === '/' && fq) { e.preventDefault(); fq.focus(); fq.select(); }
    else if (k === 'i' && $('#info')) ST.actions.info();
    else if (k === 'g') ST.actions.subagents();
    else if (k === ']' && inspEl) ST.actions.panel();
    else if (k >= '1' && k <= '3') switchView(VIEWS[k - 1]);
    else if (k === 'e' && view !== 'result') {
      const d = turnInView()?.querySelector('details.steps');
      if (d) keepPlace(() => ST.bulk(() => { d.open = !d.open; }));
    }
  });
})();
