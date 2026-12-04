// 会话页交互：视图切换、会话内搜索、窗口化分块加载、目录正倒序与精准跟随、阅读位置记忆、增量块更新
(function () {
  'use strict';
  var ST = window.ST;
  var body = ST.body, $ = ST.$, $$ = ST.$$, el = ST.el, ibtn = ST.ibtn;
  var flow = $('#flow'), page = body.dataset.page || '', isChunked = body.dataset.chunked === '1';
  var posKey = 'pos:' + (page || location.pathname);

  function scrollerTop() {
    var s = ST.mainScroller();
    return s === window ? 0 : s.getBoundingClientRect().top;
  }
  function isSlot(n) { return !!(n && n.classList && n.classList.contains('slot')); }

  /* ================= 窗口化分块挂载（超长会话专用） ================= */

  var blockCache = new Map();       // bi -> { html, bytes, k, a, h }
  var inflight = new Map();         // bi -> Promise
  var MAX_CACHE = 80, MAX_MOUNTED = 20, MAX_MOUNTED_BYTES = 1500000;
  var toolsExpanded = false, jumping = false, jumpSeq = 0;

  function cachePut(bi, rec) {
    if (blockCache.has(bi)) blockCache.delete(bi);
    blockCache.set(bi, rec);
    while (blockCache.size > MAX_CACHE) {
      var oldest = blockCache.keys().next().value;
      blockCache.delete(oldest);
    }
  }
  function defaultSlotHeight(slot, v) {
    if (slot.dataset.mv === v && slot.dataset.mh) return +slot.dataset.mh;
    if (v === 'result') return 160;
    if (v === 'chat') return 300;
    return +(slot.dataset.h || 320);
  }
  function makeSlot(bi, k, a, estH, measuredH) {
    var d = el('div', 'slot');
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
  }
  function findAnchorBlockForComp(excludeSet) {
    var clear = scrollerTop() + barClearance(), ch = flow.children;
    var at = firstBlockAt(clear);
    if (at < 0) return null;
    for (var i = at; i < ch.length; i++) {
      if (!excludeSet.has(i)) return { node: ch[i], top: ch[i].getBoundingClientRect().top };
    }
    return null;
  }
  function applyMountedBatch(entries, preserveAnchor) {
    if (!entries.length) return false;
    var ch = flow.children, valid = [], idxSet = new Set();
    for (var i = 0; i < entries.length; i++) {
      var e = entries[i], curEl = ch[e.bi];
      if (!curEl || !isSlot(curEl)) continue;
      valid.push(e);
      idxSet.add(e.bi);
    }
    if (!valid.length) return false;
    var comp = preserveAnchor ? findAnchorBlockForComp(idxSet) : null;
    ST.bulk(function () {
      for (var j = 0; j < valid.length; j++) {
        var item = valid[j], old = flow.children[item.bi];
        if (!old || !isSlot(old)) continue;
        var parsed = ST.parse(item.html)[0];
        if (!parsed) continue;
        parsed.dataset.bi = String(item.bi);
        parsed.dataset.h = old.dataset.h || String(item.h || 320);
        parsed.dataset.bytes = String(item.html.length);
        if (toolsExpanded) {
          $$('details.tools', parsed).forEach(function (x) {
            if (ST.hydrate) ST.hydrate(x);
            x.open = true;
          });
        }
        ST.awaitImages(parsed);
        flow.replaceChild(parsed, old);
      }
    });
    if (comp && comp.node.isConnected) {
      var delta = comp.node.getBoundingClientRect().top - comp.top;
      if (Math.abs(delta) >= 1) ST.scrollByY(delta);
    }
    collectBlocks();
    syncProgress();
    return true;
  }
  function fetchChunkRange(start, end, preserveAnchor) {
    var url = '/api/chunk?page=' + encodeURIComponent(page) + '&start=' + start + '&end=' + end;
    var p = fetch(url).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (j) {
      var entries = [];
      for (var k = 0; k < (j.blocks || []).length; k++) {
        var bi = j.start + k, html = j.blocks[k], key = (j.keys && j.keys[k]) || '';
        var curEl = flow.children[bi];
        var rec = { html: html, bytes: html.length, k: key, a: (curEl && curEl.dataset.a) || '', h: +((curEl && curEl.dataset.h) || 320) };
        cachePut(bi, rec);
        entries.push({ bi: bi, html: html, h: rec.h });
      }
      applyMountedBatch(entries, preserveAnchor);
    }).catch(function () {}).finally(function () {
      for (var idx = start; idx < end; idx++) if (inflight.get(idx) === p) inflight.delete(idx);
    });
    for (var idx = start; idx < end; idx++) inflight.set(idx, p);
    return p;
  }
  function mountRange(start, end, opt) {
    opt = opt || {};
    if (!isChunked || !flow.children.length) return Promise.resolve();
    var ch = flow.children, n = ch.length;
    start = Math.max(0, Math.min(n, start));
    end = Math.max(start, Math.min(n, end));
    var cachedEntries = [], waitList = [], miss = [];
    for (var i = start; i < end; i++) {
      if (!isSlot(ch[i])) continue;
      var hit = blockCache.get(i);
      if (hit && hit.k === (ch[i].dataset.k || '')) {
        cachedEntries.push({ bi: i, html: hit.html, h: hit.h });
      } else if (inflight.has(i)) {
        var pr = inflight.get(i);
        if (waitList.indexOf(pr) < 0) waitList.push(pr);
      } else {
        miss.push(i);
      }
    }
    if (cachedEntries.length) applyMountedBatch(cachedEntries, !!opt.preserveAnchor);
    if (miss.length) {
      var runStart = miss[0], runPrev = miss[0];
      for (var m = 1; m <= miss.length; m++) {
        if (m < miss.length && miss[m] <= runPrev + 2 && miss[m] - runStart < 36) {
          runPrev = miss[m];
        } else {
          waitList.push(fetchChunkRange(runStart, runPrev + 1, !!opt.preserveAnchor));
          if (m < miss.length) runStart = runPrev = miss[m];
        }
      }
    }
    return waitList.length ? Promise.all(waitList) : Promise.resolve();
  }
  function fetchAnchorChunk(h) {
    var url = '/api/chunk?page=' + encodeURIComponent(page) + '&anchor=' + encodeURIComponent(h);
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (j) {
      if (j.bi < 0 || !(j.blocks && j.blocks.length)) return -1;
      var entries = [];
      for (var k = 0; k < j.blocks.length; k++) {
        var bi = j.start + k, html = j.blocks[k], key = (j.keys && j.keys[k]) || '';
        var curEl = flow.children[bi];
        var rec = { html: html, bytes: html.length, k: key, a: (curEl && curEl.dataset.a) || '', h: +((curEl && curEl.dataset.h) || 320) };
        cachePut(bi, rec);
        entries.push({ bi: bi, html: html, h: rec.h });
      }
      applyMountedBatch(entries, false);
      return j.bi;
    }).catch(function () { return -1; });
  }
  function evictFar(v0, v1, protectBi) {
    if (!isChunked) return;
    var ch = flow.children, n = ch.length;
    var mountedCount = 0, mountedBytes = 0, cands = [], center = (v0 + v1) * 0.5;
    for (var i = 0; i < n; i++) {
      var node = ch[i];
      if (isSlot(node)) continue;
      mountedCount++;
      var b = +(node.dataset.bytes || 40000);
      mountedBytes += b;
      if (i >= v0 - 5 && i <= v1 + 7) continue;
      if (protectBi != null && Math.abs(i - protectBi) <= 2) continue;
      if ($('details.tool[open], mark.cur', node)) continue;
      cands.push({ bi: i, node: node, bytes: b, dist: Math.abs(i - center) });
    }
    if (mountedCount <= MAX_MOUNTED && mountedBytes <= MAX_MOUNTED_BYTES) return;
    cands.sort(function (a, b) { return b.dist - a.dist; });
    var drop = [], dropSet = new Set();
    for (var c = 0; c < cands.length && (mountedCount > MAX_MOUNTED || mountedBytes > MAX_MOUNTED_BYTES); c++) {
      drop.push(cands[c]);
      dropSet.add(cands[c].bi);
      mountedCount--;
      mountedBytes -= cands[c].bytes;
    }
    if (!drop.length) return;
    var comp = findAnchorBlockForComp(dropSet);
    var measured = drop.map(function (d) { return Math.max(40, Math.round(d.node.getBoundingClientRect().height)); });
    ST.bulk(function () {
      for (var k = 0; k < drop.length; k++) {
        var d = drop[k], node = d.node;
        if (!node.isConnected || node.parentNode !== flow) continue;
        var slot = makeSlot(d.bi, node.dataset.k, node.dataset.a, +(node.dataset.h || 320), measured[k]);
        flow.replaceChild(slot, node);
      }
    });
    if (comp && comp.node.isConnected) {
      var delta = comp.node.getBoundingClientRect().top - comp.top;
      if (Math.abs(delta) >= 1) ST.scrollByY(delta);
    }
    collectBlocks();
    syncProgress();
  }
  function lastBlockAt(bottomEdge) {
    var ch = flow.children, lo = 0, hi = ch.length - 1, hit = -1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (ch[mid].getBoundingClientRect().top < bottomEdge) { hit = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    return hit;
  }
  function syncWindow(protectBi) {
    if (!isChunked || !flow.children.length || jumping) return;
    var topEdge = scrollerTop(), bottomEdge = topEdge + ST.viewHOf();
    var v0 = firstBlockAt(topEdge), v1 = lastBlockAt(bottomEdge);
    if (v0 < 0) v0 = 0;
    if (v1 < v0) v1 = v0;
    var m0 = Math.max(0, v0 - 2), m1 = Math.min(flow.children.length, v1 + 4);
    mountRange(m0, m1, { preserveAnchor: true }).then(function () {
      if (jumping) return;
      evictFar(v0, v1, protectBi);
      if (activeQ) highlightMounted(activeQ, null, true);
    });
  }
  var syncWindowLater = ST.debounce(function () { syncWindow(); }, 45);

  /* ================= 会话内搜索 ================= */

  var marks = [], cur = -1, findBar = null, activeQ = '', view = 'full', marksCapped = false;
  var chunkFindHits = [], chunkFindPos = -1, chunkFindCtrl = null, chunkFindSeq = 0;
  var MAX_MARKS = 2500;
  function clearMarks(keepBar) {
    var parents = new Set();
    for (var i = 0; i < marks.length; i++) {
      var m = marks[i], p = m.parentNode;
      if (!p) continue;
      p.replaceChild(document.createTextNode(m.textContent), m);
      parents.add(p);
    }
    parents.forEach(function (p) { p.normalize(); });
    marks = []; cur = -1; marksCapped = false;
    if (!keepBar && findBar) { findBar.remove(); findBar = null; }
  }
  function updateFindLabel() {
    if (!findBar) return;
    if (marks.length) {
      var suffix = isChunked && chunkFindHits.length > 1 ? ' · 共 ' + chunkFindHits.length + ' 轮命中' : '';
      findBar.firstChild.textContent = (cur + 1) + ' / ' + marks.length + (marksCapped ? '+' : '') + suffix;
    } else if (isChunked && chunkFindHits.length) {
      findBar.firstChild.textContent = '共 ' + chunkFindHits.length + ' 轮命中，按 Enter 跳转';
    } else {
      findBar.firstChild.textContent = '对话文字里没有找到（工具调用展开后才会被搜索）';
    }
  }
  function ensureFindBar() {
    if (findBar) return;
    findBar = el('div', 'find');
    findBar.appendChild(el('span'));
    var up = ibtn('up', '上一处（Shift+Enter）', 'sm'), down = ibtn('down', '下一处（Enter）', 'sm');
    up.onclick = function () { go(-1); };
    down.onclick = function () { go(1); };
    findBar.appendChild(up);
    findBar.appendChild(down);
    body.appendChild(findBar);
  }
  function jumpToChunkHit(pos, pickLast) {
    if (!chunkFindHits.length) return;
    chunkFindPos = (pos + chunkFindHits.length) % chunkFindHits.length;
    var bi = chunkFindHits[chunkFindPos];
    jumping = true;
    mountRange(Math.max(0, bi - 1), Math.min(flow.children.length, bi + 3), { preserveAnchor: false }).then(function () {
      jumping = false;
      var host = flow.children[bi];
      highlightMounted(activeQ, host, true);
      if (!marks.length) return;
      var idx = -1;
      if (host) {
        for (var k = 0; k < marks.length; k++) {
          if (host.contains(marks[k])) {
            idx = k;
            if (!pickLast) break;
          }
        }
      }
      if (idx < 0) idx = pickLast ? marks.length - 1 : 0;
      if (cur >= 0 && marks[cur]) marks[cur].classList.remove('cur');
      cur = idx;
      var m = marks[cur];
      m.classList.add('cur');
      ST.reveal(m);
      m.scrollIntoView({ block: 'center' });
      updateFindLabel();
      spy(false, true);
      evictFar(bi, bi, bi);
    });
  }
  function go(stepDir, quiet) {
    if (!marks.length) {
      if (isChunked && chunkFindHits.length) jumpToChunkHit(stepDir > 0 ? 0 : chunkFindHits.length - 1, stepDir < 0);
      return;
    }
    var next = cur + stepDir;
    if (isChunked && chunkFindHits.length > 1 && (next >= marks.length || next < 0)) {
      var curBlk = cur >= 0 && marks[cur] ? marks[cur].closest('#flow > *') : null;
      var curBi = curBlk ? [].indexOf.call(flow.children, curBlk) : -1;
      var p = chunkFindHits.indexOf(curBi);
      if (p < 0) p = chunkFindPos >= 0 ? chunkFindPos : 0;
      jumpToChunkHit(p + (stepDir > 0 ? 1 : -1), stepDir < 0);
      return;
    }
    if (cur >= 0 && marks[cur]) marks[cur].classList.remove('cur');
    cur = (next + marks.length) % marks.length;
    var m = marks[cur];
    m.classList.add('cur');
    if (!quiet) {
      ST.reveal(m);
      m.scrollIntoView({ block: 'center' });
    }
    updateFindLabel();
  }
  function escRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  function markRegex(scope, re) {
    var walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT), nodes = [], n;
    while ((n = walker.nextNode())) {
      if (n.parentNode.tagName !== 'MARK') {
        re.lastIndex = 0;
        if (re.test(n.nodeValue)) nodes.push(n);
      }
    }
    for (var ni = 0; ni < nodes.length && !marksCapped; ni++) {
      var node = nodes[ni], text = node.nodeValue, frag = document.createDocumentFragment(), last = 0, m;
      re.lastIndex = 0;
      while ((m = re.exec(text)) && m[0].length) {
        if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
        var mk = el('mark', null, m[0]);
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
  }
  function highlightMounted(q, near, quiet) {
    var keep = quiet ? cur : -1;
    clearMarks(true);
    var words = ST.terms(q);
    if (!words.length) {
      if (findBar) { findBar.remove(); findBar = null; }
      return;
    }
    var uniq = words.slice().sort(function (a, b) { return b.length - a.length; }).filter(function (w, i, arr) { return i === 0 || w !== arr[i - 1]; });
    var re = new RegExp(uniq.map(escRe).join('|'), 'gi');
    var scopes = $$('main .msg .body, main .step > .body, main .sent, main details.fold > .body, main details.tool[open] > .tc');
    for (var si = 0; si < scopes.length && !marksCapped; si++) {
      var scope = scopes[si];
      if (view !== 'full' && scope.closest(view === 'result'
        ? 'details.steps, .step, details.tools, details.think, details.sys'
        : 'details.tools, details.think, details.sys')) continue;
      re.lastIndex = 0;
      if (!re.test(scope.textContent)) continue;
      markRegex(scope, re);
    }
    ensureFindBar();
    var navBtns = $$('button', findBar);
    var hasAny = marks.length > 0 || (isChunked && chunkFindHits.length > 0);
    navBtns.forEach(function (b) { b.hidden = !hasAny; });
    if (!marks.length) {
      updateFindLabel();
      return;
    }
    var start = 0;
    if (keep >= 0) start = Math.min(keep, marks.length - 1);
    else if (near) for (var k = 0; k < marks.length; k++) if (near.contains(marks[k])) { start = k; break; }
    cur = start - 1;
    go(1, quiet);
  }
  function highlight(q, near, quiet) {
    activeQ = q;
    chunkFindHits = [];
    chunkFindPos = -1;
    if (chunkFindCtrl) { chunkFindCtrl.abort(); chunkFindCtrl = null; }
    var words = ST.terms(q);
    if (!words.length) { clearMarks(false); return; }
    highlightMounted(q, near, quiet);
    if (!isChunked) return;
    var seq = ++chunkFindSeq;
    var opt = {};
    if (window.AbortController) { chunkFindCtrl = new AbortController(); opt.signal = chunkFindCtrl.signal; }
    fetch('/api/find?page=' + encodeURIComponent(page) + '&q=' + encodeURIComponent(q) + '&view=' + encodeURIComponent(view), opt)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (!j || seq !== chunkFindSeq || activeQ !== q) return;
        chunkFindHits = j.blocks || [];
        var navBtns = findBar ? $$('button', findBar) : [];
        var hasAny = marks.length > 0 || chunkFindHits.length > 0;
        navBtns.forEach(function (b) { b.hidden = !hasAny; });
        updateFindLabel();
        if (!marks.length && chunkFindHits.length && !quiet && !jumping) {
          var v0 = Math.max(0, firstBlockAt(scrollerTop()));
          var pick = 0;
          for (var i = 0; i < chunkFindHits.length; i++) if (chunkFindHits[i] >= v0) { pick = i; break; }
          jumpToChunkHit(pick, false);
        }
      }).catch(function () {});
  }
  ST.onToolLoaded = function (d) { if (activeQ) highlightMounted(activeQ, d, false); };

  /* ================= 视图与滚动 ================= */

  var VIEWS = ['full', 'chat', 'result'];
  var views = $$('#view button');
  function setView(v, keep) {
    if (VIEWS.indexOf(v) < 0) v = 'full';
    view = v;
    views.forEach(function (b) { b.classList.toggle('on', b.dataset.v === v); });
    body.classList.toggle('chat', v === 'chat');
    body.classList.toggle('result', v === 'result');
    if (isChunked) {
      $$('#flow > .slot').forEach(function (slot) {
        slot.style.minHeight = defaultSlotHeight(slot, v) + 'px';
      });
    }
    if (keep) {
      ST.store('view', v);
      if (activeQ) highlight(activeQ, null, true);
    }
  }
  function switchView(v) {
    if (VIEWS.indexOf(v) < 0) v = 'full';
    if (v === view) return;
    keepPlace(function () { setView(v, true); });
    if (isChunked) syncWindow();
  }
  views.forEach(function (b) { b.onclick = function () { switchView(b.dataset.v); }; });

  var progEl = $('.progress'), floats = el('div', 'floats');
  var totop = ibtn('up', '回到开头'), toend = ibtn('down', '滑到底部');
  totop.dataset.act = 'top';
  toend.dataset.act = 'end';
  floats.appendChild(totop);
  floats.appendChild(toend);
  body.appendChild(floats);

  var scrollAnim = 0;
  function stopSmoothScroll() { if (scrollAnim) { cancelAnimationFrame(scrollAnim); scrollAnim = 0; } }
  function barClearance() { var b = $('.bar'); return (b ? b.offsetHeight : 56) + 20; }
  function smoothScrollTo(destY, animate, onDone) {
    stopSmoothScroll();
    var maxY = Math.max(0, ST.scrollHOf() - ST.viewHOf());
    var targetY = Math.max(0, Math.min(maxY, destY));
    var startY = ST.scrollYOf(), diff = targetY - startY, dist = Math.abs(diff);
    if (!animate || ST.reducedMotion() || dist < 4) {
      ST.scrollToY(targetY);
      syncProgress();
      if (onDone) onDone();
      return;
    }
    var dur = Math.min(380, Math.max(200, 160 + Math.sqrt(dist) * 2.0)), t0 = performance.now();
    function frame(now) {
      var p = Math.min(1, (now - t0) / dur);
      ST.scrollToY(startY + diff * (1 - Math.pow(1 - p, 3)));
      syncProgress();
      if (p < 1) scrollAnim = requestAnimationFrame(frame);
      else { scrollAnim = 0; if (onDone) onDone(); }
    }
    scrollAnim = requestAnimationFrame(frame);
  }
  function alignNode(node, animate, onDone) {
    var clear = barClearance(), baseTop = scrollerTop();
    var diff = (node.getBoundingClientRect().top - baseTop) - clear;
    var destY = ST.scrollYOf() + diff;
    var doAnim = !!animate && Math.abs(diff) <= ST.viewHOf() * 2.2;
    smoothScrollTo(destY, doAnim, function () {
      requestAnimationFrame(function () {
        if (!node.isConnected) return;
        var err = (node.getBoundingClientRect().top - scrollerTop()) - barClearance();
        if (Math.abs(err) > 2) ST.scrollByY(err);
        syncProgress();
        if (onDone) onDone();
      });
    });
  }
  if (ST.mainEl) {
    ST.mainEl.addEventListener('wheel', stopSmoothScroll, { passive: true });
    ST.mainEl.addEventListener('touchstart', stopSmoothScroll, { passive: true });
    ST.mainEl.addEventListener('pointerdown', function (e) { if (e.target === ST.mainEl) stopSmoothScroll(); });
  }
  window.addEventListener('wheel', stopSmoothScroll, { passive: true });
  window.addEventListener('touchstart', stopSmoothScroll, { passive: true });

  var progRaf = 0;
  function syncProgress() {
    var y = ST.scrollYOf(), vh = ST.viewHOf(), sh = ST.scrollHOf(), max = Math.max(0, sh - vh);
    if (progEl) progEl.style.transform = 'scaleX(' + (max > 0 ? Math.min(1, Math.max(0, y / max)) : 0) + ')';
    totop.classList.toggle('on', y > 120);
    toend.classList.toggle('on', sh - (y + vh) > 120);
  }
  function syncProgressSoon() {
    if (progRaf) return;
    progRaf = requestAnimationFrame(function () { progRaf = 0; syncProgress(); });
  }

  function firstBlockAt(clear) {
    var ch = flow.children, lo = 0, hi = ch.length - 1, hit = -1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (ch[mid].getBoundingClientRect().bottom > clear) { hit = mid; hi = mid - 1; }
      else lo = mid + 1;
    }
    return hit;
  }
  function keepPlace(fn) {
    stopSmoothScroll();
    var clear = scrollerTop() + barClearance(), at = firstBlockAt(clear);
    var blk = at >= 0 ? flow.children[at] : null, ref = blk, childIdx = -1, top = 0;
    if (blk) {
      if (blk.classList.contains('turn')) {
        for (var i = 0; i < blk.children.length; i++) {
          var cr = blk.children[i].getBoundingClientRect();
          if (cr.height > 0 && cr.bottom > clear) { ref = blk.children[i]; childIdx = i; top = cr.top; break; }
        }
      }
      if (ref === blk) top = blk.getBoundingClientRect().top;
    }
    fn();
    if (!blk) { syncProgress(); return; }
    if (!blk.isConnected) {
      blk = flow.children[at];
      ref = blk && childIdx >= 0 && blk.children[childIdx] ? blk.children[childIdx] : blk;
    }
    if (ref) {
      var nr = ref.getBoundingClientRect();
      if (nr.height > 0 || nr.width > 0) {
        ST.scrollByY(nr.top - top);
      } else if (blk) {
        var fb = null;
        for (var j = Math.max(0, childIdx); j < blk.children.length; j++) {
          if (blk.children[j].getBoundingClientRect().height > 0) { fb = blk.children[j]; break; }
        }
        if (!fb) {
          for (var k = childIdx - 1; k >= 0; k--) {
            if (blk.children[k].getBoundingClientRect().height > 0) { fb = blk.children[k]; break; }
          }
        }
        ST.scrollByY((fb || blk).getBoundingClientRect().top - clear);
      }
    }
    syncProgress();
  }

  /* ================= 左侧提问目录与阅读位置记忆 ================= */

  var navEl = $('.layout > nav'), tocEl = $('nav .toc'), sortBtn = $('.toc-sort');
  var rawToc = tocEl ? tocEl.innerHTML : '', tocSort = ST.store('toc-sort') === 'desc' ? 'desc' : 'asc';

  function buildDescToc(html) {
    var nodes = ST.parse(html), groups = [], curDay = null, curGroup = null;
    nodes.forEach(function (n) {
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
    });
    var frag = document.createDocumentFragment();
    groups.reverse().forEach(function (g) {
      if (g.fk) {
        frag.appendChild(g.fk);
      } else if (g.items.length) {
        if (g.day) frag.appendChild(g.day);
        g.items.reverse().forEach(function (a) { frag.appendChild(a); });
      }
    });
    return frag;
  }
  function renderToc() {
    if (!tocEl) return;
    if (tocSort === 'desc') {
      tocEl.textContent = '';
      tocEl.appendChild(buildDescToc(rawToc));
    } else {
      tocEl.innerHTML = rawToc;
    }
    if (sortBtn) {
      var lbl = $('span', sortBtn);
      if (lbl) lbl.textContent = tocSort === 'desc' ? '倒序' : '正序';
      sortBtn.classList.toggle('desc', tocSort === 'desc');
      sortBtn.title = tocSort === 'desc' ? '当前倒序（最新提问在上），点击切为正序' : '当前正序（最早提问在上），点击切为倒序';
    }
  }
  function scrollTocTo(a) {
    if (!tocEl || !a) return;
    var tr = tocEl.getBoundingClientRect(), ar = a.getBoundingClientRect();
    if (ar.top < tr.top + 28) tocEl.scrollTop += ar.top - (tr.top + 28);
    else if (ar.bottom > tr.bottom - 28) tocEl.scrollTop += ar.bottom - (tr.bottom - 28);
  }

  ST.actions.info = function () { ST.openInfo(page); };
  ST.actions.top = function () {
    if (isChunked) {
      var seq = ++jumpSeq;
      jumping = true;
      mountRange(0, Math.min(flow.children.length, 6), { preserveAnchor: false }).then(function () {
        if (seq !== jumpSeq) return;
        jumping = false;
        smoothScrollTo(0, false, function () { spy(false, true); evictFar(0, 5); });
      });
      return;
    }
    smoothScrollTo(0, true);
  };
  ST.actions.end = function () {
    if (isChunked) {
      var seq = ++jumpSeq, n = flow.children.length;
      jumping = true;
      mountRange(Math.max(0, n - 6), n, { preserveAnchor: false }).then(function () {
        if (seq !== jumpSeq) return;
        jumping = false;
        smoothScrollTo(ST.scrollHOf(), false, function () {
          requestAnimationFrame(function () {
            ST.scrollToY(ST.scrollHOf());
            spy(false, true);
            evictFar(Math.max(0, n - 6), n - 1);
          });
        });
      });
      return;
    }
    smoothScrollTo(ST.scrollHOf(), true);
  };
  ST.actions.tocsort = function () {
    tocSort = tocSort === 'desc' ? 'asc' : 'desc';
    ST.store('toc-sort', tocSort);
    renderToc();
    collect();
    spy(false, false);
    if (tocEl) tocEl.scrollTop = 0;
  };
  ST.actions.tools = function (b) {
    var all = $$('details.tools'), open = isChunked ? !toolsExpanded : !all.some(function (x) { return x.open; });
    toolsExpanded = open;
    if (open && view !== 'full') setView('full', true);
    ST.bulk(function () {
      if (open) $$('details.steps').forEach(function (d) { d.open = true; });
      all.forEach(function (x) {
        if (open && ST.hydrate) ST.hydrate(x);
        x.open = open;
      });
    });
    b.firstChild.textContent = open ? '收起全部工具调用' : '展开全部工具调用';
    b.closest('details').open = false;
    syncProgress();
  };
  ST.actions.fold = function (b) {
    var d = b.closest('details.steps');
    ST.bulk(function () { d.open = false; });
    d.scrollIntoView({ block: 'center' });
    syncProgress();
  };

  var promptBlocks = [], links = {}, active = null, pinnedId = '', pinnedUntil = 0;
  function setActiveLink(a, syncToc) {
    if (a === active) return;
    if (active) active.classList.remove('on');
    active = a || null;
    if (a) {
      a.classList.add('on');
      if (syncToc && (!navEl || !navEl.matches(':hover'))) scrollTocTo(a);
    }
  }
  function pinTarget(id) {
    pinnedId = id || '';
    pinnedUntil = Date.now() + 500;
    if (id && links[id]) setActiveLink(links[id], true);
  }
  function collectBlocks() {
    // 始终只取 #flow 顶层带 data-a 的块（兼容已挂载的 .turn 与未挂载的 .slot），保证坐标严格单调递增
    promptBlocks = $$('#flow > [data-a]');
    if (!promptBlocks.length) promptBlocks = $$('#flow > .turn > .msg.user[id]');
  }
  function collect() {
    collectBlocks();
    links = {};
    $$('nav .toc a').forEach(function (a) { links[a.getAttribute('href').slice(1)] = a; });
    if (active && active.isConnected) active.classList.remove('on');
    active = $('nav .toc a.on') || null;
  }
  function promptIdOf(node) { return node ? (node.dataset.a || node.id || '') : ''; }
  function current() {
    if (!promptBlocks.length) return null;
    var baseTop = scrollerTop(), vh = ST.viewHOf(), lastBlk = promptBlocks[promptBlocks.length - 1];
    if (ST.scrollYOf() > 40 && ST.scrollYOf() + vh >= ST.scrollHOf() - 16 && lastBlk.getBoundingClientRect().top < baseTop + vh) {
      return lastBlk;
    }
    var line = baseTop + barClearance() + 40;
    var lo = 0, hi = promptBlocks.length - 1, best = null;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (promptBlocks[mid].getBoundingClientRect().top <= line) { best = promptBlocks[mid]; lo = mid + 1; }
      else hi = mid - 1;
    }
    return best || promptBlocks[0];
  }
  function atEnd() { return ST.viewHOf() + ST.scrollYOf() >= ST.scrollHOf() - 200; }

  function spy(moved, syncToc) {
    syncProgress();
    if (pill && atEnd()) pill.classList.remove('on');
    if (pinnedId && Date.now() < pinnedUntil && links[pinnedId]) {
      setActiveLink(links[pinnedId], false);
      return;
    }
    pinnedId = '';
    var best = current(), a = best && links[promptIdOf(best)];
    setActiveLink(a, moved || syncToc);
  }
  function savePos() {
    var sy = Math.round(ST.scrollYOf());
    if (sy < 80) { ST.store(posKey, null); return; }
    var clear = scrollerTop() + barClearance(), at = firstBlockAt(clear), anchor = null, anchorTop = 0, anchorId = '';
    for (var idx = at; idx >= 0 && idx < flow.children.length && !anchorId; idx++) {
      var blk = flow.children[idx];
      if (isSlot(blk)) {
        if (blk.dataset.a) { anchorId = blk.dataset.a; anchorTop = blk.getBoundingClientRect().top; break; }
        continue;
      }
      var candidates = blk.id ? [blk] : [];
      candidates = candidates.concat($$('.msg[id], .step[id], .sent[id], details.fold[id], .line[id], details.tools[open] details.tool[id]', blk));
      for (var i = 0; i < candidates.length; i++) {
        var r = candidates[i].getBoundingClientRect();
        if (r.height > 0 && r.bottom > clear) { anchor = candidates[i]; anchorId = anchor.id; anchorTop = r.top; break; }
      }
      if (!anchorId && blk.dataset.a) { anchorId = blk.dataset.a; anchorTop = blk.getBoundingClientRect().top; }
    }
    ST.store(posKey, JSON.stringify(anchorId ? { id: anchorId, y: Math.round(anchorTop), sy: sy } : { id: '', y: 0, sy: sy }));
  }
  function applyRestoredAnchor(anchor, rec) {
    if (!anchor.offsetHeight) ST.bulk(function () { ST.reveal(anchor); });
    if (!anchor.offsetHeight) {
      var host = anchor.closest('.turn');
      anchor = (host && ($('.msg.asst', host) || $('.msg.user', host))) || null;
      rec.y = scrollerTop() + barClearance();
    }
    if (anchor && anchor.offsetHeight) {
      ST.scrollByY(anchor.getBoundingClientRect().top - rec.y);
      requestAnimationFrame(function () {
        if (!userMoved && anchor.isConnected && anchor.offsetHeight) {
          ST.scrollByY(anchor.getBoundingClientRect().top - rec.y);
          spy(false, true);
        }
      });
      return true;
    }
    return false;
  }
  function restorePos() {
    var raw = ST.store(posKey);
    if (!raw) return false;
    var rec = null;
    if (raw.charAt(0) === '{') {
      try { rec = JSON.parse(raw); } catch (e) { return false; }
    } else {
      rec = { id: raw, y: 76, sy: 0 };
    }
    if (!rec) return false;
    var anchor = rec.id ? findAnchorTarget(rec.id) : null;
    if (anchor && applyRestoredAnchor(anchor, rec)) return true;
    if (isChunked && rec.id) {
      var slot = $('#flow > .slot[data-a="' + rec.id.replace(/["\\]/g, '') + '"]');
      var seq = ++jumpSeq;
      jumping = true;
      var req = slot
        ? mountRange(Math.max(0, +slot.dataset.bi - 2), Math.min(flow.children.length, +slot.dataset.bi + 5), { preserveAnchor: false })
        : fetchAnchorChunk(rec.id);
      req.then(function () {
        if (seq !== jumpSeq) return;
        jumping = false;
        var t = findAnchorTarget(rec.id);
        if (t) {
          applyRestoredAnchor(t, rec);
          var blk = t.closest('#flow > *');
          var bi = blk ? [].indexOf.call(flow.children, blk) : -1;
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
  }

  function step(dir) {
    if (!promptBlocks.length) return;
    var clear = scrollerTop() + barClearance() + 10, idx = -1, lo = 0, hi = promptBlocks.length - 1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (promptBlocks[mid].getBoundingClientRect().top <= clear) { idx = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    var nextIdx = dir > 0 ? idx + 1 : (idx >= 0 && promptBlocks[idx].getBoundingClientRect().top < clear - 28 ? idx : idx - 1);
    var next = promptBlocks[Math.max(0, Math.min(promptBlocks.length - 1, nextIdx))];
    if (!next) return;
    var aid = promptIdOf(next);
    if (aid && isSlot(next)) {
      if (location.hash !== '#' + aid) history.replaceState(null, '', '#' + aid);
      jump(true);
    } else {
      if (aid) pinTarget(aid);
      alignNode(next, true, function () { if (isChunked) syncWindow(); });
    }
  }
  function turnInView() {
    var y = scrollerTop() + barClearance() + 40, at = firstBlockAt(y);
    if (at < 0) return null;
    var blk = flow.children[at];
    return blk.classList.contains('turn') && blk.getBoundingClientRect().top <= y ? blk : null;
  }
  function findAnchorTarget(h) {
    if (!h) return null;
    var t = document.getElementById(h);
    var isR = h.slice(0, 2) === 'r-', ru = isR ? h.slice(2).replace(/[^\w]/g, '') : '';
    if (!t && isR && ru) t = $('[data-r="' + ru + '"]');
    if (t) return t;
    // 目标可能在折叠工具组/压缩摘要/系统通知的惰性 <template class="lazy-b"> 内：精准定位并仅水合该块
    var tpls = $$('template.lazy-b', flow);
    var sel = isR && ru ? '[data-r="' + ru + '"]' : '[id="' + h.replace(/["\\]/g, '') + '"]';
    for (var i = 0; i < tpls.length; i++) {
      var c = tpls[i].content;
      var found = (!isR && c.getElementById) ? c.getElementById(h) : c.querySelector(sel);
      if (found) {
        if (ST.hydrate) ST.hydrate(tpls[i].parentNode);
        return document.getElementById(h) || (isR && ru ? $('[data-r="' + ru + '"]') : null);
      }
    }
    return null;
  }
  function finishJump(t, h, animate, protectBi) {
    ST.bulk(function () {
      if (ST.hydrate) ST.hydrate(t);
      ST.reveal(t);
    });
    if (!t.offsetHeight && view !== 'full') {
      if (view === 'result' && t.closest('.step')) setView('chat', false);
      else setView('full', false);
    }
    var host = t.closest('#flow > [data-a]');
    var pid = (host && host.dataset.a) || (links[h] ? h : '');
    if (pid) pinTarget(pid);
    if (activeQ) highlightMounted(activeQ, t, true);
    alignNode(t, animate, function () {
      if (isChunked && protectBi != null && protectBi >= 0) evictFar(protectBi, protectBi, protectBi);
      else if (isChunked) syncWindow();
    });
    $$('.flash').forEach(function (x) { x.classList.remove('flash'); });
    void t.offsetWidth;
    t.classList.add('flash');
    return t;
  }
  function jump(animate) {
    var h = decodeURIComponent(location.hash.slice(1));
    if (!h) return null;
    var seq = ++jumpSeq;
    if (links[h]) pinTarget(h);
    var t = findAnchorTarget(h);
    if (t) {
      var blk = t.closest('#flow > *');
      var bi = blk ? [].indexOf.call(flow.children, blk) : -1;
      return finishJump(t, h, !!animate, bi);
    }
    if (!isChunked) return null;
    jumping = true;
    var slot = $('#flow > .slot[data-a="' + h.replace(/["\\]/g, '') + '"]');
    var req;
    if (slot) {
      var sbi = +slot.dataset.bi;
      req = mountRange(Math.max(0, sbi - 2), Math.min(flow.children.length, sbi + 5), { preserveAnchor: false })
        .then(function () { return sbi; });
    } else {
      req = fetchAnchorChunk(h);
    }
    req.then(function (bi) {
      if (seq !== jumpSeq) return;
      jumping = false;
      var target = findAnchorTarget(h);
      if (target) finishJump(target, h, false, bi);
    });
    return slot || true;
  }

  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest('a[href^="#"]');
    if (!a || a.closest('.agent-drawer')) return;
    var href = a.getAttribute('href');
    if (!href || href === '#') return;
    var h = decodeURIComponent(href.slice(1));
    if (!isChunked && !findAnchorTarget(h)) return;
    e.preventDefault();
    if (location.hash !== href) history.pushState(null, '', href);
    jump(true);
  });

  /* ================= 增量更新 ================= */

  var pill = null;
  function showPill() {
    if (!pill) {
      pill = el('button', 'newpill');
      pill.type = 'button';
      pill.appendChild(el('span', null, '有新内容'));
      pill.appendChild(ST.icon('down'));
      pill.onclick = function () { pill.classList.remove('on'); ST.actions.end(); };
      body.appendChild(pill);
    }
    requestAnimationFrame(function () { pill.classList.add('on'); });
  }
  function keepOpen(o, n) {
    if (isSlot(o) || isSlot(n)) return;
    var os = $('details.steps', o), ns = $('details.steps', n);
    if (os && ns) ns.open = os.open;
    $$('details.tools[open] > details.tool:first-of-type, details.tool[open]', o).forEach(function (t) {
      if (!t.dataset.u) return;
      var sel = 'details.tool[data-u="' + t.dataset.u.replace(/"/g, '') + '"]';
      var m = $(sel, n);
      if (!m) {
        $$('details.tools > template.lazy-b', n).some(function (tpl) {
          if (tpl.content.querySelector(sel)) {
            if (ST.hydrate) ST.hydrate(tpl.parentNode);
            m = $(sel, n);
            return !!m;
          }
          return false;
        });
      }
      if (!m) return;
      m.parentNode.open = true;
      if (t.open) m.open = true;
    });
    var thinks = $$('details.think', o), nthinks = $$('details.think', n);
    thinks.forEach(function (t, i) { if (nthinks[i]) nthinks[i].open = t.open; });
  }
  function countTurns(nodes) {
    var n = 0;
    for (var i = 0; i < nodes.length; i++) if (nodes[i].classList.contains('turn') || (isSlot(nodes[i]) && nodes[i].dataset.a)) n++;
    return n;
  }
  function apply(j, manual) {
    var olds = [].slice.call(flow.children);
    if (j.sig === body.dataset.sig && j.start === olds.length && !j.blocks.length) return { changed: false };
    blockCache.forEach(function (_, k) { if (k >= j.start) blockCache.delete(k); });
    var news = ST.parse(j.blocks.join('\n')), end = atEnd();
    var removedTurns = countTurns(olds.slice(j.start)), addedTurns = countTurns(news);
    keepPlace(function () {
      var head = $('main .head'), filesOpen = !!$('.files[open]', head), nhead = ST.parse(j.head)[0];
      head.replaceWith(nhead);
      if (filesOpen && $('.files', nhead)) $('.files', nhead).open = true;
      news.forEach(function (n, k) {
        var o = olds[j.start + k];
        n.dataset.bi = String(j.start + k);
        n.dataset.bytes = String((j.blocks[k] || '').length);
        if (o) keepOpen(o, n); else n.classList.add('new');
      });
      ST.bulk(function () {
        for (var i = j.start; i < olds.length; i++) olds[i].remove();
        var frag = document.createDocumentFragment();
        for (var k = 0; k < news.length; k++) {
          ST.awaitImages(news[k]);
          frag.appendChild(news[k]);
        }
        flow.appendChild(frag);
      });
    });
    if (tocEl && j.toc !== rawToc) {
      var tst = tocEl.scrollTop;
      rawToc = j.toc;
      renderToc();
      tocEl.scrollTop = tst;
    }
    if ($('#info') && j.info) $('#info').textContent = JSON.stringify(j.info);
    body.dataset.sig = j.sig;
    document.title = j.title;
    collect();
    spy(false, false);
    if (activeQ) highlight(activeQ, null, true);
    if (end) ST.scrollToY(ST.scrollHOf());
    else if (!manual && news.length) showPill();
    syncProgress();
    if (isChunked) syncWindowLater();
    var more = addedTurns - removedTurns;
    return { changed: true, text: more > 0 ? '已更新 · 新增 ' + more + ' 轮对话' : '已更新到最新内容',
      action: end ? null : { action: '跳到最新', run: ST.actions.end } };
  }
  ST.actions.reload = function () {
    var u = new URL(location.href);
    u.searchParams.set('fresh', '1');
    location.href = u.toString();
  };
  ST.setPull(function (fresh) {
    return fetch('/api/blocks' + (fresh ? '?fresh=1' : ''), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ page: page, keys: [].map.call(flow.children, function (n) { return n.dataset.k || ''; }) })
    }).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (j) { return apply(j, fresh); });
  });

  ST.keys = [['J  K', '下一条 / 上一条你的提问'], ['1  2  3', '完整 / 对话 / 结果视图'],
    ['E', '折起或展开当前这一轮的过程'], ['I', '会话详情'], ['Enter  Shift+Enter', '搜索时跳到下一处 / 上一处'],
    ['←  →', '放大图片时切换上一张 / 下一张']];

  var ready = false, userMoved = false;
  var savePosLater = ST.debounce(savePos, 140), spyLater = ST.debounce(function () { spy(true); }, 45);
  setView(ST.store('view') || 'full', false);
  renderToc();
  collect();

  var fq = $('#fq'), target = jump(false), q0 = '';
  if (fq) {
    q0 = new URLSearchParams(location.search).get('q') || '';
    if (q0) { fq.value = q0; highlight(q0, target && target.nodeType ? target : null); }
    fq.oninput = ST.debounce(function () { highlight(fq.value.trim(), null); }, 250);
    fq.onkeydown = function (e) {
      if (e.key === 'Enter') go(e.shiftKey ? -1 : 1);
      if (e.key === 'Escape') { fq.value = ''; highlight('', null); fq.blur(); }
    };
  }
  window.addEventListener('hashchange', function () { jump(true); });

  var restored = !target && !q0 && restorePos();
  spy(false, restored || !!target);
  requestAnimationFrame(function () {
    ready = true;
    syncProgress();
    if (isChunked && !jumping) syncWindow();
  });

  ST.onMainScroll(function () {
    syncProgressSoon();
    if (!ready) return;
    userMoved = true;
    if (pinnedId && Date.now() >= pinnedUntil) pinnedId = '';
    spyLater();
    savePosLater();
    if (isChunked) syncWindowLater();
  });
  window.addEventListener('resize', ST.debounce(function () { syncProgress(); if (isChunked) syncWindow(); }, 120));
  window.addEventListener('pagehide', function () { if (userMoved) savePos(); });
  document.addEventListener('visibilitychange', function () { if (document.hidden && userMoved) savePos(); });

  document.addEventListener('keydown', function (e) {
    if (ST.hasModal() || ST.typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
    var k = e.key;
    if (k === 'j') step(1);
    else if (k === 'k') step(-1);
    else if (k === '/' && fq) { e.preventDefault(); fq.focus(); fq.select(); }
    else if (k === 'i' && $('#info')) ST.openInfo(page);
    else if (k >= '1' && k <= '3') switchView(VIEWS[k - 1]);
    else if (k === 'e' && view !== 'result') {
      var t = turnInView(), d = t && $('details.steps', t);
      if (d) keepPlace(function () { ST.bulk(function () { d.open = !d.open; }); });
    }
  });
})();
