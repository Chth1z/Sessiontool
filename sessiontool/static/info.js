// 会话详情抽屉、工具调用按需加载、折叠块按需高度过渡与代码块复制按钮（列表页与会话页共用）
(() => {
  'use strict';
  const ST = window.ST;
  const { $, $$, el, ibtn } = ST;

  const PERMISSION = {
    default: '每次询问', normal: '每次询问', acceptEdits: '自动接受编辑', plan: '计划模式', auto: '自动判断',
    bypassPermissions: '跳过权限确认', dontAsk: '静默拒绝',
    never: '从不询问', 'on-request': '需要时询问', 'on-failure': '失败时询问', untrusted: '不受信任的命令要询问',
    granular: '细粒度审批', suggest: '建议模式', 'auto-edit': '自动接受编辑', 'full-auto': '全自动',
    'read-only': '只读', 'workspace-write': '工作区可写', 'danger-full-access': '完全访问',
  };
  const STATUS = { completed: '已完成', review_ready: '等你过目', blocked: '受阻', in_progress: '进行中', needs_input: '等你处理', failed: '失败' };
  const ORIGIN = {
    codex_exec: '命令行（codex exec）', exec: '命令行（codex exec）', 'codex-tui': '终端界面', codex_cli_rs: '命令行',
    'Codex Desktop': 'Codex 桌面应用', vscode: 'VS Code 扩展', codex_vscode: 'VS Code 扩展', subagent: '子代理',
    cli: '命令行（Claude Code）', 'sdk-cli': '命令行（SDK）', 'claude-vscode': 'VS Code 扩展',
    'claude-desktop': 'Claude 桌面应用', 'claude-desktop-3p': 'Claude 桌面应用', 'local-agent': 'Claude 桌面应用', local_agent: 'Claude 桌面应用',
    antigravity: 'Antigravity 应用', 'antigravity-cli': '命令行（Antigravity CLI）',
  };

  const subagentMeta = ag => [ag.model, ST.agentState(ag.state)].filter(Boolean).join(' · ');

  const usageSection = (b, u, agents) => {
    let s = ST.section(b, '费用与用量');
    const hero = el('div', 'hero');
    hero.append(
      el('b', null, ST.cost(u)),
      el('span', null, `按 API 价格估算 · ${u.n} 次回复${agents ? `（含 ${agents} 个子代理的）` : ''}`),
    );
    s.appendChild(hero);
    ST.costBar(s, u.parts);
    ST.tiles(s, [
      ['缓存命中率', ST.pct(u.rate)], ['输出', u.output], ['未缓存的输入', u.input], ['读缓存', u.cache_read],
      ['写缓存', u.cache_write], ['其中思考', u.thinking, 1], ['网页搜索', u.web, 1],
    ]);
    s.appendChild(el('small', 'hint',
      '订阅不按 token 计费，这是同样的用量按 API 计价的金额。缓存命中率是读缓存占全部输入的比例。'
      + (u.unpriced ? ` ${ST.unpricedNote(u)}。` : '')));
    if (u.models.length) {
      s = ST.section(b, '按模型');
      s.appendChild(ST.grid(
        ['模型', '回复', '输出', '命中率', '费用'],
        u.models.map(m => [m.name || '未记录模型', m.n, ST.compact(m.output), ST.pct(m.rate, 0), m.priced ? ST.money(m.cost) : '—']),
        { share: u.models.map(m => (u.cost ? m.cost / u.cost : 0)) },
      ));
    }
    if (u.efforts.length) {
      s = ST.section(b, '按推理强度');
      s.appendChild(ST.grid(
        ['推理强度', '回复', '输出', '费用'],
        u.efforts.map(e => [ST.effortLabel(e.effort), e.n, ST.compact(e.output), ST.cost(e)]),
        { share: u.efforts.map(e => (u.cost ? e.cost / u.cost : 0)) },
      ));
    }
  };

  const fillInfo = (b, d) => {
    const p = ST.SRC[d.src] || ST.SRC.claude;
    const isSession = ST.body.classList.contains('session');
    const t = el('div', 'dtitle'), tags = el('div', 'dtags');
    tags.appendChild(el('span', 'badge', d.proj));
    if (d.account) tags.appendChild(ST.acctChip(d.account));
    tags.appendChild(el('span', 'badge ' + p.badge, p.name));
    if (d.is_agent) tags.appendChild(el('span', 'badge', '子代理'));
    const stLbl = ST.agentState(d.agent_state);
    if (stLbl) tags.appendChild(el('span', 'badge', stLbl));
    if (d.parent) tags.appendChild(el('span', 'badge', '复刻'));
    if (d.archived) tags.appendChild(el('span', 'badge', '已归档'));
    if (d.orphan && !d.is_agent) tags.appendChild(el('span', 'badge', '不在应用列表中'));
    t.append(el('strong', null, d.title), tags);
    b.appendChild(t);

    if (d.status) {
      const sb = el('div', 'statusbox');
      sb.appendChild(el('b', null, '应用记下的最近状态：' + (STATUS[d.status.status_category] || d.status.status_category || '')));
      if (d.status.status_detail) sb.appendChild(el('p', null, d.status.status_detail));
      if (d.status.needs_action) sb.appendChild(el('p', 'err', '需要处理：' + d.status.needs_action));
      b.appendChild(sb);
    }
    if (!isSession) {
      const go = el('a', 'go', '打开这个会话');
      go.href = '/s/' + d.page;
      b.appendChild(go);
    }

    let s;
    if (d.subagents?.length) {
      const runN = d.subagents.filter(a => a.state === 'running').length;
      s = ST.section(b, `子代理（${d.subagents.length}${runN ? ` · ${runN} 运行中` : ''}）`);
      s.className = 'sub-sec';
      const agFrom = d.is_agent && d.cli ? '?from=' + encodeURIComponent(d.cli) : '';
      for (const ag of d.subagents) {
        const meta = subagentMeta(ag);
        const dotCls = 'sdot' + (ag.state ? ' ' + ag.state : '');
        if (ST.served) {
          const a = el('a', 'rel dsub' + (ag.state === 'running' ? ' run' : ''));
          a.href = '/agent/' + encodeURIComponent(ag.id) + agFrom;
          a.dataset.agent = ag.id;
          const infoBox = el('span', 'dsub-in');
          infoBox.appendChild(el('b', null, ag.name));
          if (meta) infoBox.appendChild(el('small', null, meta));
          a.append(el('i', dotCls), infoBox, ST.icon('right'));
          s.appendChild(a);
        } else {
          const row = el('div', 'rel dsub');
          const infoBox = el('span', 'dsub-in');
          infoBox.appendChild(el('b', null, ag.name));
          if (meta) infoBox.appendChild(el('small', null, meta));
          row.append(el('i', dotCls), infoBox);
          s.appendChild(row);
        }
      }
    }

    const rel = [
      ...(d.owner ? [['所属会话', d.owner]] : []),
      ...(d.parent ? [['复刻自', d.parent]] : []),
      ...(d.children || []).map(x => ['它的复刻', x]),
    ];
    if (rel.length) {
      s = ST.section(b, '相关会话');
      for (const [label, target] of rel) {
        if (ST.served) {
          const a = el('a', 'rel');
          a.href = '/s/' + target.page;
          a.append(el('small', null, label), el('span', null, target.title));
          s.appendChild(a);
        } else {
          s.appendChild(el('div', 'rel', `${label}：${target.title}`));
        }
      }
    }

    s = ST.section(b, '标识');
    if (d.id) s.appendChild(ST.field('应用会话 ID', d.id, { hint: '在 Claude 里提到这个会话时用它' }));
    if (d.cli) s.appendChild(ST.field(d.is_agent ? '子代理 ID' : p.idLabel, d.cli, { hint: d.is_agent ? '' : p.idHint }));
    if (d.agent_path) s.appendChild(ST.field('子代理路径', d.agent_path));
    for (const f of d.files) if (!f.current && f.id && f.id !== d.cli) s.appendChild(ST.field('更早的记录 ID', f.id));
    if (d.resume) s.appendChild(ST.field('恢复命令', d.resume, { hint: '在终端里的项目文件夹下运行' }));
    if (d.link) s.appendChild(ST.field('应用链接', d.link));

    if (d.account || d.org || d.store) {
      s = ST.section(b, '账号');
      if (d.account?.email) s.appendChild(ST.field('邮箱', d.account.email));
      if (d.account?.id) s.appendChild(ST.field('账号 ID', d.account.id));
      if (d.org) s.appendChild(ST.field('组织 ID', d.org));
      ST.pairs(s, [['multi-claude 配置', d.store], [p.verLabel, d.version], ['从哪里开始的', ORIGIN[d.origin] || d.origin]]);
    } else if (d.origin || d.version) {
      s = ST.section(b, '来源');
      ST.pairs(s, [['从哪里开始的', ORIGIN[d.origin] || d.origin], ['版本', d.version]]);
    }

    s = ST.section(b, '位置');
    s.appendChild(ST.field('项目文件夹', d.cwd || '无文件夹', d.cwd ? {} : { plain: true, copy: false }));
    for (const f of d.files) s.appendChild(ST.field(f.current ? '记录文件（当前）' : '记录文件', f.path, { note: ST.bytes(f.size) }));

    s = ST.section(b, '时间');
    ST.pairs(s, [['创建', ST.stamp(d.created)], ['第一条消息', ST.stamp(d.first)], ['最后活动', ST.stamp(d.last)], ['前后跨度', ST.span(d.first, d.last)]]);

    if (d.usage?.n) usageSection(b, d.usage, d.agents);

    s = ST.section(b, '模型与设置');
    const modelShow = d.model_name && d.model && d.model_name !== d.model ? `${d.model_name}（${d.model}）` : (d.model_name || d.model);
    ST.pairs(s, [
      ['当前模型', modelShow], ['推理强度', d.effort], [p.permLabel, PERMISSION[d.permission] || d.permission],
      ['子代理角色', d.agent_role], ['完成的轮数', d.turns != null ? String(d.turns) : ''], ['写入过的分支', (d.branches || []).join('、')],
    ]);

    s = ST.section(b, '数量');
    const c = d.counts;
    ST.tiles(s, [
      ['提问', c.prompts], ['答复', c.replies], ['工具调用', c.tools], ['工具截图', c.shots, 1], ['你发的图片', c.images, 1],
      ['发给你的文件', c.sent, 1], ['修改的文件', c.changed, 1], ['上下文压缩', c.compact, 1], ['改写', c.branch, 1],
      ['记录文件', c.records], ['记录大小', ST.bytes(d.size)],
    ]);

    if (d.tools?.length) {
      s = ST.section(b, '用得最多的工具');
      const bars = el('div', 'bars'), max = d.tools[0][1];
      for (const [toolName, n] of d.tools) {
        const r = el('div'), track = el('span', 'track'), fill = el('i'), name = el('code', null, toolName);
        name.title = toolName;
        fill.style.width = Math.max(2, Math.round(n / max * 100)) + '%';
        track.appendChild(fill);
        r.append(name, track, el('span', null, String(n)));
        bars.appendChild(r);
      }
      s.appendChild(bars);
    }
  };

  const openInfo = async page => {
    const b = ST.openLayer('drawer', '会话详情');
    const own = $('#info');
    if (own && (!page || page === ST.body.dataset.page)) { fillInfo(b, JSON.parse(own.textContent)); return; }
    b.appendChild(el('div', 'shimmer'));
    try {
      const d = await ST.fetchJSON('/api/info?page=' + encodeURIComponent(page));
      if (!b.isConnected) return;
      b.textContent = '';
      fillInfo(b, d);
    } catch {
      if (b.isConnected) b.textContent = '读取失败：本地服务没有响应。';
    }
  };

  /* ================= 工具调用按需加载与折叠块动效 ================= */

  const codeBox = (text, cls) => {
    const w = el('div', 'code');
    w.appendChild(el('pre', cls, text));
    return w;
  };
  const renderDiff = d => {
    const box = el('div', 'diff'), hd = el('div', 'diff-h'), st = el('span', 'diff-s');
    const pathEl = el('span', 'diff-p', d.path || '变更');
    pathEl.title = d.path || '';
    if (d.op === 'add') st.appendChild(el('span', 'badge', '新增'));
    else if (d.op === 'delete') st.appendChild(el('span', 'badge err', '删除'));
    if (d.added) st.appendChild(el('b', 'da', '+' + d.added));
    if (d.removed) st.appendChild(el('b', 'dr', '-' + d.removed));
    const rawLines = (d.lines || []).map(([k, txt]) => (k === '@' ? txt : `${k}${txt}`)).join('\n');
    if (rawLines) {
      const cp = ibtn('copy', '复制 Diff', 'sm');
      cp.dataset.copy = rawLines;
      cp.dataset.copied = ' Diff';
      st.appendChild(cp);
    }
    hd.append(pathEl, st);
    const lines = d.lines || [];
    const hasLn = lines.some(([, , o, n]) => (o != null && o !== '') || (n != null && n !== ''));
    if (!hasLn) box.classList.add('no-ln');
    const bodyEl = el('div', 'diff-b');
    for (const [k, txt, oldNo, newNo] of lines) {
      const cls = k === '+' ? 'dl dl-add' : k === '-' ? 'dl dl-del' : k === '@' ? 'dl dl-hunk' : 'dl dl-ctx';
      const row = el('div', cls);
      row.append(
        el('span', 'dn', oldNo != null ? String(oldNo) : ''),
        el('span', 'dn', newNo != null ? String(newNo) : ''),
        el('span', 'ds', k === '@' ? '' : k),
        el('code', null, txt),
      );
      bodyEl.appendChild(row);
    }
    box.append(hd, bodyEl);
    return box;
  };
  const fillTool = async d => {
    if (d.dataset.done || !d.dataset.u) return;
    d.dataset.done = '1';
    const tc = $('.tc', d);
    tc.textContent = '';
    tc.appendChild(el('div', 'shimmer'));
    try {
      const j = await ST.fetchJSON(d.dataset.u);
      tc.textContent = '';
      const skipKeys = new Set(j.diff_keys || []);
      if (j.diffs?.length) {
        for (const df of j.diffs) tc.appendChild(renderDiff(df));
      }
      const inp = j.input;
      if (inp && typeof inp === 'object' && !Array.isArray(inp)) {
        for (const [k, v] of Object.entries(inp)) {
          if (v == null || skipKeys.has(k)) continue;
          const s = typeof v === 'string' ? v : JSON.stringify(v, null, 2);
          if (s.length < 90 && !s.includes('\n')) {
            const row = el('div', 'kv');
            row.append(el('span', 'k', k), el('span', 'v', s));
            tc.appendChild(row);
          } else {
            tc.append(el('div', 'k', k), codeBox(s));
          }
        }
      } else if (inp != null && !j.diffs?.length) {
        tc.appendChild(codeBox(JSON.stringify(inp, null, 2)));
      }
      if (j.result == null) {
        tc.appendChild(el('div', 'k', '（没有记录到输出）'));
      } else if (j.result || !j.images.length) {
        tc.append(el('div', 'k', j.error ? '输出（失败）' : '输出'), codeBox(j.result || '（空）', j.error ? 'err' : null));
      }
      if (j.full) tc.append(el('div', 'k', '完整输出（保存在 tool-results 里的文件）'), codeBox(j.full));
      if (j.images.length) {
        const pics = el('div', 'pics');
        for (const src of j.images) {
          const im = el('img', 'pic wait');
          im.loading = 'lazy'; im.alt = '截图'; im.src = src;
          pics.appendChild(im);
        }
        tc.appendChild(pics);
      }
      ST.onToolLoaded?.(d);
    } catch {
      d.dataset.done = '';
      tc.textContent = '加载失败，收起后再展开可重试。';
    }
  };

  const hydrate = d => {
    if (!d) return false;
    let hit = false;
    for (let n = d.firstElementChild; n;) {
      const next = n.nextElementSibling;
      if (n.tagName === 'TEMPLATE' && n.classList.contains('lazy-b')) {
        d.replaceChild(n.content, n);
        hit = true;
      }
      n = next;
    }
    return hit;
  };

  const armDetailsAnim = e => {
    if (e.target.closest?.('a, button')) return;
    const d = e.target.closest?.('summary')?.parentNode;
    if (!d || d.tagName !== 'DETAILS' || d.classList.contains('menu')) return;
    d.classList.add('anim');
    void d.offsetHeight;
    clearTimeout(d._at);
    d._at = setTimeout(() => d.classList.remove('anim'), 1200);
  };
  document.addEventListener('pointerdown', armDetailsAnim, true);
  document.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') armDetailsAnim(e); }, true);
  document.addEventListener('toggle', e => {
    const d = e.target;
    if (!d.classList) return;
    if (d.open) hydrate(d);
    if (d.classList.contains('anim')) {
      clearTimeout(d._at);
      d._at = setTimeout(() => d.classList.remove('anim'), 280);
    }
    if (d.classList.contains('tool') && d.open) fillTool(d);
  }, true);

  document.addEventListener('mouseover', e => {
    const c = e.target.closest?.('.code');
    if (c && !c.dataset.cc) {
      c.dataset.cc = '1';
      c.appendChild(ibtn('copy', '复制', 'sm cc'));
    }
  });

  /* ================= 会话内嵌子代理阅读抽屉与筛选 ================= */

  let agentStack = [], agentCtrl = null, agentView = 'full', agentLiveState = '', agentLiveId = '';
  const markActiveAgent = aid => {
    for (const x of $$('#nav-subs a[data-agent], .sub-strip a[data-agent]')) {
      x.classList.toggle('on', !!aid && x.dataset.agent === aid);
    }
  };
  ST.onLayerClosed = kind => {
    if (kind === 'drawer' && !$('.drawer.agent-drawer.in')) {
      agentCtrl?.abort();
      agentLiveId = '';
      agentLiveState = '';
      markActiveAgent('');
    }
  };

  const paintAgentDrawer = (b, j, aid, preserveScroll) => {
    if (!b.isConnected) return;
    if (preserveScroll && $('details.tool[open]', b)) return;
    const prevTop = preserveScroll ? b.scrollTop : 0;
    const wasAtEnd = preserveScroll && (b.scrollTop + b.clientHeight >= b.scrollHeight - 80);
    agentLiveId = aid;
    agentLiveState = j.state || '';
    markActiveAgent(aid);
    b.textContent = '';
    const h2 = b.closest('.drawer')?.querySelector('header h2');
    if (h2) h2.textContent = j.title || ('子代理：' + aid.slice(0, 8));
    if (agentStack.length) agentStack[agentStack.length - 1].title = (j.title || '').replace(/^子代理：/, '') || aid.slice(0, 8);
    if (agentStack.length > 1) {
      const crumb = el('div', 'ag-crumb'), backBtn = el('button', 'ag-back', '← 返回上级'), trail = el('div', 'ag-trail');
      backBtn.type = 'button';
      backBtn.onclick = () => {
        if (agentStack.length > 1) {
          agentStack.pop();
          loadAgentInto(b, agentStack[agentStack.length - 1].id, false);
        }
      };
      agentStack.forEach((item, idx) => {
        if (idx > 0) trail.appendChild(el('span', 'sep', '›'));
        if (idx === agentStack.length - 1) {
          trail.appendChild(el('b', null, item.title));
        } else {
          const bt = el('button', 'ag-step', item.title);
          bt.type = 'button';
          bt.onclick = () => { agentStack = agentStack.slice(0, idx + 1); loadAgentInto(b, item.id, false); };
          trail.appendChild(bt);
        }
      });
      crumb.append(backBtn, trail);
      b.appendChild(crumb);
    }

    const p = ST.SRC[j.src] || ST.SRC.claude;
    const head = el('div', 'ag-head'), tags = el('div', 'dtags');
    tags.append(el('span', 'badge ' + p.badge, p.name), el('span', 'badge', '子代理'));
    if (j.role) tags.appendChild(el('span', 'badge', j.role));
    const stLbl = ST.agentState(j.state);
    if (stLbl) tags.appendChild(el('span', 'badge', stLbl));
    if (j.model_name || j.model) tags.appendChild(el('span', 'badge', (j.model_name || j.model) + (j.effort ? ' · ' + j.effort : '')));
    if (j.cost_text) {
      const sp = el('span', 'spent', j.cost_text);
      sp.title = j.usage_tip || '';
      tags.appendChild(sp);
    }

    const bar = el('div', 'ag-bar'), c = j.counts || {};
    const statsTxt = [
      (j.first || j.last) ? `${ST.stamp(j.first).slice(5)} → ${ST.stamp(j.last).slice(5)}` : '',
      `${c.prompts || 0} 问 · ${c.replies || 0} 答 · ${c.tools || 0} 次工具调用`,
    ].filter(Boolean).join(' · ');
    const acts = el('div', 'ag-acts'), seg = el('div', 'seg sm'), flow = el('div', 'ag-flow');
    const setAgView = v => {
      agentView = v;
      flow.classList.toggle('chat', v === 'chat');
      flow.classList.toggle('result', v === 'result');
      for (const x of $$('button', seg)) x.classList.toggle('on', x.dataset.v === v);
    };
    for (const [key, lbl] of [['full', '完整'], ['chat', '对话'], ['result', '结果']]) {
      const btn = el('button', key === agentView ? 'on' : null, lbl);
      btn.type = 'button';
      btn.dataset.v = key;
      btn.onclick = () => setAgView(key);
      seg.appendChild(btn);
    }
    const refBtn = ibtn('refresh', '立刻重读磁盘', 'sm');
    refBtn.onclick = () => loadAgentInto(b, aid, true);
    const ext = el('a', 'ib sm');
    ext.href = j.url;
    ext.title = '在独立页面打开子代理';
    ext.setAttribute('aria-label', '在独立页面打开子代理');
    ext.appendChild(ST.icon('open'));
    acts.append(seg, refBtn, ext);
    bar.append(el('span', 'ag-meta', statsTxt), acts);
    head.append(tags, bar);
    b.appendChild(head);

    if (j.changed_html) {
      const chWrap = el('div', 'ag-extra');
      chWrap.innerHTML = j.changed_html;
      b.appendChild(chWrap);
    }
    if (j.subagents?.length) {
      const subBox = el('details', 'files subagents ag-subs'), ul = el('ul');
      subBox.appendChild(el('summary', null, `下级子代理（${j.subagents.length}）`));
      for (const ag of j.subagents) {
        const li = el('li'), a = el('a'), meta = subagentMeta(ag);
        a.href = `/agent/${encodeURIComponent(ag.id)}?from=${encodeURIComponent(aid)}`;
        a.dataset.agent = ag.id;
        a.appendChild(el('b', null, ag.name));
        if (meta) a.appendChild(el('small', null, meta));
        li.appendChild(a);
        ul.appendChild(li);
      }
      subBox.appendChild(ul);
      b.appendChild(subBox);
    }

    flow.innerHTML = j.html || '<p class="empty">暂无对话记录。</p>';
    setAgView(agentView);
    b.appendChild(flow);
    b.scrollTop = wasAtEnd ? b.scrollHeight : prevTop;
  };

  const loadAgentInto = async (b, aid, fresh, quiet) => {
    agentCtrl?.abort();
    agentCtrl = new AbortController();
    if (!quiet) {
      b.textContent = '';
      b.appendChild(el('div', 'shimmer'));
    }
    try {
      const j = await ST.fetchJSON(`/api/agent?id=${encodeURIComponent(aid)}${fresh ? '&fresh=1' : ''}`, { signal: agentCtrl.signal });
      paintAgentDrawer(b, j, aid, !!quiet);
    } catch (err) {
      if (err?.name === 'AbortError') return;
      if (!quiet && b.isConnected) b.textContent = '读取子代理失败：本地服务没有响应。';
    }
  };
  ST.onLiveChange = () => {
    const b = $('.drawer.agent-drawer .dbody');
    if (b?.isConnected && agentLiveId && agentLiveState === 'running') {
      loadAgentInto(b, agentLiveId, false, true);
    }
  };

  const openAgent = (aid, push) => {
    const existing = $('.drawer.agent-drawer .dbody');
    let b;
    if (push && existing?.isConnected) {
      b = existing;
      agentStack.push({ id: aid, title: aid.slice(0, 8) });
    } else {
      agentStack = [{ id: aid, title: aid.slice(0, 8) }];
      b = ST.openLayer('drawer wide agent-drawer', '子代理');
    }
    markActiveAgent(aid);
    loadAgentInto(b, aid, false);
  };

  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const da = e.target.closest?.('.agent-drawer a[href^="#"]');
    if (da) {
      const drawerBody = da.closest('.dbody');
      const h = decodeURIComponent((da.getAttribute('href') || '').slice(1));
      if (drawerBody && h) {
        const sel = `[id="${h.replace(/["\\]/g, '')}"]`;
        let hit = $(sel, drawerBody);
        if (!hit) {
          for (const tpl of $$('template.lazy-b', drawerBody)) {
            if (tpl.content.querySelector(sel)) {
              hydrate(tpl.parentNode);
              hit = $(sel, drawerBody);
              if (hit) break;
            }
          }
        }
        if (hit) {
          e.preventDefault();
          ST.bulk(() => ST.reveal(hit));
          hit.scrollIntoView({ block: 'center', behavior: ST.reducedMotion() ? 'auto' : 'smooth' });
          ST.flash(hit);
          return;
        }
      }
    }
    if (!ST.served) return;
    const a = e.target.closest?.('a[data-agent]');
    const aid = a?.dataset.agent;
    if (!aid) return;
    e.preventDefault();
    openAgent(aid, !!a.closest('.agent-drawer'));
  });

  document.addEventListener('input', e => {
    const inp = e.target;
    if (!inp?.classList?.contains('sub-filter')) return;
    const box = inp.closest('details.nav-subs, details.subagents');
    if (!box) return;
    const words = ST.terms(inp.value);
    for (const li of $$('ul > li', box)) {
      const q = li.dataset.q || '';
      li.hidden = !!words.length && !words.every(w => q.includes(w));
    }
  });

  ST.hydrate = hydrate;
  ST.openInfo = openInfo;
  ST.openAgent = openAgent;
})();
