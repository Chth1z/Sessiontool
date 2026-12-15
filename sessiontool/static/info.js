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

  const subagentMeta = (ag, opt = {}) => {
    const bits = [];
    if (ag.role && ag.role !== ag.name) bits.push(ag.role);
    if (!opt.hideModel && ag.model) bits.push(ag.model);
    if (!opt.hideCost && typeof ag.cost === 'number' && ag.cost > 0) bits.push(ST.money(ag.cost));
    const st = ST.agentState(ag.state);
    if (st) bits.push(st);
    return bits.join(' · ');
  };
  const agentHue = name => ST.hue(name || 'agent');
  const dotClass = st => 'sdot' + (st && ['running', 'finished', 'killed', 'waiting'].includes(st) ? ' ' + st : '');
  const dirCountsFrag = (sent, recv, total) => {
    const f = document.createDocumentFragment();
    if (sent > 0) f.appendChild(el('span', 'd-out', `发${sent}`));
    if (recv > 0) f.appendChild(el('span', 'd-in', `收${recv}`));
    if (!(sent > 0) && !(recv > 0)) f.appendChild(el('span', 'd-mut', `${total || 1}次`));
    return f;
  };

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
        const cntTip = pr.sent && pr.recv ? `发出 ${pr.sent} · 收到 ${pr.recv}` : `往来 ${pr.total || pr.sent || pr.recv || 1} 条`;
        a.title = [pr.name, pr.model, cntTip].filter(Boolean).join(' · ');
        const dot = el('i', dotClass(pr.state));
        if (!pr.state || pr.state === 'waiting') dot.style.background = `hsl(${agentHue(pr.name)} 55% 55%)`;
        const sm = el('small');
        sm.appendChild(dirCountsFrag(pr.sent || 0, pr.recv || 0, pr.total || 0));
        a.append(dot, el('b', null, pr.name), sm);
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
      const isCollabNet = !!(cs?.is_swarm || cs?.edges > 0 || subs.length >= 2);
      titleWrap.append(ST.icon(isCollabNet ? 'swarm' : 'agents'), el('h3', null, cs?.is_swarm ? 'Swarm 协作' : (isCollabNet ? '多代理协作' : '子代理')));
      const runN = subs.filter(a => a.state === 'running').length;
      const killedN = subs.filter(a => a.state === 'killed').length;
      const activeN = subs.length - killedN;
      const stat = el('span', 'ic-stat' + (runN ? ' run' : ''));
      const dots = el('span', 'ag-dots');
      const dotSubs = [...subs].sort((a, b) => ((a.state === 'killed') - (b.state === 'killed')) || ((b.state === 'running') - (a.state === 'running')));
      for (const a of dotSubs.slice(0, 5)) {
        const dt = el('i');
        dt.style.background = `hsl(${agentHue(a.name)} 58% 54%)`;
        dots.appendChild(dt);
      }
      const statText = runN
        ? `${runN} 运行中 · 共 ${subs.length}`
        : (killedN > 0 && activeN > 0 ? `${activeN} 活跃 / 共 ${subs.length}` : `${subs.length} 个`);
      stat.append(dots, document.createTextNode(statText));
      hd.append(titleWrap, stat);
      card.appendChild(hd);

      const subModels = new Set(subs.map(a => a.model).filter(Boolean));
      const sharedSubModel = subs.length >= 2 && subModels.size === 1 ? Array.from(subModels)[0] : '';
      const subHeadNote = [cs?.title || '', sharedSubModel ? `模型 · ${sharedSubModel}` : ''].filter(Boolean).join(' · ');
      if (subHeadNote) card.appendChild(el('div', 'ic-sub', subHeadNote));
      if (cs && (cs.is_swarm || cs.edges > 0 || cs.messages > 0 || subs.length >= 1)) {
        const actRow = el('div', 'ic-acts');
        const bGraph = el('button', 'ic-btn primary');
        bGraph.type = 'button';
        bGraph.dataset.act = 'swarm';
        const lbl = cs.is_swarm && cs.messages
          ? `Swarm 协作图 & 留言板（${cs.messages}）`
          : (cs.messages && !cs.approx ? `协作拓扑 & 通信记录（${cs.messages}）` : (cs.is_swarm ? '查看 Swarm 协作图' : '查看协作拓扑 & 通信'));
        bGraph.append(ST.icon('swarm'), el('span', null, lbl));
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
      const maxSubCost = Math.max(0, ...subs.map(a => (typeof a.cost === 'number' && a.cost > 0 ? a.cost : 0)));
      const hasNested = subs.some(a => a.parent && subIdSet.has(a.parent));
      const stateRank = st => (st === 'running' ? 0 : (st === 'waiting' || st === 'open' || !st ? 1 : (st === 'finished' ? 2 : 3)));
      const orderedSubs = !hasNested
        ? [...subs].sort((a, b) => (stateRank(a.state) - stateRank(b.state)) || ((b.cost || 0) - (a.cost || 0)))
        : subs;
      const ul = el('ul', 'ag-list');
      for (const a of orderedSubs) {
        const li = el('li', a.parent && subIdSet.has(a.parent) ? 'child-ag' : null);
        const hasCost = typeof a.cost === 'number' && a.cost > 0;
        const meta = subagentMeta(a, { hideModel: !!sharedSubModel, hideCost: hasCost });
        const fullQ = subagentMeta(a);
        li.dataset.q = `${a.name} ${fullQ} ${a.id.slice(0, 8)}`.toLowerCase();
        const isTopCost = hasCost && maxSubCost > 0 && a.cost >= maxSubCost * 0.65;
        const item = el(ST.served ? 'a' : 'div', 'ag-row' + (a.state === 'running' ? ' run' : '') + (a.state === 'killed' ? ' off' : '') + (isTopCost ? ' top' : '') + (agentLiveId === a.id ? ' on' : ''));
        const ah = agentHue(a.name);
        item.style.setProperty('--ah', ah);
        if (ST.served) {
          item.href = '/agent/' + encodeURIComponent(a.id);
          item.dataset.agent = a.id;
        }
        const dot = el('i', dotClass(a.state));
        if (!a.state || a.state === 'waiting') dot.style.background = `hsl(${ah} 55% 55%)`;
        const infoBox = el('span', 'ns-info');
        infoBox.appendChild(el('b', null, a.name));
        if (meta) infoBox.appendChild(el('small', null, meta));
        item.append(dot, infoBox);
        if (hasCost) item.appendChild(el('span', 'ag-cost', ST.money(a.cost)));
        if (ST.served) item.appendChild(ST.icon('right'));
        if (hasCost && maxSubCost > 0) {
          const bar = el('i', 'ag-meter');
          bar.style.width = `calc((100% - 16px) * ${Math.max(0.05, a.cost / maxSubCost).toFixed(3)})`;
          item.appendChild(bar);
        }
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
        const dot = el('i', dotClass(pr.state));
        if (!pr.state || pr.state === 'waiting') dot.style.background = `hsl(${agentHue(pr.name)} 55% 55%)`;
        const sm = el('small');
        sm.appendChild(dirCountsFrag(pr.sent || 0, pr.recv || 0, pr.total || 0));
        a.append(dot, el('b', null, pr.name), sm);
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

  /* ---- 交互式 Swarm / 多代理 SVG 协作拓扑图（环形协作网 / 层级派生树双模式） ---- */

  const textWidthEst = (s, chPx) => {
    let w = 0;
    for (const ch of String(s || '')) w += ch.charCodeAt(0) > 255 ? chPx * 1.45 : chPx;
    return w;
  };
  const clipToBox = (box, tx, ty, pad = 3) => {
    const dx = tx - box.cx, dy = ty - box.cy;
    if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) return [box.cx, box.cy];
    const hw = box.w / 2 + pad, hh = box.h / 2 + pad;
    const s = Math.min(
      Math.abs(dx) > 0.01 ? hw / Math.abs(dx) : 1e9,
      Math.abs(dy) > 0.01 ? hh / Math.abs(dy) : 1e9,
    );
    return [box.cx + dx * s, box.cy + dy * s];
  };
  const quadPt = (sx, sy, cx, cy, ex, ey, t) => {
    const u = 1 - t;
    return [u * u * sx + 2 * u * t * cx + t * t * ex, u * u * sy + 2 * u * t * cy + t * t * ey];
  };
  const quadAngle = (sx, sy, cx, cy, ex, ey, t) => {
    const u = 1 - t;
    const tx = 2 * u * (cx - sx) + 2 * t * (ex - cx);
    const ty = 2 * u * (cy - sy) + 2 * t * (ey - cy);
    return Math.atan2(ty, tx) * 180 / Math.PI;
  };
  const layoutLabelGrp = (grp, lx, ly, deg, opts = {}) => {
    const compact = !!opts.compact;
    const h = compact ? 15 : 17;
    const bg = grp.firstChild, txtEl = grp.childNodes[1], arrEl = grp.childNodes[2];
    grp.setAttribute('transform', `translate(${lx.toFixed(1)},${ly.toFixed(1)})`);
    txtEl.textContent = '';
    if (opts.dual) {
      const { outN, inN } = opts.dual;
      if (outN > 0) txtEl.appendChild(ST.svg('tspan', { class: 'lbl-out' }, `发${outN}`));
      if (outN > 0 && inN > 0) txtEl.appendChild(ST.svg('tspan', { class: 'lbl-sep' }, '/'));
      if (inN > 0) txtEl.appendChild(ST.svg('tspan', { class: 'lbl-in' }, `收${inN}`));
      const plain = `${outN > 0 ? '发' + outN : ''}${outN > 0 && inN > 0 ? '/' : ''}${inN > 0 ? '收' + inN : ''}`;
      const totW = Math.max(30, Math.round(textWidthEst(plain, compact ? 5.6 : 6.4) + 12));
      bg.setAttribute('x', (-totW / 2).toFixed(1));
      bg.setAttribute('y', (-h / 2).toFixed(1));
      bg.setAttribute('width', totW);
      bg.setAttribute('height', h);
      bg.setAttribute('rx', (h / 2).toFixed(1));
      txtEl.setAttribute('x', '0');
      txtEl.setAttribute('y', compact ? '3.1' : '3.6');
      arrEl.setAttribute('display', 'none');
      return;
    }
    const labelStr = String(opts.text ?? grp.dataset.cnt ?? '');
    txtEl.textContent = labelStr;
    const showArr = opts.showArr !== false && grp.dataset.bidir !== '1';
    const numW = Math.max(12, Math.ceil(textWidthEst(labelStr, compact ? 5.8 : 6.7)));
    if (!showArr) {
      const totW = Math.round(numW + (compact ? 10 : 12));
      bg.setAttribute('x', (-totW / 2).toFixed(1));
      bg.setAttribute('y', (-h / 2).toFixed(1));
      bg.setAttribute('width', totW);
      bg.setAttribute('height', h);
      bg.setAttribute('rx', (h / 2).toFixed(1));
      txtEl.setAttribute('x', '0');
      txtEl.setAttribute('y', compact ? '3.1' : '3.6');
      arrEl.setAttribute('display', 'none');
      return;
    }
    const padX = compact ? 4.5 : 5.5, arrW = compact ? 8 : 9.5;
    const totW = Math.round(numW + arrW + padX * 2 + 2);
    bg.setAttribute('x', (-totW / 2).toFixed(1));
    bg.setAttribute('y', (-h / 2).toFixed(1));
    bg.setAttribute('width', totW);
    bg.setAttribute('height', h);
    bg.setAttribute('rx', (h / 2).toFixed(1));
    const rad = deg * Math.PI / 180;
    const ptsLeft = Math.cos(rad) < -0.25;
    const ax = ptsLeft ? (-totW / 2 + padX + 3.5) : (totW / 2 - padX - 3.5);
    const tx = ptsLeft ? (totW / 2 - padX - numW / 2) : (-totW / 2 + padX + numW / 2);
    txtEl.setAttribute('x', tx.toFixed(1));
    txtEl.setAttribute('y', compact ? '3.1' : '3.6');
    arrEl.removeAttribute('display');
    arrEl.setAttribute('transform', `translate(${ax.toFixed(1)},0) rotate(${deg.toFixed(1)})`);
  };

  const renderTopologySVG = (collab, opt = {}) => {
    const members = collab.members || [], edges = collab.edges || [];
    const compact = !!opt.compact;
    const mode = opt.mode === 'tree' ? 'tree' : 'ring';
    const sharedModel = opt.sharedModel || '';
    const byId = new Map(members.map(m => [m.id, m]));
    const pos = new Map();
    let W, H;

    const peerEdges = edges.filter(e => e.kind === 'peer' && byId.has(e.from) && byId.has(e.to) && e.from !== e.to);
    const spawnEdges = edges.filter(e => e.kind === 'spawn' && byId.has(e.from) && byId.has(e.to) && e.from !== e.to);

    const sentMap = new Map(), recvMap = new Map(), volMap = new Map();
    for (const e of peerEdges) {
      const c = e.count || 1;
      sentMap.set(e.from, (sentMap.get(e.from) || 0) + c);
      recvMap.set(e.to, (recvMap.get(e.to) || 0) + c);
      volMap.set(e.from, (volMap.get(e.from) || 0) + c);
      volMap.set(e.to, (volMap.get(e.to) || 0) + c);
    }
    const maxVol = Math.max(0, ...members.map(m => volMap.get(m.id) || 0));
    const maxCost = Math.max(0, ...members.map(m => (typeof m.cost === 'number' && m.cost > 0 ? m.cost : 0)));
    const hasTraffic = maxVol > 0;

    const subTextOf = m => {
      const s = sentMap.get(m.id) || 0, r = recvMap.get(m.id) || 0;
      if (hasTraffic && (s > 0 || r > 0)) {
        const parts = [];
        if (m.is_root) parts.push('主控');
        if (s > 0) parts.push(`发${s}`);
        if (r > 0) parts.push(`收${r}`);
        return parts.join(' · ');
      }
      if (!sharedModel && m.model) return m.model;
      if (typeof m.cost === 'number' && m.cost > 0) {
        return [ST.money(m.cost), m.role && m.role !== m.name ? m.role : ''].filter(Boolean).join(' · ');
      }
      if (m.role && m.role !== m.name) return m.role;
      return m.is_root ? '主控' : '';
    };

    const nMembers = members.length;
    const nodeH = compact ? 27 : (mode === 'ring' ? (nMembers > 14 ? 38 : 42) : 44);
    const nodeRx = compact ? 13.5 : (mode === 'ring' ? nodeH / 2 : 11);
    const calcNodeW = m => {
      if (compact) {
        const lbl = m.name.length > 12 ? m.name.slice(0, 11) + '…' : m.name;
        return Math.max(60, Math.min(106, Math.round(textWidthEst(lbl, 6.2) + 23)));
      }
      const lbl = m.name.length > 15 ? m.name.slice(0, 14) + '…' : m.name;
      const sub = subTextOf(m);
      const sl = sub.length > 22 ? sub.slice(0, 21) + '…' : sub;
      const base = Math.max(textWidthEst(lbl, 7.5) + 32, textWidthEst(sl, 5.9) + 28);
      return Math.max(m.is_root ? 128 : 112, Math.min(168, Math.round(base)));
    };
    const widths = new Map(members.map(m => [m.id, calcNodeW(m)]));
    const maxNW = Math.max(compact ? 76 : 128, ...Array.from(widths.values()));

    if (mode === 'ring') {
      const rootM = members.find(m => m.is_root) || members[0];
      const others = members.filter(m => m !== rootM);
      const n = members.length;
      if (n <= 1 && rootM) {
        W = compact ? 296 : 808;
        H = compact ? 136 : 210;
        const cx = W / 2, cy = H / 2, nw = widths.get(rootM.id);
        pos.set(rootM.id, { x: cx - nw / 2, y: cy - nodeH / 2, w: nw, h: nodeH, cx, cy, ang: -Math.PI / 2 });
      } else if (n === 2 && rootM && others[0]) {
        W = compact ? 296 : 808;
        H = compact ? 136 : 210;
        const cx = W / 2, padY = compact ? 16 : 28;
        const rw = widths.get(rootM.id), ow = widths.get(others[0].id);
        pos.set(rootM.id, { x: cx - rw / 2, y: padY, w: rw, h: nodeH, cx, cy: padY + nodeH / 2, ang: -Math.PI / 2 });
        pos.set(others[0].id, { x: cx - ow / 2, y: H - padY - nodeH, w: ow, h: nodeH, cx, cy: H - padY - nodeH / 2, ang: Math.PI / 2 });
      } else if (rootM) {
        // 精确全对无重叠椭圆半径求解：任意两节点保证横向或纵向严格留白，彻底消除顶/底与对角胶囊互压
        const ring = [rootM, ...others];
        const gapX = compact ? 7 : 10, gapY = compact ? 6 : 8;
        const padX = compact ? 8 : 18, padY = compact ? 10 : 18;
        const aspectK = compact ? 1.18 : 1.75;
        const baseRx = compact ? 96 : 310, baseRy = compact ? 84 : 150;
        const hh = nodeH + gapY;
        let reqRy = baseRy;
        for (let i = 0; i < n; i++) {
          const a1 = -Math.PI / 2 + (2 * Math.PI * i) / n;
          const wi = widths.get(ring[i].id);
          for (let j = i + 1; j < n; j++) {
            const a2 = -Math.PI / 2 + (2 * Math.PI * j) / n;
            const hw = (wi + widths.get(ring[j].id)) / 2 + gapX;
            const ux = Math.abs(Math.cos(a2) - Math.cos(a1)) * aspectK;
            const uy = Math.abs(Math.sin(a2) - Math.sin(a1));
            const sep = Math.max(ux / hw, uy / hh);
            if (sep > 1e-6) reqRy = Math.max(reqRy, 1 / sep);
          }
        }
        const ry = Math.ceil(reqRy);
        const rx = Math.max(baseRx, Math.ceil(ry * aspectK));
        let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
        const rawPts = ring.map((m, i) => {
          const ang = -Math.PI / 2 + (2 * Math.PI * i) / n;
          const mcx = rx * Math.cos(ang), mcy = ry * Math.sin(ang);
          const nw = widths.get(m.id);
          minX = Math.min(minX, mcx - nw / 2);
          maxX = Math.max(maxX, mcx + nw / 2);
          minY = Math.min(minY, mcy - nodeH / 2);
          maxY = Math.max(maxY, mcy + nodeH / 2);
          return { m, mcx, mcy, nw, ang };
        });
        W = Math.max(compact ? 304 : 808, Math.ceil(maxX - minX + padX * 2));
        H = Math.max(compact ? 216 : 376, Math.ceil(maxY - minY + padY * 2));
        const ox = (W - (maxX + minX)) / 2, oy = (H - (maxY + minY)) / 2;
        for (const pt of rawPts) {
          const mcx = pt.mcx + ox, mcy = pt.mcy + oy;
          pos.set(pt.m.id, { x: mcx - pt.nw / 2, y: mcy - nodeH / 2, w: pt.nw, h: nodeH, cx: mcx, cy: mcy, ang: pt.ang });
        }
      }
    } else {
      // 派生树（严格层级布局，无横向兄弟穿框）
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

      const rows = [], byLv = new Map();
      const maxPerRow = compact ? 3 : 5;
      for (const m of members) {
        const lv = level.get(m.id);
        if (!byLv.has(lv)) byLv.set(lv, []);
        byLv.get(lv).push(m);
      }
      for (const lv of Array.from(byLv.keys()).sort((a, b) => a - b)) {
        const arr = byLv.get(lv);
        for (let i = 0; i < arr.length; i += maxPerRow) rows.push(arr.slice(i, i + maxPerRow));
      }
      const gapX = compact ? 10 : 20, gapY = compact ? 38 : 56;
      const maxRowW = Math.max(
        compact ? 270 : 620,
        ...rows.map(r => r.reduce((acc, m) => acc + widths.get(m.id), 0) + Math.max(0, r.length - 1) * gapX + 24),
      );
      W = maxRowW;
      H = Math.max(compact ? 116 : 168, rows.length * nodeH + Math.max(0, rows.length - 1) * gapY + 32);
      rows.forEach((row, rIdx) => {
        const rowW = row.reduce((acc, m) => acc + widths.get(m.id), 0) + Math.max(0, row.length - 1) * gapX;
        let x = (W - rowW) / 2;
        const y = 16 + rIdx * (nodeH + gapY);
        for (const m of row) {
          const nw = widths.get(m.id);
          pos.set(m.id, { x, y, w: nw, h: nodeH, cx: x + nw / 2, cy: y + nodeH / 2, ang: 0 });
          x += nw + gapX;
        }
      });
    }

    const uid = Math.random().toString(36).slice(2, 7);
    const svgEl = ST.svg('svg', {
      class: 'sw-svg' + (compact ? ' compact' : '') + ' mode-' + mode,
      viewBox: `0 0 ${W} ${H}`,
      'data-uid': uid,
      role: 'img',
      'aria-label': mode === 'ring' ? '代理协作网络图' : '代理派生层级图',
    });
    const defs = ST.svg('defs');
    const mkArrow = (id, cls, sz) => {
      const mk = ST.svg('marker', {
        id, viewBox: '0 0 12 12', refX: 9.8, refY: 6,
        markerWidth: sz, markerHeight: sz, markerUnits: 'userSpaceOnUse', orient: 'auto-start-reverse',
      });
      mk.appendChild(ST.svg('path', { d: 'M1 1.6L11 6L1 10.4L3.5 6Z', class: cls }));
      return mk;
    };
    defs.append(
      mkArrow(`as-${uid}`, 'arr-spawn', compact ? 7 : 8.5),
      mkArrow(`ap-${uid}`, 'arr-peer', compact ? 8 : 10.5),
      mkArrow(`ao-${uid}`, 'arr-out', compact ? 9 : 12),
      mkArrow(`ai-${uid}`, 'arr-in', compact ? 9 : 12),
    );
    svgEl.appendChild(defs);

    const edgeG = ST.svg('g', { class: 'g-edges' });
    const flowG = ST.svg('g', { class: 'g-flows' });
    const hitG = ST.svg('g', { class: 'g-hits' });
    const lblG = ST.svg('g', { class: 'g-labels' });

    if (mode === 'tree') {
      for (const e of spawnEdges) {
        const a = pos.get(e.from), b = pos.get(e.to);
        if (!a || !b) continue;
        const x1 = a.cx, y1 = a.y + a.h, x2 = b.cx, y2 = b.y;
        const my = (y1 + y2) / 2;
        const dStr = `M${x1.toFixed(1)},${y1.toFixed(1)} C${x1.toFixed(1)},${my.toFixed(1)} ${x2.toFixed(1)},${my.toFixed(1)} ${x2.toFixed(1)},${(y2 - 3).toFixed(1)}`;
        edgeG.appendChild(ST.svg('path', {
          d: dStr, class: 'g-spawn', 'data-from': e.from, 'data-to': e.to, 'marker-end': `url(#as-${uid})`,
        }));
      }
    } else {
      const peerPairs = new Set(peerEdges.map(e => [e.from, e.to].sort().join('\0')));
      for (const e of spawnEdges) {
        const pk = [e.from, e.to].sort().join('\0');
        if (peerPairs.has(pk)) continue;
        const a = pos.get(e.from), b = pos.get(e.to);
        if (!a || !b) continue;
        const [sx, sy] = clipToBox(a, b.cx, b.cy, 3);
        const [ex, ey] = clipToBox(b, a.cx, a.cy, 6);
        edgeG.appendChild(ST.svg('path', {
          d: `M${sx.toFixed(1)},${sy.toFixed(1)} L${ex.toFixed(1)},${ey.toFixed(1)}`,
          class: 'g-spawn faint', 'data-from': e.from, 'data-to': e.to, 'marker-end': `url(#as-${uid})`,
        }));
      }

      // 统一全端（Codex / Gemini Swarm / Claude，全屏与缩略一致）单弦双向表达：每对代理仅画 1 条干净直弦，聚焦时双色对向箭头 + 发X/收Y 胶囊
      const drawList = [];
      const byPair = new Map();
      for (const e of peerEdges) {
        const [u, v] = [e.from, e.to].sort();
        const k = u + '\0' + v;
        let rec = byPair.get(k);
        if (!rec) { rec = { a: u, b: v, ab: 0, ba: 0 }; byPair.set(k, rec); }
        if (e.from === u) rec.ab += e.count || 1;
        else rec.ba += e.count || 1;
      }
      for (const r of byPair.values()) {
        const forward = r.ab >= r.ba;
        drawList.push({
          from: forward ? r.a : r.b,
          to: forward ? r.b : r.a,
          count: r.ab + r.ba,
          bidir: r.ab > 0 && r.ba > 0,
          ab: forward ? r.ab : r.ba,
          ba: forward ? r.ba : r.ab,
        });
      }

      // 按通信量升序绘制边，确保粗壮的核心主干始终压在淡细次级连线之上（painter's order）
      drawList.sort((a, b) => a.count - b.count);
      const maxCnt = Math.max(1, ...drawList.map(d => d.count));
      const descCounts = drawList.map(d => d.count).sort((a, b) => b - a);
      const topCut = descCounts[Math.min(5, descCounts.length - 1)] || 1;
      const hideIdleLabels = compact && drawList.length > 5;

      const geomList = [];
      for (const item of drawList) {
        const a = pos.get(item.from), b = pos.get(item.to);
        if (!a || !b) continue;
        const srcPad = item.bidir ? (compact ? 6.5 : 8.5) : (compact ? 3 : 4);
        const dstPad = compact ? 6.5 : 9;
        const [sx, sy] = clipToBox(a, b.cx, b.cy, srcPad);
        const [ex, ey] = clipToBox(b, a.cx, a.cy, dstPad);
        const cx = (sx + ex) / 2, cy = (sy + ey) / 2;
        const ratio = item.count / maxCnt;
        const wRatio = Math.pow(ratio, 0.56);
        const sw = compact ? (0.75 + wRatio * 2.05) : (0.75 + wRatio * 3.05);
        const idleOp = compact ? (0.16 + wRatio * 0.64) : (0.14 + wRatio * 0.68);
        const dStr = `M${sx.toFixed(1)},${sy.toFixed(1)} L${ex.toFixed(1)},${ey.toFixed(1)}`;
        const attrs = {
          d: dStr,
          class: 'g-peer',
          'data-from': item.from,
          'data-to': item.to,
          'data-cnt': String(item.count),
          'data-ab': String(item.ab),
          'data-ba': String(item.ba),
          'data-bidir': item.bidir ? '1' : '0',
          style: `stroke-width:${sw.toFixed(2)};--io:${idleOp.toFixed(2)}`,
          'marker-end': `url(#ap-${uid})`,
        };
        if (item.bidir) attrs['marker-start'] = `url(#ap-${uid})`;
        const path = ST.svg('path', attrs);
        edgeG.appendChild(path);

        if (!item.bidir) {
          flowG.appendChild(ST.svg('path', {
            d: dStr,
            class: 'g-flow',
            'data-from': item.from,
            'data-to': item.to,
          }));
        }

        const fn = byId.get(item.from)?.name || item.from, tn = byId.get(item.to)?.name || item.to;
        const tipStr = item.bidir
          ? `${fn} ↔ ${tn}：共 ${item.count} 条对话（${fn}→${tn} ${item.ab} · ${tn}→${fn} ${item.ba}）· 点击筛选`
          : `${fn} → ${tn}：${item.count} 条对话 · 点击筛选`;
        const hitPath = ST.svg('path', {
          d: dStr,
          class: 'g-hit',
          'data-from': item.from,
          'data-to': item.to,
        });
        hitPath.appendChild(ST.svg('title', null, tipStr));
        hitPath.onmouseenter = () => opt.onEdgeHover?.(item);
        hitPath.onmouseleave = () => opt.onEdgeHover?.(null);
        hitPath.onclick = () => opt.onEdgeClick?.(item);
        hitG.appendChild(hitPath);

        const tierCls = hideIdleLabels
          ? 'auto-hide'
          : (ratio >= 0.25 || item.count >= topCut ? 'tier-hi' : (ratio >= 0.08 || drawList.length <= 10 ? 'tier-mid' : 'auto-hide'));
        geomList.push({ item, sx, sy, cx, cy, ex, ey, tierCls, tipStr });
      }

      // 高权重主干标签胶囊优先占坑（居中对齐直弦，自动避让已放置标签与沿途节点胶囊）
      const nodeBoxes = Array.from(pos.values());
      const hitsNodeBox = (px, py, hw, hh) => nodeBoxes.some(b =>
        px + hw > b.x - 3 && px - hw < b.x + b.w + 3 && py + hh > b.y - 3 && py - hh < b.y + b.h + 3);
      const placedLbls = [];
      const pickClearLabelPt = (sx, sy, cx, cy, ex, ey, baseT, reserve) => {
        const cands = [baseT, 0.38, 0.62, 0.30, 0.70, 0.24, 0.76, 0.18, 0.82];
        const hw = compact ? 16 : 20, hh = compact ? 8 : 9.5;
        let lblClearFallback = null;
        for (const t of cands) {
          const [px, py] = quadPt(sx, sy, cx, cy, ex, ey, t);
          if (placedLbls.some(([ox, oy]) => Math.abs(px - ox) < 44 && Math.abs(py - oy) < 20)) continue;
          if (!hitsNodeBox(px, py, hw, hh)) {
            if (reserve) placedLbls.push([px, py]);
            return [px, py, t];
          }
          if (!lblClearFallback) lblClearFallback = [px, py, t];
        }
        const picked = lblClearFallback || [...quadPt(sx, sy, cx, cy, ex, ey, baseT), baseT];
        if (reserve) placedLbls.push([picked[0], picked[1]]);
        return picked;
      };
      const lblElems = new Array(geomList.length);
      for (let idx = geomList.length - 1; idx >= 0; idx--) {
        const g = geomList[idx], it = g.item;
        const baseT = 0.50;
        const reserve = g.tierCls !== 'auto-hide';
        const [lx, ly, usedT] = reserve
          ? pickClearLabelPt(g.sx, g.sy, g.cx, g.cy, g.ex, g.ey, baseT, true)
          : [...quadPt(g.sx, g.sy, g.cx, g.cy, g.ex, g.ey, baseT), baseT];
        const deg = quadAngle(g.sx, g.sy, g.cx, g.cy, g.ex, g.ey, usedT);
        const lgrp = ST.svg('g', {
          class: 'g-lgrp ' + g.tierCls,
          'data-from': it.from,
          'data-to': it.to,
          'data-cnt': String(it.count),
          'data-ab': String(it.ab),
          'data-ba': String(it.ba),
          'data-bidir': it.bidir ? '1' : '0',
          'data-t': usedT.toFixed(2),
          'data-sx': g.sx.toFixed(1), 'data-sy': g.sy.toFixed(1),
          'data-cx': g.cx.toFixed(1), 'data-cy': g.cy.toFixed(1),
          'data-ex': g.ex.toFixed(1), 'data-ey': g.ey.toFixed(1),
        });
        lgrp.append(
          ST.svg('rect', { class: 'g-lbg' }),
          ST.svg('text', { class: 'g-lbl', 'text-anchor': 'middle' }),
          ST.svg('path', { class: 'g-larr', d: compact ? 'M-3,-2.3L3.2,0L-3,2.3L-1.2,0Z' : 'M-3.5,-2.7L3.8,0L-3.5,2.7L-1.4,0Z' }),
          ST.svg('title', null, g.tipStr),
        );
        layoutLabelGrp(lgrp, lx, ly, deg, { compact, text: String(it.count) });
        lgrp.onmouseenter = () => opt.onEdgeHover?.(it);
        lgrp.onmouseleave = () => opt.onEdgeHover?.(null);
        lgrp.onclick = () => opt.onEdgeClick?.(it);
        lblElems[idx] = lgrp;
      }
      for (const lt of lblElems) if (lt) lblG.appendChild(lt);
    }
    svgEl.append(edgeG, flowG, hitG);
    svgEl._nodeBoxes = Array.from(pos.values());

    const nodeG = ST.svg('g', { class: 'g-nodes' });
    for (const m of members) {
      const p = pos.get(m.id);
      if (!p) continue;
      const hue = agentHue(m.name);
      const isInactive = m.state === 'killed' || m.state === 'finished';
      const vol = volMap.get(m.id) || 0;
      const share = m.is_root ? 1 : (hasTraffic ? (vol / maxVol) : (maxCost > 0 ? (m.cost || 0) / maxCost : 0.5));
      const isSel = opt.selected === m.id || (opt.selectedPair && (opt.selectedPair[0] === m.id || opt.selectedPair[1] === m.id));
      const g = ST.svg('g', {
        class: 'g-node' + (m.is_root ? ' root' : '') + (isSel ? ' sel' : '') + (m.state === 'running' ? ' run' : '') + (isInactive ? ' off' : ''),
        'data-mid': m.id,
        style: `--nh:${hue};--na:${Math.max(0.22, Math.min(1, share)).toFixed(2)}`,
      });
      g.appendChild(ST.svg('rect', { x: p.x.toFixed(1), y: p.y.toFixed(1), width: p.w, height: p.h, rx: nodeRx, class: 'npill' }));
      if ((hasTraffic || maxCost > 0) && share > 0) {
        const mPad = compact ? 10 : 19;
        const barMaxW = Math.max(12, p.w - mPad * 2);
        const barW = Math.max(4, Math.round(barMaxW * Math.min(1, share)));
        const barH = compact ? 2 : 2.2;
        const barY = p.y + p.h - (compact ? 4 : (p.h <= 38 ? 4.0 : 4.8));
        g.appendChild(ST.svg('rect', { x: (p.x + mPad).toFixed(1), y: barY.toFixed(1), width: barMaxW, height: barH, rx: 1.2, class: 'nbar-bg' }));
        g.appendChild(ST.svg('rect', { x: (p.x + mPad).toFixed(1), y: barY.toFixed(1), width: barW, height: barH, rx: 1.2, class: 'nbar' }));
      }
      if (compact) {
        const lbl = m.name.length > 12 ? m.name.slice(0, 11) + '…' : m.name;
        g.appendChild(ST.svg('circle', { cx: (p.x + 11).toFixed(1), cy: (p.y + p.h / 2 - 0.5).toFixed(1), r: 3.1, class: 'ndot ' + (m.state || '') }));
        g.appendChild(ST.svg('text', { x: (p.x + 19).toFixed(1), y: (p.y + p.h / 2 + 3.2).toFixed(1), class: 'nname' }, lbl));
      } else {
        const lbl = m.name.length > 15 ? m.name.slice(0, 14) + '…' : m.name;
        const s = sentMap.get(m.id) || 0, r = recvMap.get(m.id) || 0;
        const hasDirSub = hasTraffic && (s > 0 || r > 0);
        const plainSub = hasDirSub ? '' : subTextOf(m);
        const hasSub = hasDirSub || !!plainSub;
        const slim = p.h <= 38;
        const dotY = hasSub ? (slim ? 12.8 : 14.5) : (p.h / 2 - 1);
        const nameY = hasSub ? (slim ? 16.2 : 18) : (p.h / 2 + 3);
        const subY = slim ? 28.6 : 31.5;
        g.appendChild(ST.svg('circle', { cx: (p.x + 15).toFixed(1), cy: (p.y + dotY).toFixed(1), r: 3.5, class: 'ndot ' + (m.state || '') }));
        g.appendChild(ST.svg('text', { x: (p.x + 24).toFixed(1), y: (p.y + nameY).toFixed(1), class: 'nname' }, lbl));
        if (hasDirSub) {
          const stEl = ST.svg('text', { x: (p.x + 24).toFixed(1), y: (p.y + subY).toFixed(1), class: 'nsub' });
          let sep = false;
          if (m.is_root) { stEl.appendChild(ST.svg('tspan', null, '主控')); sep = true; }
          if (s > 0) {
            if (sep) stEl.appendChild(ST.svg('tspan', null, ' · '));
            stEl.appendChild(ST.svg('tspan', { class: 'n-out' }, `发${s}`));
            sep = true;
          }
          if (r > 0) {
            if (sep) stEl.appendChild(ST.svg('tspan', null, ' '));
            stEl.appendChild(ST.svg('tspan', { class: 'n-in' }, `收${r}`));
          }
          g.appendChild(stEl);
        } else if (plainSub) {
          const sl = plainSub.length > 22 ? plainSub.slice(0, 21) + '…' : plainSub;
          g.appendChild(ST.svg('text', { x: (p.x + 24).toFixed(1), y: (p.y + subY).toFixed(1), class: 'nsub' }, sl));
        }
      }
      const sCnt = sentMap.get(m.id) || 0, rCnt = recvMap.get(m.id) || 0;
      g.appendChild(ST.svg('title', null, [
        m.name, m.role, m.model,
        (sCnt || rCnt) ? `发出 ${sCnt} · 收到 ${rCnt}` : '',
        ST.agentState(m.state), m.cost ? ST.money(m.cost) : '',
      ].filter(Boolean).join(' · ')));
      g.onclick = () => opt.onSelect?.(m);
      g.ondblclick = () => { if (m.aid && ST.served) openAgent(m.aid, false); };
      g.onmouseenter = () => opt.onHover?.(m.id);
      g.onmouseleave = () => opt.onHover?.('');
      nodeG.appendChild(g);
    }
    svgEl.append(nodeG, lblG);
    return svgEl;
  };

  const applySvgFocus = (svgRoot, focus) => {
    if (!svgRoot) return;
    const uid = svgRoot.dataset.uid || '';
    const compact = svgRoot.classList.contains('compact');
    const activeNodes = new Set();
    if (focus?.type === 'node' && focus.id) activeNodes.add(focus.id);
    if (focus?.type === 'pair') { activeNodes.add(focus.a); activeNodes.add(focus.b); }

    for (const p of $$('.g-edges path', svgRoot)) {
      const isPeer = p.classList.contains('g-peer');
      const isBidir = p.dataset.bidir === '1';
      p.classList.remove('dim', 'hot', 'hot-out', 'hot-in', 'hot-bi');
      if (!focus) {
        if (isPeer) {
          p.setAttribute('marker-end', `url(#ap-${uid})`);
          if (isBidir) p.setAttribute('marker-start', `url(#ap-${uid})`);
          else p.removeAttribute('marker-start');
        } else {
          p.setAttribute('marker-end', `url(#as-${uid})`);
        }
        continue;
      }
      let dir = '';
      if (focus.type === 'node') {
        const fid = focus.id;
        if (p.dataset.from === fid || p.dataset.to === fid) {
          activeNodes.add(p.dataset.from);
          activeNodes.add(p.dataset.to);
          if (isBidir) {
            dir = 'bi';
          } else {
            dir = p.dataset.from === fid ? 'out' : 'in';
          }
        }
      } else if (focus.type === 'pair') {
        if (p.dataset.from === focus.a && p.dataset.to === focus.b) dir = isBidir ? 'bi' : 'out';
        else if (p.dataset.from === focus.b && p.dataset.to === focus.a) dir = isBidir ? 'bi' : 'in';
      }
      if (!dir) {
        p.classList.add('dim');
        if (isPeer) {
          p.setAttribute('marker-end', `url(#ap-${uid})`);
          if (isBidir) p.setAttribute('marker-start', `url(#ap-${uid})`);
        }
      } else if (dir === 'bi') {
        p.classList.add('hot-bi');
        const fid = focus.type === 'node' ? focus.id : focus.a;
        // 合并双向弦聚焦时：指向对端的箭头为暖色（发出），指向自己的箭头为冷色（收到）
        if (p.dataset.from === fid) {
          p.setAttribute('marker-end', `url(#ao-${uid})`);
          p.setAttribute('marker-start', `url(#ai-${uid})`);
        } else {
          p.setAttribute('marker-end', `url(#ai-${uid})`);
          p.setAttribute('marker-start', `url(#ao-${uid})`);
        }
      } else {
        const cls = dir === 'out' ? 'hot-out' : 'hot-in';
        const mk = dir === 'out' ? `url(#ao-${uid})` : `url(#ai-${uid})`;
        p.classList.add(cls);
        p.setAttribute('marker-end', mk);
      }
    }

    for (const fp of $$('.g-flows .g-flow', svgRoot)) {
      fp.classList.remove('hot-out', 'hot-in');
      if (!focus) continue;
      if (focus.type === 'node') {
        if (fp.dataset.from === focus.id) fp.classList.add('hot-out');
        else if (fp.dataset.to === focus.id) fp.classList.add('hot-in');
      } else if (focus.type === 'pair') {
        if (fp.dataset.from === focus.a && fp.dataset.to === focus.b) fp.classList.add('hot-out');
        else if (fp.dataset.from === focus.b && fp.dataset.to === focus.a) fp.classList.add('hot-in');
      }
    }

    const nodeBoxes = svgRoot._nodeBoxes || [];
    const hitsNodeBox = (px, py, hw, hh) => nodeBoxes.some(b =>
      px + hw > b.x - 2 && px - hw < b.x + b.w + 2 && py + hh > b.y - 2 && py - hh < b.y + b.h + 2);
    const placedFocus = [];
    const pickFocusPt = (grp, cands, isDual) => {
      const sx = +grp.dataset.sx, sy = +grp.dataset.sy, cx = +grp.dataset.cx, cy = +grp.dataset.cy, ex = +grp.dataset.ex, ey = +grp.dataset.ey;
      const minDx = isDual ? (compact ? 62 : 76) : (compact ? 42 : 54);
      const minDy = compact ? 18 : 22;
      const hw = isDual ? (compact ? 29 : 35) : (compact ? 19 : 24);
      const hh = compact ? 8 : 9.5;
      let lblClearFallback = null;
      for (const t of cands) {
        const [px, py] = quadPt(sx, sy, cx, cy, ex, ey, t);
        if (placedFocus.some(([ox, oy]) => Math.abs(px - ox) < minDx && Math.abs(py - oy) < minDy)) continue;
        if (!hitsNodeBox(px, py, hw, hh)) {
          placedFocus.push([px, py]);
          return [px, py, quadAngle(sx, sy, cx, cy, ex, ey, t)];
        }
        if (!lblClearFallback) lblClearFallback = [px, py, quadAngle(sx, sy, cx, cy, ex, ey, t)];
      }
      const picked = lblClearFallback || [...quadPt(sx, sy, cx, cy, ex, ey, cands[0]), quadAngle(sx, sy, cx, cy, ex, ey, cands[0])];
      placedFocus.push([picked[0], picked[1]]);
      return picked;
    };

    const lgrps = $$('.g-labels .g-lgrp', svgRoot).reverse();
    for (const grp of lgrps) {
      grp.classList.remove('dim', 'hot', 'hot-out', 'hot-in', 'hot-bi');
      if (!focus) {
        if (grp.dataset.sx) {
          const t0 = +(grp.dataset.t || 0.50);
          const [lx, ly] = quadPt(+grp.dataset.sx, +grp.dataset.sy, +grp.dataset.cx, +grp.dataset.cy, +grp.dataset.ex, +grp.dataset.ey, t0);
          const deg0 = quadAngle(+grp.dataset.sx, +grp.dataset.sy, +grp.dataset.cx, +grp.dataset.cy, +grp.dataset.ex, +grp.dataset.ey, t0);
          layoutLabelGrp(grp, lx, ly, deg0, { compact, text: grp.dataset.cnt });
        }
        continue;
      }
      const isBidir = grp.dataset.bidir === '1';
      let dir = '', cands = [0.50, 0.38, 0.62, 0.30, 0.70, 0.44, 0.56], dual = null;
      if (focus.type === 'node') {
        const fid = focus.id;
        if (grp.dataset.from === fid || grp.dataset.to === fid) {
          if (isBidir) {
            const mySent = grp.dataset.from === fid ? (+grp.dataset.ab || 0) : (+grp.dataset.ba || 0);
            const myRecv = grp.dataset.from === fid ? (+grp.dataset.ba || 0) : (+grp.dataset.ab || 0);
            dir = 'bi';
            dual = { outN: mySent, inN: myRecv };
          } else {
            dir = grp.dataset.from === fid ? 'out' : 'in';
          }
        }
      } else if (focus.type === 'pair') {
        if (grp.dataset.from === focus.a && grp.dataset.to === focus.b) {
          if (isBidir) { dir = 'bi'; dual = { outN: +grp.dataset.ab || 0, inN: +grp.dataset.ba || 0 }; }
          else dir = 'out';
        } else if (grp.dataset.from === focus.b && grp.dataset.to === focus.a) {
          if (isBidir) { dir = 'bi'; dual = { outN: +grp.dataset.ba || 0, inN: +grp.dataset.ab || 0 }; }
          else dir = 'in';
        }
      }
      if (!dir) {
        grp.classList.add('dim');
      } else {
        grp.classList.add(dir === 'bi' ? 'hot-bi' : (dir === 'out' ? 'hot-out' : 'hot-in'));
        if (grp.dataset.sx) {
          const [lx, ly, deg] = pickFocusPt(grp, cands, !!dual);
          const oneWayText = dir === 'out' ? `发${grp.dataset.cnt}` : `收${grp.dataset.cnt}`;
          layoutLabelGrp(grp, lx, ly, deg, dual ? { compact, dual } : { compact, text: oneWayText });
        }
      }
    }

    const primaryIds = new Set();
    if (focus?.type === 'node' && focus.id) primaryIds.add(focus.id);
    if (focus?.type === 'pair') { primaryIds.add(focus.a); primaryIds.add(focus.b); }
    const nodeG = $('.g-nodes', svgRoot);
    const raiseLater = [];
    for (const gn of $$('.g-nodes .g-node', svgRoot)) {
      const mid = gn.dataset.mid;
      gn.classList.toggle('dim', !!focus && !activeNodes.has(mid));
      if (focus && (primaryIds.has(mid) || gn.classList.contains('sel'))) raiseLater.push(gn);
    }
    if (nodeG) for (const gn of raiseLater) nodeG.appendChild(gn);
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

  let lastCollabState = { page: '', selected: '', pair: null, mode: '', hideInactive: null };

  const renderCollabView = (host, collab, opt = {}) => {
    host.textContent = '';
    const compact = !!opt.compact;
    const curPage = ST.body.dataset.page || '';
    const members = collab?.members || [], edges = collab?.edges || [], msgs = collab?.messages || [], threads = collab?.threads || [];
    if (!members.length && !msgs.length) {
      host.appendChild(el('p', 'empty', '当前会话暂无多代理协作记录。'));
      return;
    }
    const nameOf = new Map(members.map(m => [m.id, m.name]));
    const aidOf = new Map(members.map(m => [m.id, m.aid]));
    const peerEdgesAll = edges.filter(e => e.kind === 'peer' && e.from !== e.to);
    const hasPeers = peerEdgesAll.length > 0;

    // 预建精确有向边索引与全网主干通道排名（O(E)，零重算）
    const dirCnt = new Map();
    const pairTotals = new Map();
    for (const e of peerEdgesAll) {
      const c = e.count || 1;
      dirCnt.set(`${e.from}\0${e.to}`, (dirCnt.get(`${e.from}\0${e.to}`) || 0) + c);
      const [u, v] = [e.from, e.to].sort();
      const pk = `${u}\0${v}`;
      let rec = pairTotals.get(pk);
      if (!rec) { rec = { a: u, b: v, ab: 0, ba: 0, total: 0 }; pairTotals.set(pk, rec); }
      if (e.from === u) rec.ab += c; else rec.ba += c;
      rec.total += c;
    }
    const allArteries = Array.from(pairTotals.values())
      .map(r => (r.ab >= r.ba ? { a: r.a, b: r.b, ab: r.ab, ba: r.ba, total: r.total } : { a: r.b, b: r.a, ab: r.ba, ba: r.ab, total: r.total }))
      .sort((x, y) => y.total - x.total);

    const samePair = (p1, p2) => !!(p1 && p2 && ((p1[0] === p2[0] && p1[1] === p2[1]) || (p1[0] === p2[1] && p1[1] === p2[0])));

    const peerDeg = new Map(), msgCnt = new Map();
    for (const e of peerEdgesAll) {
      peerDeg.set(e.from, (peerDeg.get(e.from) || 0) + (e.count || 1));
      peerDeg.set(e.to, (peerDeg.get(e.to) || 0) + (e.count || 1));
    }
    for (const msg of msgs) {
      msgCnt.set(msg.from, (msgCnt.get(msg.from) || 0) + 1);
      for (const t of (msg.to || [])) msgCnt.set(t, (msgCnt.get(t) || 0) + 1);
    }
    const isMemberInactive = m => !m.is_root && (m.state === 'killed' || (m.state === 'finished' && !(peerDeg.get(m.id) || 0) && !(msgCnt.get(m.id) || 0)));
    const inactiveCount = members.filter(isMemberInactive).length;
    const activeNonRoot = members.filter(m => !m.is_root && !isMemberInactive(m)).length;
    const hasInactive = inactiveCount > 0;
    const scoreOf = m => (m.is_root ? 1e6 : 0) + (m.state === 'running' ? 1e5 : 0) + (m.state === 'waiting' ? 5e4 : 0)
      + (peerDeg.get(m.id) || 0) * 100 + (msgCnt.get(m.id) || 0) * 10 + (m.state !== 'killed' ? 5 : 0);

    let selected = (opt.selected && nameOf.has(opt.selected)) ? opt.selected : '';
    let selectedPair = (opt.pair && nameOf.has(opt.pair[0]) && nameOf.has(opt.pair[1])) ? opt.pair : null;
    if (selectedPair) selected = '';
    let hoveredNode = '';
    let hoveredEdge = null;
    let graphMode = opt.mode || (hasPeers || members.length >= 3 ? 'ring' : 'tree');
    // Swarm 存在活跃成员时默认隐藏 killed / 静默结束节点，全员历史归档时自动保留完整图谱
    let hideInactive = opt.hideInactive != null ? !!opt.hideInactive : (hasInactive && activeNonRoot > 0);
    let showAllNodes = false;
    let curVisIds = new Set(members.map(m => m.id));
    const isMsgEnc = m => !!(m?.enc || /^（(?:该条代理消息|Codex 已加密)/.test(String(m?.text || '')));
    const encTotal = msgs.filter(isMsgEnc).length;
    const plainTotal = msgs.length - encTotal;
    let plainOnly = encTotal > 0 && plainTotal > 0;
    let msgDir = 'all';       // all | out | in
    let msgQuery = '';
    let msgLimit = compact ? 40 : 100;
    const nodeCap = compact ? 12 : 24;

    const saveViewState = () => {
      lastCollabState = {
        page: curPage,
        selected,
        pair: selectedPair ? [...selectedPair] : null,
        mode: graphMode,
        hideInactive,
      };
    };
    saveViewState();

    const uniqModels = new Set(members.map(m => m.model).filter(Boolean));
    const sharedModel = members.length >= 2 && uniqModels.size === 1 ? Array.from(uniqModels)[0] : '';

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

    const ctrlBar = el('div', 'sw-ctrl');
    const modeSeg = el('div', 'sw-seg');
    const bRing = el('button', null, '协作网');
    const bTree = el('button', null, '派生树');
    bRing.type = bTree.type = 'button';
    bRing.dataset.gm = 'ring';
    bTree.dataset.gm = 'tree';
    modeSeg.append(bRing, bTree);
    ctrlBar.appendChild(modeSeg);
    let bHide = null;
    if (hasInactive) {
      bHide = el('button', 'sw-tog', '仅看活跃');
      bHide.type = 'button';
      ctrlBar.appendChild(bHide);
    }
    if (sharedModel) {
      ctrlBar.appendChild(el('span', 'sw-model-tag', `模型 · ${sharedModel}`));
    }

    const graphCapBar = el('div', 'sw-cap');
    const graphBox = el('div', 'sw-graph');
    const breakdownBox = el('div', 'sw-breakdown');
    const legend = el('div', 'sw-leg');
    const boardHost = el('div', 'sw-feed');
    let curSvg = null;

    const currentFocus = () => {
      if (hoveredEdge) return { type: 'pair', a: hoveredEdge.from, b: hoveredEdge.to };
      if (hoveredNode) return { type: 'node', id: hoveredNode };
      if (selectedPair) return { type: 'pair', a: selectedPair[0], b: selectedPair[1] };
      if (selected) return { type: 'node', id: selected };
      return null;
    };

    const paintLegend = focus => {
      legend.textContent = '';
      const left = el('span', 'sw-leg-l');
      if (graphMode === 'tree') {
        left.appendChild(el('span', 'leg-spawn', '实线箭头：父代理派生子代理'));
      } else if (focus?.type === 'node') {
        const nm = nameOf.get(focus.id) || focus.id;
        left.append(
          el('span', 'leg-out', `发出（${nm} → 对方）`),
          el('span', 'leg-in', `收到（对方 → ${nm}）`),
        );
      } else if (focus?.type === 'pair') {
        const na = nameOf.get(focus.a) || focus.a, nb = nameOf.get(focus.b) || focus.b;
        left.append(
          el('span', 'leg-out', `${na} → ${nb}`),
          el('span', 'leg-in', `${nb} → ${na}`),
        );
      } else {
        left.appendChild(el('span', 'leg-peer', compact
          ? '双端箭头 = 双向 · 粗细 = 频次（悬停看发/收）'
          : '双端箭头 = 双向对话 · 粗细深浅 = 对话频次（悬停节点查看发/收明细）'));
      }
      legend.append(left, el('span', 'leg-hint', '单击节点或连线筛选 · 双击读对话'));
    };

    const paintBreakdown = focus => {
      breakdownBox.textContent = '';
      if (!hasPeers || graphMode === 'tree') {
        breakdownBox.hidden = true;
        return;
      }
      breakdownBox.hidden = false;
      if (focus?.type === 'pair') {
        const na = nameOf.get(focus.a) || focus.a, nb = nameOf.get(focus.b) || focus.b;
        const ab = dirCnt.get(`${focus.a}\0${focus.b}`) || 0;
        const ba = dirCnt.get(`${focus.b}\0${focus.a}`) || 0;
        const row = el('div', 'sw-bd-pair');
        row.appendChild(el('span', 'sw-bd-h', `${na} ↔ ${nb}（共 ${ab + ba} 条）`));
        if (ab > 0) row.appendChild(el('span', 'd-out', `${na} → ${nb}：${ab}`));
        if (ba > 0) row.appendChild(el('span', 'd-in', `${nb} → ${na}：${ba}`));
        row.appendChild(el('span', 'sp-tip', selectedPair && samePair(selectedPair, [focus.a, focus.b]) ? '已锁定此对话对' : '单击连线筛选此对话对'));
        breakdownBox.appendChild(row);
        return;
      }
      if (focus?.type === 'node') {
        const fid = focus.id, nm = nameOf.get(fid) || fid;
        const partners = [];
        let totOut = 0, totIn = 0;
        for (const m of members) {
          if (m.id === fid || !curVisIds.has(m.id)) continue;
          const s = dirCnt.get(`${fid}\0${m.id}`) || 0;
          const r = dirCnt.get(`${m.id}\0${fid}`) || 0;
          if (s || r) {
            totOut += s; totIn += r;
            partners.push({ id: m.id, name: m.name, s, r, total: s + r });
          }
        }
        partners.sort((a, b) => b.total - a.total);
        const hd = el('span', 'sw-bd-h');
        hd.append(el('span', null, nm), el('small', null, `共 ${totOut + totIn}`), dirCountsFrag(totOut, totIn, 0));
        breakdownBox.appendChild(hd);
        if (!partners.length) {
          breakdownBox.appendChild(el('span', 'd-mut', '暂无对等通信记录'));
          return;
        }
        for (const pt of partners.slice(0, compact ? 5 : 10)) {
          const btn = el('button', 'sw-bd-chip');
          btn.type = 'button';
          btn.title = `筛选 ${nm} 与 ${pt.name} 的全部往来（发出 ${pt.s} · 收到 ${pt.r}）`;
          const dot = el('i');
          dot.style.background = `hsl(${agentHue(pt.name)} 56% 54%)`;
          btn.append(dot, el('b', null, pt.name), dirCountsFrag(pt.s, pt.r, pt.total));
          btn.onmouseenter = () => {
            applySvgFocus(curSvg, { type: 'pair', a: fid, b: pt.id });
            paintLegend({ type: 'pair', a: fid, b: pt.id });
          };
          btn.onmouseleave = () => {
            const f = currentFocus();
            applySvgFocus(curSvg, f);
            paintLegend(f);
          };
          btn.onclick = () => {
            selected = '';
            selectedPair = [fid, pt.id];
            hoveredNode = '';
            hoveredEdge = null;
            msgDir = 'all';
            msgLimit = compact ? 40 : 100;
            saveViewState();
            paintGraph();
            paintFeed();
          };
          breakdownBox.appendChild(btn);
        }
        return;
      }
      const visArteries = allArteries.filter(r => curVisIds.has(r.a) && curVisIds.has(r.b)).slice(0, compact ? 3 : 4);
      if (!visArteries.length) {
        breakdownBox.hidden = true;
        return;
      }
      breakdownBox.appendChild(el('span', 'sw-bd-h', '主干通道'));
      for (const art of visArteries) {
        const na = nameOf.get(art.a) || art.a, nb = nameOf.get(art.b) || art.b;
        const btn = el('button', 'sw-bd-chip');
        btn.type = 'button';
        btn.title = `${na} → ${nb} ${art.ab} 条 · ${nb} → ${na} ${art.ba} 条（点击筛选）`;
        btn.append(el('b', null, `${na} ↔ ${nb}`), el('span', 'd-mut', String(art.total)));
        btn.onmouseenter = () => {
          applySvgFocus(curSvg, { type: 'pair', a: art.a, b: art.b });
          paintLegend({ type: 'pair', a: art.a, b: art.b });
        };
        btn.onmouseleave = () => {
          const f = currentFocus();
          applySvgFocus(curSvg, f);
          paintLegend(f);
        };
        btn.onclick = () => {
          selected = '';
          selectedPair = [art.a, art.b];
          msgDir = 'all';
          msgLimit = compact ? 40 : 100;
          saveViewState();
          paintGraph();
          paintFeed();
        };
        breakdownBox.appendChild(btn);
      }
    };

    const syncVisualFocus = updateBreakdown => {
      const f = currentFocus();
      applySvgFocus(curSvg, f);
      paintLegend(f);
      if (updateBreakdown) paintBreakdown(f);
    };

    const paintGraph = () => {
      bRing.classList.toggle('on', graphMode === 'ring');
      bTree.classList.toggle('on', graphMode === 'tree');
      if (bHide) {
        bHide.classList.toggle('on', hideInactive);
        bHide.textContent = hideInactive
          ? `仅看活跃（已隐藏 ${inactiveCount}）`
          : `含已结束 (${members.length})`;
        bHide.title = hideInactive
          ? `已隐藏 ${inactiveCount} 个已终止/静默结束成员，点击展示全部成员`
          : `当前含 ${inactiveCount} 个已终止/静默结束成员，点击仅保留活跃成员`;
      }

      const keepIds = new Set();
      if (selected) keepIds.add(selected);
      if (selectedPair) { keepIds.add(selectedPair[0]); keepIds.add(selectedPair[1]); }
      let baseMembers = hideInactive ? members.filter(m => !isMemberInactive(m) || keepIds.has(m.id)) : members;
      if (!baseMembers.length) baseMembers = members;
      const baseIdSet = new Set(baseMembers.map(m => m.id));
      let gCollab = { ...collab, members: baseMembers, edges: edges.filter(e => baseIdSet.has(e.from) && baseIdSet.has(e.to)) };

      graphCapBar.textContent = '';
      graphCapBar.hidden = baseMembers.length <= nodeCap;
      if (baseMembers.length > nodeCap) {
        if (!showAllNodes) {
          const picked = new Set(
            [...baseMembers].sort((a, b) => scoreOf(b) - scoreOf(a)).slice(0, nodeCap).map(m => m.id),
          );
          for (const kid of keepIds) {
            picked.add(kid);
            const sm = baseMembers.find(x => x.id === kid);
            if (sm?.parent) picked.add(sm.parent);
          }
          const visMembers = baseMembers.filter(m => picked.has(m.id));
          const visEdges = edges.filter(e => picked.has(e.from) && picked.has(e.to));
          gCollab = { ...collab, members: visMembers, edges: visEdges };
          graphCapBar.appendChild(el('span', null, `共 ${baseMembers.length} 个成员，聚焦核心 ${visMembers.length} 个`));
          const btn = el('button', 'ic-btn sm', '显示全部');
          btn.type = 'button';
          btn.onclick = () => { showAllNodes = true; paintGraph(); };
          graphCapBar.appendChild(btn);
        } else {
          graphCapBar.appendChild(el('span', null, `已展开全部 ${baseMembers.length} 个成员`));
          const btn = el('button', 'ic-btn sm', `收起至 ${nodeCap} 个`);
          btn.type = 'button';
          btn.onclick = () => { showAllNodes = false; paintGraph(); };
          graphCapBar.appendChild(btn);
        }
      }
      curVisIds = new Set(gCollab.members.map(m => m.id));

      graphBox.textContent = '';
      curSvg = renderTopologySVG(gCollab, {
        compact,
        mode: graphMode,
        selected,
        selectedPair,
        sharedModel,
        onSelect: m => {
          selectedPair = null;
          selected = selected === m.id ? '' : m.id;
          msgDir = 'all';
          msgLimit = compact ? 40 : 100;
          saveViewState();
          paintGraph();
          paintFeed();
        },
        onHover: mid => {
          hoveredNode = mid;
          hoveredEdge = null;
          syncVisualFocus(true);
        },
        onEdgeHover: item => {
          hoveredEdge = item;
          if (item) hoveredNode = '';
          syncVisualFocus(true);
        },
        onEdgeClick: item => {
          const next = [item.from, item.to];
          selectedPair = samePair(selectedPair, next) ? null : next;
          selected = '';
          hoveredEdge = null;
          msgDir = 'all';
          msgLimit = compact ? 40 : 100;
          saveViewState();
          paintGraph();
          paintFeed();
        },
      });
      graphBox.appendChild(curSvg);
      syncVisualFocus(true);
    };

    bRing.onclick = () => { if (graphMode !== 'ring') { graphMode = 'ring'; saveViewState(); paintGraph(); } };
    bTree.onclick = () => { if (graphMode !== 'tree') { graphMode = 'tree'; saveViewState(); paintGraph(); } };
    if (bHide) {
      bHide.onclick = () => {
        hideInactive = !hideInactive;
        if (hideInactive) {
          let changedSel = false;
          const selM = selected ? members.find(x => x.id === selected) : null;
          if (selM && isMemberInactive(selM)) { selected = ''; changedSel = true; }
          if (selectedPair && selectedPair.some(id => { const mm = members.find(x => x.id === id); return mm && isMemberInactive(mm); })) {
            selectedPair = null;
            changedSel = true;
          }
          if (changedSel) paintFeed();
        }
        saveViewState();
        paintGraph();
      };
    }

    const paintFeed = () => {
      boardHost.textContent = '';
      const basePool = plainOnly ? msgs.filter(m => !isMsgEnc(m)) : msgs;

      if (selectedPair) {
        const [pa, pb] = selectedPair;
        const na = nameOf.get(pa) || pa, nb = nameOf.get(pb) || pb;
        const nAB = basePool.filter(m => m.from === pa && (m.to || []).includes(pb)).length;
        const nBA = basePool.filter(m => m.from === pb && (m.to || []).includes(pa)).length;
        const totPair = msgs.filter(m => (m.from === pa && (m.to || []).includes(pb)) || (m.from === pb && (m.to || []).includes(pa))).length;
        const selBar = el('div', 'sw-sel');
        const selInfo = el('span', 'sw-sel-t');
        selInfo.appendChild(el('span', null, `对话对：${na} ↔ ${nb}`));
        if (plainOnly && totPair > nAB + nBA) {
          selInfo.appendChild(el('small', null, `当前显示 ${nAB + nBA} 条明文 / 共 ${totPair} 条对话`));
        }
        const acts = el('span', 'sw-sel-a');
        if (plainOnly && totPair > nAB + nBA) {
          const allBtn = el('button', 'ic-btn sm', `含加密 (${totPair})`);
          allBtn.type = 'button';
          allBtn.onclick = () => { plainOnly = false; msgLimit = compact ? 40 : 100; paintFeed(); };
          acts.appendChild(allBtn);
        }
        for (const pid of [pa, pb]) {
          const paid = aidOf.get(pid);
          if (paid && ST.served) {
            const openBtn = el('button', 'ic-btn sm primary', `读 ${nameOf.get(pid) || pid}`);
            openBtn.type = 'button';
            openBtn.title = `打开 ${nameOf.get(pid) || pid} 的完整子代理对话`;
            openBtn.onclick = () => openAgent(paid, false);
            acts.appendChild(openBtn);
          }
        }
        const clr = el('button', 'ic-btn sm', '清除');
        clr.type = 'button';
        clr.onclick = () => { selectedPair = null; msgDir = 'all'; msgLimit = compact ? 40 : 100; saveViewState(); paintGraph(); paintFeed(); };
        acts.appendChild(clr);
        selBar.append(selInfo, acts);
        boardHost.appendChild(selBar);

        const dirBar = el('div', 'sw-dirs');
        for (const [k, label, cls] of [
          ['all', `双向对话 (${nAB + nBA})`, ''],
          ['out', `${na} → ${nb} (${nAB})`, ' dir-out'],
          ['in', `${nb} → ${na} (${nBA})`, ' dir-in'],
        ]) {
          const db = el('button', 'sw-tag' + cls + (msgDir === k ? ' on' : ''), label);
          db.type = 'button';
          db.onclick = () => { msgDir = k; msgLimit = compact ? 40 : 100; paintFeed(); };
          dirBar.appendChild(db);
        }
        boardHost.appendChild(dirBar);
      } else if (selected) {
        const m = members.find(x => x.id === selected);
        if (m) {
          const nOut = basePool.filter(x => x.from === selected).length;
          const nIn = basePool.filter(x => (x.to || []).includes(selected)).length;
          const nAll = basePool.filter(x => x.from === selected || (x.to || []).includes(selected)).length;
          const totNode = msgs.filter(x => x.from === selected || (x.to || []).includes(selected)).length;
          const selBar = el('div', 'sw-sel');
          const selInfo = el('span', 'sw-sel-t');
          selInfo.appendChild(el('span', null, `已筛：${m.name}${m.model ? ' · ' + m.model : ''}`));
          if (plainOnly && totNode > nAll) {
            selInfo.appendChild(el('small', null, `当前 ${nAll} 条明文 / 共 ${totNode} 条`));
          }
          const acts = el('span', 'sw-sel-a');
          if (plainOnly && totNode > nAll) {
            const allBtn = el('button', 'ic-btn sm', `含加密 (${totNode})`);
            allBtn.type = 'button';
            allBtn.onclick = () => { plainOnly = false; msgLimit = compact ? 40 : 100; paintFeed(); };
            acts.appendChild(allBtn);
          }
          if (m.aid && ST.served) {
            const openBtn = el('button', 'ic-btn sm primary', '打开对话');
            openBtn.type = 'button';
            openBtn.onclick = () => openAgent(m.aid, false);
            acts.appendChild(openBtn);
          }
          const clr = el('button', 'ic-btn sm', '清除');
          clr.type = 'button';
          clr.onclick = () => { selected = ''; msgDir = 'all'; msgLimit = compact ? 40 : 100; saveViewState(); paintGraph(); paintFeed(); };
          acts.appendChild(clr);
          selBar.append(selInfo, acts);
          boardHost.appendChild(selBar);

          const dirBar = el('div', 'sw-dirs');
          for (const [k, label, cls] of [
            ['all', `全部对话 (${nAll})`, ''],
            ['out', `发出 (${nOut})`, ' dir-out'],
            ['in', `收到 (${nIn})`, ' dir-in'],
          ]) {
            const db = el('button', 'sw-tag' + cls + (msgDir === k ? ' on' : ''), label);
            db.type = 'button';
            db.onclick = () => { msgDir = k; msgLimit = compact ? 40 : 100; paintFeed(); };
            dirBar.appendChild(db);
          }
          boardHost.appendChild(dirBar);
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
              b.onclick = () => { selectedPair = null; selected = selected === tk ? '' : tk; msgDir = 'all'; saveViewState(); paintGraph(); paintFeed(); };
              tags.appendChild(b);
            }
            card.appendChild(tags);
          }
          thBox.appendChild(card);
        }
        boardHost.appendChild(thBox);
      }

      const feedHeadRow = el('div', 'sw-feed-h');
      feedHeadRow.appendChild(el('div', 'sw-sec-h', `${collab.is_swarm ? 'Swarm 留言板' : '代理通信记录'}（${msgs.length}）`));
      boardHost.appendChild(feedHeadRow);

      if (encTotal > 0) {
        const encBar = el('div', 'sw-enc-bar');
        if (plainTotal > 0) {
          encBar.appendChild(el('span', null, `共 ${msgs.length} 条通信：${plainTotal} 条含可读正文，${encTotal} 条正文由 Codex 服务端加密`));
          const togPlain = el('button', 'sw-tag' + (plainOnly ? ' on' : ''), plainOnly ? `仅看明文 (${plainTotal})` : `含加密路由 (${msgs.length})`);
          togPlain.type = 'button';
          togPlain.title = '切换只看可读明文消息，或展开全部含加密路由记录';
          togPlain.onclick = () => { plainOnly = !plainOnly; msgLimit = compact ? 40 : 100; paintFeed(); };
          encBar.appendChild(togPlain);
        } else {
          encBar.appendChild(el('span', null, `本地记录了 ${encTotal} 条路由与时间（Codex 已服务端加密其正文内容）`));
        }
        boardHost.appendChild(encBar);
      }

      if (msgs.length > 12) {
        const sInp = el('input', 'sub-filter sw-search');
        sInp.type = 'search';
        sInp.placeholder = '搜索通信内容或成员…';
        sInp.value = msgQuery;
        sInp.oninput = ST.debounce(() => { msgQuery = sInp.value; msgLimit = compact ? 40 : 100; paintMessagesOnly(); }, 160);
        boardHost.appendChild(sInp);
      }

      const listWrap = el('div', 'sw-board-wrap');
      boardHost.appendChild(listWrap);

      const paintMessagesOnly = () => {
        listWrap.textContent = '';
        let cur = plainOnly ? msgs.filter(m => !isMsgEnc(m)) : msgs;
        if (selectedPair) {
          const [pa, pb] = selectedPair;
          cur = cur.filter(msg => {
            const isAB = msg.from === pa && (msg.to || []).includes(pb);
            const isBA = msg.from === pb && (msg.to || []).includes(pa);
            return msgDir === 'out' ? isAB : msgDir === 'in' ? isBA : (isAB || isBA);
          });
        } else if (selected) {
          cur = cur.filter(msg => {
            const isOut = msg.from === selected;
            const isIn = (msg.to || []).includes(selected);
            return msgDir === 'out' ? isOut : msgDir === 'in' ? isIn : (isOut || isIn);
          });
        }
        const qw = ST.terms(msgQuery);
        if (qw.length) {
          cur = cur.filter(msg => {
            const hay = `${nameOf.get(msg.from) || msg.from} ${(msg.to || []).map(x => nameOf.get(x) || x).join(' ')} ${msg.text || ''}`.toLowerCase();
            return qw.every(w => hay.includes(w));
          });
        }
        const filtered = !!(selected || selectedPair || qw.length || plainOnly);
        feedHeadRow.firstChild.textContent = `${collab.is_swarm ? 'Swarm 留言板' : '代理通信记录'}（${cur.length}${filtered ? '/' + msgs.length : ''}）`;
        if (!cur.length) {
          listWrap.appendChild(el('p', 'sw-none', plainOnly && !qw.length ? '该筛选下暂无可读明文记录（可点击上方切换查看全部含加密路由）。' : ((selected || selectedPair || qw.length) ? '没有匹配的通信记录。' : '暂无通信记录。')));
          return;
        }
        const list = el('div', 'sw-board');
        const remain = Math.max(0, cur.length - msgLimit);
        const slice = remain > 0 ? cur.slice(-msgLimit) : cur;
        if (remain > 0) {
          const moreRow = el('div', 'sw-more-row');
          moreRow.appendChild(el('span', 'sw-trim', `显示最近 ${slice.length} / ${cur.length} 条`));
          const moreBtn = el('button', 'ic-btn sm', `加载更早 ${Math.min(100, remain)} 条`);
          moreBtn.type = 'button';
          moreBtn.onclick = () => { msgLimit += 100; paintMessagesOnly(); };
          moreRow.appendChild(moreBtn);
          list.appendChild(moreRow);
        }
        const clampLen = compact ? 320 : 680;
        for (const msg of slice) {
          const rawTxt = String(msg.text || '');
          const isEnc = isMsgEnc(msg);
          let dirCls = '';
          if (selectedPair) dirCls = msg.from === selectedPair[0] ? ' dir-out' : ' dir-in';
          else if (selected) dirCls = msg.from === selected ? ' dir-out' : ((msg.to || []).includes(selected) ? ' dir-in' : '');
          const row = el('article', 'sw-msg' + (msg.kind === 'spawn' ? ' spawn' : '') + (isEnc ? ' enc' : '') + dirCls);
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
            const toSpan = el('span', 'sw-to');
            toSpan.appendChild(document.createTextNode('→ '));
            msg.to.forEach((x, idxTo) => {
              if (idxTo > 0) toSpan.appendChild(document.createTextNode(', '));
              const tName = nameOf.get(x) || x, tAid = aidOf.get(x);
              if (tAid && ST.served) {
                const ta = el('a', null, tName);
                ta.href = '/agent/' + encodeURIComponent(tAid);
                ta.dataset.agent = tAid;
                toSpan.appendChild(ta);
              } else {
                toSpan.appendChild(document.createTextNode(tName));
              }
            });
            mh.appendChild(toSpan);
          }
          if (dirCls === ' dir-out') mh.appendChild(el('span', 'sw-dir out', '发出'));
          else if (dirCls === ' dir-in') mh.appendChild(el('span', 'sw-dir in', '收到'));
          if (msg.msg_type === 'FINAL_ANSWER') mh.appendChild(el('span', 'sw-kind', '最终汇报'));
          else if (msg.msg_type === 'NEW_TASK') mh.appendChild(el('span', 'sw-kind muted', '任务指派'));
          if (msg.seq) mh.appendChild(el('span', 'sw-seq', `#${msg.seq}`));
          if (msg.time) mh.appendChild(el('time', null, String(msg.time).slice(5, 19)));
          row.appendChild(mh);
          const bodyDiv = el('div', 'sw-txt');
          if (rawTxt.length > clampLen) {
            let openFull = false;
            const txtSpan = el('span');
            const togBtn = el('button', 'sw-exp', '展开全文');
            togBtn.type = 'button';
            const syncTxt = () => {
              txtSpan.textContent = '';
              txtSpan.appendChild(formatBoardText(openFull ? rawTxt : rawTxt.slice(0, clampLen) + '…'));
              togBtn.textContent = openFull ? '收起' : '展开全文';
            };
            togBtn.onclick = () => { openFull = !openFull; syncTxt(); };
            syncTxt();
            bodyDiv.append(txtSpan, togBtn);
          } else {
            bodyDiv.appendChild(formatBoardText(rawTxt));
          }
          row.appendChild(bodyDiv);
          list.appendChild(row);
        }
        listWrap.appendChild(list);
      };

      paintMessagesOnly();
    };

    host.append(ctrlBar, graphCapBar, graphBox, breakdownBox, legend, boardHost);
    paintGraph();
    paintFeed();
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
    const tgtPage = page || ST.body.dataset.page || '';
    const inherit = lastCollabState.page === tgtPage ? lastCollabState : {};
    try {
      const data = await loadCollab(tgtPage, ST.body.dataset.sig || '', false);
      if (!b.isConnected) return;
      renderCollabView(b, data, {
        compact: false,
        selected: inherit.selected,
        pair: inherit.pair,
        mode: inherit.mode,
        hideInactive: inherit.hideInactive,
      });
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
