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

  const subagentMeta = ag => {
    const bits = [];
    if (ag.role && ag.role !== ag.name) bits.push(ag.role);
    if (ag.model) bits.push(ag.model);
    if (typeof ag.cost === 'number' && ag.cost > 0) bits.push(ST.money(ag.cost));
    const st = ST.agentState(ag.state);
    if (st) bits.push(st);
    return bits.join(' · ');
  };
  const agentHue = name => ST.hue(name || 'agent');
  const dotClass = st => 'sdot' + (st && ['running', 'finished', 'killed', 'waiting'].includes(st) ? ' ' + st : '');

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

  const fillInfo = (b, d, opt = {}) => {
    const p = ST.SRC[d.src] || ST.SRC.claude;
    const isSession = ST.body.classList.contains('session');
    if (!opt.docked) {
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
    }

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
    if (d.subagents?.length && !opt.docked) {
      const runN = d.subagents.filter(a => a.state === 'running').length;
      s = ST.section(b, `子代理（${d.subagents.length}${runN ? ` · ${runN} 运行中` : ''}）`);
      s.className = 'sub-sec';
      const agFrom = d.is_agent && d.cli ? '?from=' + encodeURIComponent(d.cli) : '';
      for (const ag of d.subagents) {
        const meta = subagentMeta(ag);
        const dotCls = dotClass(ag.state);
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
    if (d.peers?.length && !opt.docked) {
      s = ST.section(b, `协作通信（${d.peers.length}）`);
      s.className = 'sub-sec';
      const agFrom = d.is_agent && d.cli ? '?from=' + encodeURIComponent(d.cli) : '';
      for (const pr of d.peers) {
        const cntTxt = pr.sent && pr.recv ? `发 ${pr.sent} · 收 ${pr.recv}` : `往来 ${pr.total || pr.sent || pr.recv || 1} 条`;
        const meta = [pr.model, cntTxt].filter(Boolean).join(' · ');
        const a = el(ST.served ? 'a' : 'div', 'rel dsub');
        if (ST.served) {
          a.href = '/agent/' + encodeURIComponent(pr.id) + agFrom;
          a.dataset.agent = pr.id;
        }
        const infoBox = el('span', 'dsub-in');
        infoBox.appendChild(el('b', null, pr.name));
        if (meta) infoBox.appendChild(el('small', null, meta));
        a.append(el('i', dotClass(pr.state)), infoBox);
        if (ST.served) a.appendChild(ST.icon('right'));
        s.appendChild(a);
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
    for (const x of $$('#insp a[data-agent], .sub-strip a[data-agent]')) {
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
      subBox.open = true;
      subBox.appendChild(el('summary', null, `下级子代理（${j.subagents.length}）`));
      for (const ag of j.subagents) {
        const li = el('li'), a = el('a'), meta = subagentMeta(ag);
        a.href = `/agent/${encodeURIComponent(ag.id)}?from=${encodeURIComponent(aid)}`;
        a.dataset.agent = ag.id;
        a.append(el('i', dotClass(ag.state)), el('b', null, ag.name));
        if (meta) a.appendChild(el('small', null, meta));
        li.appendChild(a);
        ul.appendChild(li);
      }
      subBox.appendChild(ul);
      b.appendChild(subBox);
    }
    if (j.peers?.length) {
      const peerBox = el('div', 'ag-peers');
      peerBox.appendChild(el('span', 'ag-peers-lbl', `协作通信（${j.peers.length}）`));
      const row = el('div', 'ag-peers-row');
      for (const pr of j.peers) {
        const a = el('a', 'peer-chip' + (pr.state === 'running' ? ' run' : ''));
        a.href = `/agent/${encodeURIComponent(pr.id)}?from=${encodeURIComponent(aid)}`;
        a.dataset.agent = pr.id;
        const cnt = pr.sent && pr.recv ? `发${pr.sent}/收${pr.recv}` : `${pr.total || pr.sent || pr.recv || 1}次`;
        a.title = [pr.name, pr.model, cnt].filter(Boolean).join(' · ');
        const dot = el('i', dotClass(pr.state));
        dot.style.setProperty('--ah', agentHue(pr.name));
        a.append(dot, el('b', null, pr.name), el('small', null, cnt));
        row.appendChild(a);
      }
      peerBox.appendChild(row);
      b.appendChild(peerBox);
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
    const box = inp.closest('.icard, details.nav-subs, details.subagents');
    if (!box) return;
    const words = ST.terms(inp.value);
    for (const li of $$('ul > li', box)) {
      const q = li.dataset.q || '';
      li.hidden = !!words.length && !words.every(w => q.includes(w));
    }
  });

  /* ================= 右侧工作区面板与交互式 Swarm / 协作拓扑图 ================= */

  const PLAN_ICON = { done: '✓', in_progress: '●', failed: '✕', pending: '○' };
  const PLAN_CLS = { done: 'done', in_progress: 'prog', failed: 'fail', pending: 'pend' };

  const renderWorkspace = (host, d) => {
    host.textContent = '';
    const subs = d.subagents || [], cs = d.collab_summary, plan = d.plan, changed = d.changed || [], webs = d.web_sources || [];
    let cards = 0;

    if (subs.length || cs) {
      cards++;
      const card = el('section', 'icard ic-ag');
      const hd = el('div', 'ic-h');
      const titleWrap = el('div', 'ic-t');
      titleWrap.append(ST.icon(cs?.is_swarm ? 'swarm' : 'agents'), el('h3', null, cs?.is_swarm ? 'Swarm 协作' : '子代理'));
      const runN = subs.filter(a => a.state === 'running').length;
      const stat = el('span', 'ic-stat' + (runN ? ' run' : ''));
      const dots = el('span', 'ag-dots');
      for (const a of subs.slice(0, 5)) {
        const dt = el('i');
        dt.style.background = `hsl(${agentHue(a.name)} 58% 54%)`;
        dots.appendChild(dt);
      }
      stat.append(dots, document.createTextNode(runN ? `${runN} 运行中 · 共 ${subs.length}` : `${subs.length} 个`));
      hd.append(titleWrap, stat);
      card.appendChild(hd);

      if (cs?.title) card.appendChild(el('div', 'ic-sub', cs.title));
      if (cs && (cs.is_swarm || cs.edges > 0 || cs.messages > 0 || subs.length >= 2)) {
        const actRow = el('div', 'ic-acts');
        const bGraph = el('button', 'ic-btn primary');
        bGraph.type = 'button';
        bGraph.dataset.act = 'swarm';
        bGraph.append(ST.icon('swarm'), el('span', null, cs.messages ? `协作拓扑 & 留言板（${cs.messages}）` : '查看协作拓扑图'));
        const bWide = ibtn('open', '全屏打开协作全景图', 'sm');
        bWide.dataset.act = 'swarm';
        bWide.dataset.wide = '1';
        actRow.append(bGraph, bWide);
        card.appendChild(actRow);
      }
      if (subs.length > 8) {
        const flt = el('input', 'sub-filter');
        flt.type = 'search';
        flt.placeholder = `筛选 ${subs.length} 个子代理…`;
        card.appendChild(flt);
      }
      const subIdSet = new Set(subs.map(a => a.id));
      const ul = el('ul', 'ag-list');
      for (const a of subs) {
        const li = el('li', a.parent && subIdSet.has(a.parent) ? 'child-ag' : null);
        const meta = subagentMeta(a);
        li.dataset.q = `${a.name} ${meta} ${a.id.slice(0, 8)}`.toLowerCase();
        const item = el(ST.served ? 'a' : 'div', 'ag-row' + (a.state === 'running' ? ' run' : '') + (agentLiveId === a.id ? ' on' : ''));
        if (ST.served) {
          item.href = '/agent/' + encodeURIComponent(a.id);
          item.dataset.agent = a.id;
        }
        const dot = el('i', dotClass(a.state));
        if (!a.state || a.state === 'waiting') dot.style.background = `hsl(${agentHue(a.name)} 55% 55%)`;
        const infoBox = el('span', 'ns-info');
        infoBox.appendChild(el('b', null, a.name));
        if (meta) infoBox.appendChild(el('small', null, meta));
        item.append(dot, infoBox);
        if (ST.served) item.appendChild(ST.icon('right'));
        li.appendChild(item);
        ul.appendChild(li);
      }
      card.appendChild(ul);
      host.appendChild(card);
    }

    if (d.peers?.length) {
      cards++;
      const card = el('section', 'icard ic-peers');
      const hd = el('div', 'ic-h');
      const titleWrap = el('div', 'ic-t');
      titleWrap.append(ST.icon('swarm'), el('h3', null, '协作通信'), el('span', 'ic-cnt', String(d.peers.length)));
      hd.appendChild(titleWrap);
      const row = el('div', 'ag-peers-row');
      const agFrom = d.is_agent && d.cli ? '?from=' + encodeURIComponent(d.cli) : '';
      for (const pr of d.peers) {
        const a = el(ST.served ? 'a' : 'span', 'peer-chip' + (pr.state === 'running' ? ' run' : ''));
        if (ST.served) {
          a.href = '/agent/' + encodeURIComponent(pr.id) + agFrom;
          a.dataset.agent = pr.id;
        }
        const cnt = pr.sent && pr.recv ? `发${pr.sent}/收${pr.recv}` : `${pr.total || pr.sent || pr.recv || 1}次`;
        a.append(el('i', dotClass(pr.state)), el('b', null, pr.name), el('small', null, cnt));
        row.appendChild(a);
      }
      card.append(hd, row);
      host.appendChild(card);
    }

    if (plan?.items?.length) {
      cards++;
      const done = plan.done || 0, total = plan.total || plan.items.length;
      const pctN = total ? Math.round(done / total * 100) : 0;
      const card = el('section', 'icard ic-plan');
      const hd = el('div', 'ic-h');
      const titleWrap = el('div', 'ic-t');
      titleWrap.append(ST.icon('list'), el('h3', null, plan.title || '任务进度'), el('span', 'ic-cnt', `${done}/${total}`));
      hd.append(titleWrap, el('span', 'plan-pct' + (pctN >= 100 ? ' ok' : ''), `${pctN}%`));
      const bar = el('div', 'pbar'), fill = el('i', pctN >= 100 ? 'ok' : null);
      fill.style.width = `${pctN}%`;
      bar.appendChild(fill);
      const ul = el('ul', 'plan-list');
      for (const it of plan.items) {
        const st = PLAN_CLS[it.status] || 'pend';
        const li = el('li', 'pl-' + st);
        li.append(el('i', 'pl-ic', PLAN_ICON[it.status] || '○'), el('span', null, it.title));
        ul.appendChild(li);
      }
      card.append(hd, bar, ul);
      host.appendChild(card);
    }

    if (changed.length) {
      cards++;
      const card = el('section', 'icard ic-files');
      const hd = el('div', 'ic-h');
      const titleWrap = el('div', 'ic-t');
      titleWrap.append(el('h3', null, '更改'), el('span', 'ic-cnt', `${changed.length} 个文件`));
      hd.appendChild(titleWrap);
      const ul = el('ul', 'ch-list');
      for (const f of changed) {
        const li = el('li');
        const a = el('a');
        a.href = '#' + f.anchor;
        a.title = f.path;
        const left = el('span', 'ch-name');
        left.appendChild(el('b', null, f.name));
        if (f.folder) left.appendChild(el('small', null, f.folder));
        a.appendChild(left);
        if (f.count > 1) a.appendChild(el('span', 'ch-n', `×${f.count}`));
        li.appendChild(a);
        ul.appendChild(li);
      }
      card.append(hd, ul);
      host.appendChild(card);
    }

    if (webs.length) {
      cards++;
      const card = el('section', 'icard ic-web');
      const hd = el('div', 'ic-h');
      const titleWrap = el('div', 'ic-t');
      titleWrap.append(ST.icon('search'), el('h3', null, '来源'), el('span', 'ic-cnt', String(webs.length)));
      hd.appendChild(titleWrap);
      const ul = el('ul', 'web-list');
      for (const w of webs) {
        const li = el('li');
        const a = el('a');
        a.href = w.anchor ? '#' + w.anchor : (w.url || '#');
        if (!w.anchor && w.url) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
        a.title = w.url || w.title;
        a.append(el('span', 'web-k', w.kind === 'fetch' ? '网页' : '搜索'), el('b', null, w.title || w.domain || w.url));
        if (w.domain && w.domain !== w.title) a.appendChild(el('small', null, w.domain));
        li.appendChild(a);
        ul.appendChild(li);
      }
      card.append(hd, ul);
      host.appendChild(card);
    }

    if (!cards) {
      const card = el('section', 'icard ic-empty');
      card.append(el('p', null, '本次会话暂无子代理、计划清单、文件更改或网页搜索记录。'));
      const c = d.counts || {};
      ST.tiles(card, [['提问', c.prompts || 0], ['答复', c.replies || 0], ['工具', c.tools || 0]]);
      const goDet = el('button', 'ic-btn');
      goDet.type = 'button';
      goDet.dataset.act = 'info';
      goDet.textContent = '查看完整详情与费用';
      card.appendChild(goDet);
      host.appendChild(card);
    }
  };

  /* ---- 交互式 Swarm / 多代理 SVG 协作拓扑图 ---- */
  const renderTopologySVG = (collab, opt = {}) => {
    const members = collab.members || [], edges = collab.edges || [];
    const compact = !!opt.compact;
    const byId = new Map(members.map(m => [m.id, m]));
    // 计算层级：根节点 level 0，按 spawn 边（或 member.parent）向下展开
    const level = new Map();
    const roots = members.filter(m => m.is_root || !m.parent || !byId.has(m.parent));
    const q = [];
    for (const r of (roots.length ? roots : members.slice(0, 1))) { level.set(r.id, 0); q.push(r.id); }
    const childMap = new Map();
    for (const m of members) {
      if (m.parent && byId.has(m.parent) && m.parent !== m.id) {
        if (!childMap.has(m.parent)) childMap.set(m.parent, []);
        childMap.get(m.parent).push(m.id);
      }
    }
    for (const e of edges) {
      if (e.kind === 'spawn' && byId.has(e.from) && byId.has(e.to) && e.from !== e.to) {
        if (!childMap.has(e.from)) childMap.set(e.from, []);
        if (!childMap.get(e.from).includes(e.to)) childMap.get(e.from).push(e.to);
      }
    }
    while (q.length) {
      const cur = q.shift(), lv = level.get(cur);
      for (const ch of (childMap.get(cur) || [])) {
        if (!level.has(ch)) { level.set(ch, lv + 1); q.push(ch); }
      }
    }
    for (const m of members) if (!level.has(m.id)) level.set(m.id, 1);

    const rows = [];
    const maxPerRow = compact ? 3 : 5;
    const byLv = new Map();
    for (const m of members) {
      const lv = level.get(m.id);
      if (!byLv.has(lv)) byLv.set(lv, []);
      byLv.get(lv).push(m);
    }
    for (const lv of Array.from(byLv.keys()).sort((a, b) => a - b)) {
      const arr = byLv.get(lv);
      for (let i = 0; i < arr.length; i += maxPerRow) rows.push(arr.slice(i, i + maxPerRow));
    }

    const nodeW = compact ? 84 : 138, nodeH = compact ? 38 : 48;
    const gapX = compact ? 14 : 26, gapY = compact ? 44 : 58;
    const maxCols = Math.max(1, ...rows.map(r => r.length));
    const W = Math.max(compact ? 276 : 560, maxCols * nodeW + (maxCols - 1) * gapX + 36);
    const H = Math.max(130, rows.length * nodeH + Math.max(0, rows.length - 1) * gapY + 36);

    const pos = new Map();
    rows.forEach((row, rIdx) => {
      const rowW = row.length * nodeW + (row.length - 1) * gapX;
      const x0 = (W - rowW) / 2;
      const y = 18 + rIdx * (nodeH + gapY);
      row.forEach((m, cIdx) => pos.set(m.id, { x: x0 + cIdx * (nodeW + gapX), y, cx: x0 + cIdx * (nodeW + gapX) + nodeW / 2, cy: y + nodeH / 2 }));
    });

    const svgEl = ST.svg('svg', { class: 'sw-svg', viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': '代理协作拓扑图' });
    const defs = ST.svg('defs');
    const mkArrow = (id, cls) => {
      const mk = ST.svg('marker', { id, viewBox: '0 0 10 10', refX: 8, refY: 5, markerWidth: 6, markerHeight: 6, orient: 'auto-start-reverse' });
      mk.appendChild(ST.svg('path', { d: 'M1 1.5L9 5L1 8.5Z', class: cls }));
      return mk;
    };
    const uid = Math.random().toString(36).slice(2, 7);
    defs.append(mkArrow(`as-${uid}`, 'arr-spawn'), mkArrow(`ap-${uid}`, 'arr-peer'));
    svgEl.appendChild(defs);

    const edgeG = ST.svg('g', { class: 'g-edges' });
    const peerPair = new Map();
    for (const e of edges) {
      if (e.kind !== 'peer') continue;
      const k = [e.from, e.to].sort().join('\0');
      peerPair.set(k, (peerPair.get(k) || 0) + 1);
    }
    const peerSeen = new Map();
    for (const e of edges) {
      const a = pos.get(e.from), b = pos.get(e.to);
      if (!a || !b || e.from === e.to) continue;
      const isSpawn = e.kind === 'spawn';
      let dStr, lx, ly;
      if (isSpawn) {
        const x1 = a.cx, y1 = a.y + nodeH, x2 = b.cx, y2 = b.y;
        const my = (y1 + y2) / 2;
        dStr = `M${x1},${y1} C${x1},${my} ${x2},${my} ${x2},${y2 - 2}`;
      } else {
        const pairKey = [e.from, e.to].sort().join('\0');
        const idx = peerSeen.get(pairKey) || 0;
        peerSeen.set(pairKey, idx + 1);
        const dx = b.cx - a.cx, dy = b.cy - a.cy, dist = Math.hypot(dx, dy) || 1;
        const nx = -dy / dist, ny = dx / dist;
        const bend = (Math.abs(dy) < 10 ? 22 : 16) * (idx % 2 === 0 ? 1 : -1) * (1 + Math.floor(idx / 2) * 0.6);
        const sx = a.cx + (dx / dist) * (nodeW * 0.36), sy = a.cy + (dy / dist) * (nodeH * 0.48);
        const ex = b.cx - (dx / dist) * (nodeW * 0.36), ey = b.cy - (dy / dist) * (nodeH * 0.48);
        const cx = (sx + ex) / 2 + nx * bend, cy = (sy + ey) / 2 + ny * bend;
        dStr = `M${sx.toFixed(1)},${sy.toFixed(1)} Q${cx.toFixed(1)},${cy.toFixed(1)} ${ex.toFixed(1)},${ey.toFixed(1)}`;
        lx = 0.25 * sx + 0.5 * cx + 0.25 * ex;
        ly = 0.25 * sy + 0.5 * cy + 0.25 * ey;
      }
      const path = ST.svg('path', {
        d: dStr,
        class: isSpawn ? 'g-spawn' : 'g-peer',
        'data-from': e.from,
        'data-to': e.to,
        'marker-end': `url(#${isSpawn ? 'as' : 'ap'}-${uid})`,
      });
      edgeG.appendChild(path);
      if (!isSpawn && e.count > 0 && lx != null) {
        const bg = ST.svg('g', { class: 'g-badge', 'data-from': e.from, 'data-to': e.to });
        const txt = String(e.count);
        const bw = Math.max(16, txt.length * 7 + 8);
        bg.append(
          ST.svg('rect', { x: lx - bw / 2, y: ly - 8, width: bw, height: 16, rx: 8 }),
          ST.svg('text', { x: lx, y: ly + 3.5, 'text-anchor': 'middle' }, txt),
        );
        edgeG.appendChild(bg);
      }
    }
    svgEl.appendChild(edgeG);

    const nodeG = ST.svg('g', { class: 'g-nodes' });
    for (const m of members) {
      const p = pos.get(m.id);
      if (!p) continue;
      const hue = agentHue(m.name);
      const g = ST.svg('g', {
        class: 'g-node' + (m.is_root ? ' root' : '') + (opt.selected === m.id ? ' sel' : '') + (m.state === 'running' ? ' run' : ''),
        'data-mid': m.id,
        style: `--nh:${hue}`,
      });
      g.appendChild(ST.svg('rect', { x: p.x, y: p.y, width: nodeW, height: nodeH, rx: 10 }));
      g.appendChild(ST.svg('circle', { cx: p.x + 12, cy: p.y + (compact ? 14 : 17), r: 3.5, class: 'ndot ' + (m.state || '') }));
      const maxCh = compact ? 9 : 15;
      const lbl = m.name.length > maxCh ? m.name.slice(0, maxCh - 1) + '…' : m.name;
      g.appendChild(ST.svg('text', { x: p.x + 21, y: p.y + (compact ? 18 : 21), class: 'nname' }, lbl));
      const sub = m.model || m.role || (m.is_root ? '主控' : '');
      if (sub) {
        const maxSub = compact ? 11 : 18;
        const sl = sub.length > maxSub ? sub.slice(0, maxSub - 1) + '…' : sub;
        g.appendChild(ST.svg('text', { x: p.x + 11, y: p.y + (compact ? 31 : 38), class: 'nsub' }, sl));
      }
      const title = ST.svg('title', null, [m.name, m.role, m.model, ST.agentState(m.state), m.cost ? ST.money(m.cost) : ''].filter(Boolean).join(' · '));
      g.appendChild(title);
      g.onclick = () => opt.onSelect?.(m);
      g.ondblclick = () => { if (m.aid && ST.served) openAgent(m.aid, false); };
      nodeG.appendChild(g);
    }
    svgEl.appendChild(nodeG);
    return svgEl;
  };

  const formatBoardText = text => {
    const frag = document.createDocumentFragment();
    const s = String(text || '');
    const re = /(@[a-zA-Z0-9_-]+)/g;
    let last = 0, m;
    while ((m = re.exec(s))) {
      if (m.index > last) frag.appendChild(document.createTextNode(s.slice(last, m.index)));
      frag.appendChild(el('span', 'mention', m[1]));
      last = m.index + m[0].length;
    }
    if (last < s.length) frag.appendChild(document.createTextNode(s.slice(last)));
    return frag;
  };

  const renderCollabView = (host, collab, opt = {}) => {
    host.textContent = '';
    const compact = !!opt.compact;
    const members = collab?.members || [], edges = collab?.edges || [], msgs = collab?.messages || [], threads = collab?.threads || [];
    if (!members.length && !msgs.length) {
      host.appendChild(el('p', 'empty', '当前会话暂无多代理协作记录。'));
      return;
    }
    const nameOf = new Map(members.map(m => [m.id, m.name]));
    const aidOf = new Map(members.map(m => [m.id, m.aid]));
    let selected = opt.selected || '';
    let showAllNodes = false;
    const nodeCap = compact ? 15 : 35;

    // 超大 Swarm（如 200+ 历史成员）默认聚焦核心节点（主控 + 运行/待命 + 有对等通信/高频发帖的成员），可一键展开全部
    const peerDeg = new Map(), msgCnt = new Map();
    for (const e of edges) {
      if (e.kind === 'peer') {
        peerDeg.set(e.from, (peerDeg.get(e.from) || 0) + (e.count || 1));
        peerDeg.set(e.to, (peerDeg.get(e.to) || 0) + (e.count || 1));
      }
    }
    for (const msg of msgs) {
      msgCnt.set(msg.from, (msgCnt.get(msg.from) || 0) + 1);
      for (const t of (msg.to || [])) msgCnt.set(t, (msgCnt.get(t) || 0) + 1);
    }
    const scoreOf = m => (m.is_root ? 1e6 : 0) + (m.state === 'running' ? 1e5 : 0) + (m.state === 'waiting' ? 5e4 : 0)
      + (peerDeg.get(m.id) || 0) * 100 + (msgCnt.get(m.id) || 0) * 10 + (m.state !== 'killed' ? 5 : 0);

    const top = el('div', 'sw-head');
    const titleBox = el('div', 'sw-ht');
    titleBox.appendChild(el('b', null, collab.title || (collab.is_swarm ? 'Swarm 协作网络' : '多代理协作网络')));
    if (collab.goal?.line || collab.goal?.title) {
      titleBox.appendChild(el('small', null, collab.goal.line || collab.goal.title));
    }
    top.appendChild(titleBox);
    if (compact) {
      const expandBtn = el('button', 'ic-btn sm');
      expandBtn.type = 'button';
      expandBtn.dataset.act = 'swarm';
      expandBtn.dataset.wide = '1';
      expandBtn.append(ST.icon('open'), el('span', null, '全屏'));
      top.appendChild(expandBtn);
    }
    host.appendChild(top);

    const legend = el('div', 'sw-leg');
    legend.append(
      el('span', 'leg-spawn', '实线：派生子代理'),
      el('span', 'leg-peer', '虚线：对等通信（数字为次数）'),
    );
    const graphCapBar = el('div', 'sw-cap');
    const graphBox = el('div', 'sw-graph');
    const boardHost = el('div', 'sw-feed');

    const paintDynamic = () => {
      let gCollab = collab;
      graphCapBar.textContent = '';
      graphCapBar.hidden = members.length <= nodeCap;
      if (members.length > nodeCap) {
        if (!showAllNodes) {
          const picked = new Set(
            [...members].sort((a, b) => scoreOf(b) - scoreOf(a)).slice(0, nodeCap).map(m => m.id),
          );
          if (selected) {
            picked.add(selected);
            const sm = members.find(x => x.id === selected);
            if (sm?.parent) picked.add(sm.parent);
          }
          const visMembers = members.filter(m => picked.has(m.id));
          const visEdges = edges.filter(e => picked.has(e.from) && picked.has(e.to));
          gCollab = { ...collab, members: visMembers, edges: visEdges };
          graphCapBar.appendChild(el('span', null, `共 ${members.length} 个成员，拓扑聚焦核心 ${visMembers.length} 个`));
          const btn = el('button', 'ic-btn sm', '显示全部节点');
          btn.type = 'button';
          btn.onclick = () => { showAllNodes = true; paintDynamic(); };
          graphCapBar.appendChild(btn);
        } else {
          graphCapBar.appendChild(el('span', null, `已展开全部 ${members.length} 个成员`));
          const btn = el('button', 'ic-btn sm', `收起至核心 ${nodeCap} 个`);
          btn.type = 'button';
          btn.onclick = () => { showAllNodes = false; paintDynamic(); };
          graphCapBar.appendChild(btn);
        }
      }
      graphBox.textContent = '';
      graphBox.appendChild(renderTopologySVG(gCollab, {
        compact,
        selected,
        onSelect: m => {
          selected = selected === m.id ? '' : m.id;
          paintDynamic();
        },
      }));
      // 高亮选中节点关联边
      if (selected) {
        for (const p of $$('.g-edges path, .g-edges .g-badge', graphBox)) {
          const hit = p.dataset.from === selected || p.dataset.to === selected;
          p.classList.toggle('dim', !hit);
          p.classList.toggle('hot', hit);
        }
      }

      boardHost.textContent = '';
      if (selected) {
        const m = members.find(x => x.id === selected);
        if (m) {
          const selBar = el('div', 'sw-sel');
          selBar.appendChild(el('span', null, `已筛：${m.name}${m.model ? ' · ' + m.model : ''}`));
          const acts = el('span', 'sw-sel-a');
          if (m.aid && ST.served) {
            const openBtn = el('button', 'ic-btn sm primary', '打开对话');
            openBtn.type = 'button';
            openBtn.onclick = () => openAgent(m.aid, false);
            acts.appendChild(openBtn);
          }
          const clr = el('button', 'ic-btn sm', '清除筛选');
          clr.type = 'button';
          clr.onclick = () => { selected = ''; paintDynamic(); };
          acts.appendChild(clr);
          selBar.appendChild(acts);
          boardHost.appendChild(selBar);
        }
      }

      if (threads.length) {
        const thBox = el('div', 'sw-threads');
        thBox.appendChild(el('div', 'sw-sec-h', `协作线程（${threads.length}）`));
        for (const th of threads) {
          const card = el('div', 'sw-th');
          card.appendChild(el('b', null, th.title || th.id));
          if (th.goal) card.appendChild(el('p', null, th.goal));
          if (th.tasks?.length) {
            const tags = el('div', 'sw-tags');
            for (const tk of th.tasks) {
              const b = el('button', 'sw-tag' + (selected === tk ? ' on' : ''), nameOf.get(tk) || tk);
              b.type = 'button';
              b.onclick = () => { selected = selected === tk ? '' : tk; paintDynamic(); };
              tags.appendChild(b);
            }
            card.appendChild(tags);
          }
          thBox.appendChild(card);
        }
        boardHost.appendChild(thBox);
      }

      const shown = selected
        ? msgs.filter(msg => msg.from === selected || (msg.to || []).includes(selected))
        : msgs;
      const feedHead = el('div', 'sw-sec-h', `${collab.is_swarm ? 'Swarm 留言板' : '代理通信记录'}（${shown.length}${selected ? '/' + msgs.length : ''}）`);
      boardHost.appendChild(feedHead);

      if (!shown.length) {
        boardHost.appendChild(el('p', 'sw-none', selected ? '该成员暂无直接通信记录。' : '暂无通信记录。'));
        return;
      }
      const list = el('div', 'sw-board');
      const limit = compact ? 40 : 200;
      const slice = shown.length > limit ? shown.slice(-limit) : shown;
      if (shown.length > limit) {
        list.appendChild(el('div', 'sw-trim', `仅展示最近 ${limit} 条（共 ${shown.length} 条）`));
      }
      for (const msg of slice) {
        const row = el('article', 'sw-msg' + (msg.kind === 'spawn' ? ' spawn' : ''));
        const mh = el('header');
        const fromName = nameOf.get(msg.from) || msg.from;
        const fromAid = aidOf.get(msg.from);
        const who = el(fromAid && ST.served ? 'a' : 'span', 'sw-who');
        who.style.setProperty('--mh', agentHue(fromName));
        if (fromAid && ST.served) {
          who.href = '/agent/' + encodeURIComponent(fromAid);
          who.dataset.agent = fromAid;
        }
        who.append(el('i'), el('b', null, fromName));
        mh.appendChild(who);
        if (msg.to?.length) {
          mh.appendChild(el('span', 'sw-to', '→ ' + msg.to.map(x => nameOf.get(x) || x).join(', ')));
        }
        if (msg.seq) mh.appendChild(el('span', 'sw-seq', `#${msg.seq}`));
        if (msg.time) mh.appendChild(el('time', null, String(msg.time).slice(5, 19)));
        row.appendChild(mh);
        const bodyDiv = el('div', 'sw-txt');
        const txt = compact && (msg.text || '').length > 260 ? msg.text.slice(0, 260) + '…' : (msg.text || '');
        bodyDiv.appendChild(formatBoardText(txt));
        row.appendChild(bodyDiv);
        list.appendChild(row);
      }
      boardHost.appendChild(list);
    };

    host.append(graphCapBar, graphBox, legend, boardHost);
    paintDynamic();
  };

  let collabCache = { sig: '', data: null };
  const loadCollab = async (page, sig, force) => {
    const emb = $('#collab');
    if (emb && (!ST.served || !page)) {
      try { return JSON.parse(emb.textContent); } catch { return null; }
    }
    if (!force && collabCache.data && collabCache.sig === sig) return collabCache.data;
    const data = await ST.fetchJSON('/api/collab?page=' + encodeURIComponent(page));
    collabCache = { sig, data };
    return data;
  };
  const openSwarm = async page => {
    const b = ST.openLayer('drawer wide swarm-drawer', '协作拓扑图 & 留言板');
    b.appendChild(el('div', 'shimmer'));
    try {
      const data = await loadCollab(page || ST.body.dataset.page, ST.body.dataset.sig || '', false);
      if (!b.isConnected) return;
      renderCollabView(b, data, { compact: false });
    } catch {
      if (b.isConnected) b.textContent = '读取协作数据失败：本地服务没有响应。';
    }
  };

  ST.hydrate = hydrate;
  ST.fillInfo = fillInfo;
  ST.openInfo = openInfo;
  ST.openAgent = openAgent;
  ST.renderWorkspace = renderWorkspace;
  ST.renderCollabView = renderCollabView;
  ST.loadCollab = loadCollab;
  ST.openSwarm = openSwarm;
  ST.clearCollabCache = () => { collabCache = { sig: '', data: null }; };
})();
