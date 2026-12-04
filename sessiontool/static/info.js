// 会话详情抽屉、工具调用按需加载、折叠块按需高度过渡与代码块复制按钮（列表页与会话页共用）
(function () {
  'use strict';
  var ST = window.ST;
  var $ = ST.$, $$ = ST.$$, el = ST.el, ibtn = ST.ibtn;

  var PERMISSION = {
    'default': '每次询问', normal: '每次询问', acceptEdits: '自动接受编辑', plan: '计划模式', auto: '自动判断',
    bypassPermissions: '跳过权限确认', dontAsk: '静默拒绝',
    never: '从不询问', 'on-request': '需要时询问', 'on-failure': '失败时询问', untrusted: '不受信任的命令要询问',
    granular: '细粒度审批', suggest: '建议模式', 'auto-edit': '自动接受编辑', 'full-auto': '全自动',
    'read-only': '只读', 'workspace-write': '工作区可写', 'danger-full-access': '完全访问'
  };
  var STATUS = { completed: '已完成', review_ready: '等你过目', blocked: '受阻', in_progress: '进行中', needs_input: '等你处理', failed: '失败' };
  var ORIGIN = {
    codex_exec: '命令行（codex exec）', exec: '命令行（codex exec）', 'codex-tui': '终端界面', codex_cli_rs: '命令行',
    vscode: 'VS Code 扩展', codex_vscode: 'VS Code 扩展', subagent: '子代理',
    cli: '命令行（Claude Code）', 'sdk-cli': '命令行（SDK）', 'claude-vscode': 'VS Code 扩展',
    'claude-desktop': 'Claude 桌面应用', 'claude-desktop-3p': 'Claude 桌面应用', 'local-agent': 'Claude 桌面应用', local_agent: 'Claude 桌面应用',
    antigravity: 'Antigravity 应用', 'antigravity-cli': '命令行（Antigravity CLI）'
  };

  function usageSection(b, u, agents) {
    var s = ST.section(b, '费用与用量');
    var hero = el('div', 'hero');
    hero.appendChild(el('b', null, ST.cost(u)));
    hero.appendChild(el('span', null, '按 API 价格估算 · ' + u.n + ' 次回复' + (agents ? '（含 ' + agents + ' 个子代理的）' : '')));
    s.appendChild(hero);
    ST.costBar(s, u.parts);
    ST.tiles(s, [['缓存命中率', ST.pct(u.rate)], ['输出', u.output], ['未缓存的输入', u.input], ['读缓存', u.cache_read],
      ['写缓存', u.cache_write], ['其中思考', u.thinking, 1], ['网页搜索', u.web, 1]]);
    s.appendChild(el('small', 'hint', '订阅不按 token 计费，这是同样的用量按 API 计价的金额。缓存命中率是读缓存占全部输入的比例。'
      + (u.unpriced ? ' ' + ST.unpricedNote(u) + '。' : '')));
    if (u.models.length) {
      s = ST.section(b, '按模型');
      s.appendChild(ST.grid(['模型', '回复', '输出', '命中率', '费用'], u.models.map(function (m) {
        return [m.name || '未记录模型', m.n, ST.compact(m.output), ST.pct(m.rate, 0), m.priced ? ST.money(m.cost) : '—'];
      }), { share: u.models.map(function (m) { return u.cost ? m.cost / u.cost : 0; }) }));
    }
    if (u.efforts.length) {
      s = ST.section(b, '按推理强度');
      s.appendChild(ST.grid(['推理强度', '回复', '输出', '费用'], u.efforts.map(function (e) {
        var lbl;
        if (e.effort === 'default') {
          lbl = el('span', null, 'default');
          lbl.title = '模型默认推理强度（如 Flash 默认档）';
        } else if (e.effort) {
          lbl = e.effort;
        } else {
          lbl = el('span', null, '（未记录）');
          lbl.title = '模型未单独记录推理强度（如早期记录）';
        }
        return [lbl, e.n, ST.compact(e.output), ST.cost(e)];
      }), { share: u.efforts.map(function (e) { return u.cost ? e.cost / u.cost : 0; }) }));
    }
  }

  function fillInfo(b, d) {
    var p = ST.SRC[d.src] || ST.SRC.claude;
    var isSession = ST.body.classList.contains('session');
    var t = el('div', 'dtitle');
    t.appendChild(el('strong', null, d.title));
    var tags = el('div', 'dtags');
    tags.appendChild(el('span', 'badge', d.proj));
    if (d.account) tags.appendChild(ST.acctChip(d.account));
    tags.appendChild(el('span', 'badge ' + p.badge, p.name));
    if (d.is_agent) tags.appendChild(el('span', 'badge', '子代理'));
    if (d.agent_state === 'running') tags.appendChild(el('span', 'badge', '运行中'));
    if (d.agent_state === 'killed' || d.agent_state === 'finished') tags.appendChild(el('span', 'badge', '已结束'));
    if (d.parent) tags.appendChild(el('span', 'badge', '复刻'));
    if (d.archived) tags.appendChild(el('span', 'badge', '已归档'));
    if (d.orphan && !d.is_agent) tags.appendChild(el('span', 'badge', '不在应用列表中'));
    t.appendChild(tags);
    b.appendChild(t);
    if (d.status) {
      var sb = el('div', 'statusbox');
      sb.appendChild(el('b', null, '应用记下的最近状态：' + (STATUS[d.status.status_category] || d.status.status_category || '')));
      if (d.status.status_detail) sb.appendChild(el('p', null, d.status.status_detail));
      if (d.status.needs_action) sb.appendChild(el('p', 'err', '需要处理：' + d.status.needs_action));
      b.appendChild(sb);
    }
    if (!isSession) {
      var go = el('a', 'go', '打开这个会话');
      go.href = '/s/' + d.page;
      b.appendChild(go);
    }

    var s = ST.section(b, '标识');
    if (d.id) s.appendChild(ST.field('应用会话 ID', d.id, { hint: '在 Claude 里提到这个会话时用它' }));
    if (d.cli) s.appendChild(ST.field(d.is_agent ? '子代理 ID' : p.idLabel, d.cli, { hint: d.is_agent ? '' : p.idHint }));
    if (d.agent_path) s.appendChild(ST.field('子代理路径', d.agent_path));
    d.files.filter(function (f) { return !f.current; }).forEach(function (f) { s.appendChild(ST.field('更早的记录 ID', f.id)); });
    if (d.resume) s.appendChild(ST.field('恢复命令', d.resume, { hint: '在终端里的项目文件夹下运行' }));
    if (d.link) s.appendChild(ST.field('应用链接', d.link));

    if (d.account || d.org || d.store) {
      s = ST.section(b, '账号');
      if (d.account && d.account.email) s.appendChild(ST.field('邮箱', d.account.email));
      if (d.account && d.account.id) s.appendChild(ST.field('账号 ID', d.account.id));
      if (d.org) s.appendChild(ST.field('组织 ID', d.org));
      ST.pairs(s, [['multi-claude 配置', d.store], [p.verLabel, d.version], ['从哪里开始的', ORIGIN[d.origin] || d.origin]]);
    } else if (d.origin || d.version) {
      s = ST.section(b, '来源');
      ST.pairs(s, [['从哪里开始的', ORIGIN[d.origin] || d.origin], ['版本', d.version]]);
    }

    s = ST.section(b, '位置');
    s.appendChild(ST.field('项目文件夹', d.cwd || '无文件夹', d.cwd ? {} : { plain: true, copy: false }));
    d.files.forEach(function (f) { s.appendChild(ST.field(f.current ? '记录文件（当前）' : '记录文件', f.path, { note: ST.bytes(f.size) })); });

    s = ST.section(b, '时间');
    ST.pairs(s, [['创建', ST.stamp(d.created)], ['第一条消息', ST.stamp(d.first)], ['最后活动', ST.stamp(d.last)], ['前后跨度', ST.span(d.first, d.last)]]);

    if (d.usage && d.usage.n) usageSection(b, d.usage, d.agents);

    s = ST.section(b, '模型与设置');
    var modelShow = d.model_name && d.model && d.model_name !== d.model ? d.model_name + '（' + d.model + '）' : (d.model_name || d.model);
    ST.pairs(s, [['当前模型', modelShow], ['推理强度', d.effort], [p.permLabel, PERMISSION[d.permission] || d.permission],
      ['子代理角色', d.agent_role], ['完成的轮数', d.turns != null ? String(d.turns) : ''], ['写入过的分支', (d.branches || []).join('、')]]);

    s = ST.section(b, '数量');
    var c = d.counts;
    ST.tiles(s, [['提问', c.prompts], ['答复', c.replies], ['工具调用', c.tools], ['工具截图', c.shots, 1], ['你发的图片', c.images, 1],
      ['发给你的文件', c.sent, 1], ['修改的文件', c.changed, 1], ['上下文压缩', c.compact, 1], ['改写', c.branch, 1],
      ['记录文件', c.records], ['记录大小', ST.bytes(d.size)]]);

    if (d.tools && d.tools.length) {
      s = ST.section(b, '用得最多的工具');
      var bars = el('div', 'bars'), max = d.tools[0][1];
      d.tools.forEach(function (x) {
        var r = el('div'), track = el('span', 'track'), fill = el('i');
        var name = el('code', null, x[0]);
        name.title = x[0];
        fill.style.width = Math.max(2, Math.round(x[1] / max * 100)) + '%';
        track.appendChild(fill);
        r.appendChild(name);
        r.appendChild(track);
        r.appendChild(el('span', null, String(x[1])));
        bars.appendChild(r);
      });
      s.appendChild(bars);
    }

    if (d.first_prompt) {
      s = ST.section(b, '提问');
      s.appendChild(ST.field('第一条', d.first_prompt, { plain: true, copy: false }));
      if (d.last_prompt && d.last_prompt !== d.first_prompt) s.appendChild(ST.field('最近一条', d.last_prompt, { plain: true, copy: false }));
    }

    var rel = (d.owner ? [['所属会话', d.owner]] : [])
      .concat(d.parent ? [['复刻自', d.parent]] : [])
      .concat((d.children || []).map(function (x) { return ['它的复刻', x]; }));
    if (rel.length) {
      s = ST.section(b, '相关会话');
      rel.forEach(function (r) {
        var a = el('a', 'rel');
        a.href = '/s/' + r[1].page;
        a.appendChild(el('small', null, r[0]));
        a.appendChild(el('span', null, r[1].title));
        if (ST.served) s.appendChild(a); else s.appendChild(el('div', 'rel', r[0] + '：' + r[1].title));
      });
    }
    if (d.subagents && d.subagents.length) {
      s = ST.section(b, '子代理（' + d.subagents.length + '）');
      var agFrom = d.is_agent && d.cli ? '?from=' + encodeURIComponent(d.cli) : '';
      d.subagents.forEach(function (ag) {
        var meta = [];
        if (ag.model) meta.push(ag.model);
        if (ag.state === 'running') meta.push('运行中');
        else if (ag.state === 'killed' || ag.state === 'finished') meta.push('已结束');
        var label = meta.length ? ag.name + ' · ' + meta.join(' · ') : ag.name;
        if (ST.served) {
          var a = el('a', 'rel');
          a.href = '/agent/' + encodeURIComponent(ag.id) + agFrom;
          a.dataset.agent = ag.id;
          a.appendChild(el('small', null, ag.id.slice(0, 8)));
          a.appendChild(el('span', null, label));
          s.appendChild(a);
        } else {
          s.appendChild(el('div', 'rel', label));
        }
      });
    }
  }

  function openInfo(page) {
    var b = ST.openLayer('drawer', '会话详情');
    var own = $('#info');
    if (own && (!page || page === ST.body.dataset.page)) { fillInfo(b, JSON.parse(own.textContent)); return; }
    b.appendChild(el('div', 'shimmer'));
    fetch('/api/info?page=' + encodeURIComponent(page)).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (d) {
      if (!b.isConnected) return;
      b.textContent = '';
      fillInfo(b, d);
    }).catch(function () { b.textContent = '读取失败：本地服务没有响应。'; });
  }

  /* ================= 工具调用按需加载与折叠块动效 ================= */

  function codeBox(text, cls) {
    var w = el('div', 'code');
    w.appendChild(el('pre', cls, text));
    return w;
  }
  function fillTool(d) {
    if (d.dataset.done || !d.dataset.u) return;
    d.dataset.done = '1';
    var tc = $('.tc', d);
    tc.textContent = '';
    tc.appendChild(el('div', 'shimmer'));
    fetch(d.dataset.u).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (j) {
      tc.textContent = '';
      var inp = j.input;
      if (inp && typeof inp === 'object' && !Array.isArray(inp)) {
        Object.keys(inp).forEach(function (k) {
          var v = inp[k], s = typeof v === 'string' ? v : JSON.stringify(v, null, 2);
          if (v == null) return;
          if (s.length < 90 && s.indexOf('\n') < 0) {
            var row = el('div', 'kv');
            row.appendChild(el('span', 'k', k));
            row.appendChild(el('span', 'v', s));
            tc.appendChild(row);
          } else {
            tc.appendChild(el('div', 'k', k));
            tc.appendChild(codeBox(s));
          }
        });
      } else if (inp != null) {
        tc.appendChild(codeBox(JSON.stringify(inp, null, 2)));
      }
      if (j.result == null) {
        tc.appendChild(el('div', 'k', '（没有记录到输出）'));
      } else if (j.result || !j.images.length) {
        tc.appendChild(el('div', 'k', j.error ? '输出（失败）' : '输出'));
        tc.appendChild(codeBox(j.result || '（空）', j.error ? 'err' : null));
      }
      if (j.full) {
        tc.appendChild(el('div', 'k', '完整输出（保存在 tool-results 里的文件）'));
        tc.appendChild(codeBox(j.full));
      }
      if (j.images.length) {
        var pics = el('div', 'pics');
        j.images.forEach(function (src) {
          var im = el('img', 'pic wait');
          im.loading = 'lazy'; im.alt = '截图'; im.src = src;
          pics.appendChild(im);
        });
        tc.appendChild(pics);
      }
      if (ST.onToolLoaded) ST.onToolLoaded(d);
    }).catch(function () {
      d.dataset.done = '';
      tc.textContent = '加载失败，收起后再展开可重试。';
    });
  }

  function hydrate(d) {
    if (!d) return false;
    var hit = false;
    for (var n = d.firstElementChild; n;) {
      var next = n.nextElementSibling;
      if (n.tagName === 'TEMPLATE' && n.classList.contains('lazy-b')) {
        d.replaceChild(n.content, n);
        hit = true;
      }
      n = next;
    }
    return hit;
  }

  function armDetailsAnim(e) {
    if (e.target.closest && e.target.closest('a, button')) return;
    var s = e.target.closest && e.target.closest('summary');
    var d = s && s.parentNode;
    if (!d || d.tagName !== 'DETAILS' || d.classList.contains('menu')) return;
    d.classList.add('anim');
    void d.offsetHeight;
    clearTimeout(d._at);
    d._at = setTimeout(function () { d.classList.remove('anim'); }, 1200);
  }
  document.addEventListener('pointerdown', armDetailsAnim, true);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' || e.key === ' ') armDetailsAnim(e);
  }, true);
  document.addEventListener('toggle', function (e) {
    var d = e.target;
    if (!d.classList) return;
    if (d.open) hydrate(d);
    if (d.classList.contains('anim')) {
      clearTimeout(d._at);
      d._at = setTimeout(function () { d.classList.remove('anim'); }, 280);
    }
    if (d.classList.contains('tool') && d.open) fillTool(d);
  }, true);

  document.addEventListener('mouseover', function (e) {
    var c = e.target.closest && e.target.closest('.code');
    if (c && !c.dataset.cc) {
      c.dataset.cc = '1';
      c.appendChild(ibtn('copy', '复制', 'sm cc'));
    }
  });

  /* ================= 会话内嵌子代理阅读抽屉与筛选 ================= */

  var agentStack = [], agentCtrl = null, agentView = 'full';
  function paintAgentDrawer(b, j, aid) {
    if (!b.isConnected) return;
    b.textContent = '';
    var panel = b.closest('.drawer');
    var h2 = panel && $('header h2', panel);
    if (h2) h2.textContent = j.title || ('子代理：' + aid.slice(0, 8));
    if (agentStack.length) agentStack[agentStack.length - 1].title = (j.title || '').replace(/^子代理：/, '') || aid.slice(0, 8);
    if (agentStack.length > 1) {
      var crumb = el('div', 'ag-crumb');
      var backBtn = el('button', 'ag-back', '← 返回上级');
      backBtn.type = 'button';
      backBtn.onclick = function () {
        if (agentStack.length > 1) {
          agentStack.pop();
          loadAgentInto(b, agentStack[agentStack.length - 1].id, false);
        }
      };
      crumb.appendChild(backBtn);
      var trail = el('div', 'ag-trail');
      agentStack.forEach(function (item, idx) {
        if (idx > 0) trail.appendChild(el('span', 'sep', '›'));
        if (idx === agentStack.length - 1) {
          trail.appendChild(el('b', null, item.title));
        } else {
          var bt = el('button', 'ag-step', item.title);
          bt.type = 'button';
          bt.onclick = function () {
            agentStack = agentStack.slice(0, idx + 1);
            loadAgentInto(b, item.id, false);
          };
          trail.appendChild(bt);
        }
      });
      crumb.appendChild(trail);
      b.appendChild(crumb);
    }

    var p = ST.SRC[j.src] || ST.SRC.claude;
    var head = el('div', 'ag-head');
    var tags = el('div', 'dtags');
    tags.appendChild(el('span', 'badge ' + p.badge, p.name));
    tags.appendChild(el('span', 'badge', '子代理'));
    if (j.role) tags.appendChild(el('span', 'badge', j.role));
    if (j.state === 'running') tags.appendChild(el('span', 'badge', '运行中'));
    else if (j.state === 'killed' || j.state === 'finished') tags.appendChild(el('span', 'badge', '已结束'));
    if (j.model_name || j.model) tags.appendChild(el('span', 'badge', (j.model_name || j.model) + (j.effort ? ' · ' + j.effort : '')));
    if (j.cost_text) {
      var sp = el('span', 'spent', j.cost_text);
      sp.title = j.usage_tip || '';
      tags.appendChild(sp);
    }
    head.appendChild(tags);

    var bar = el('div', 'ag-bar');
    var c = j.counts || {};
    var statsTxt = [
      (j.first || j.last) ? (ST.stamp(j.first).slice(5) + ' → ' + ST.stamp(j.last).slice(5)) : '',
      (c.prompts || 0) + ' 问 · ' + (c.replies || 0) + ' 答 · ' + (c.tools || 0) + ' 次工具调用'
    ].filter(Boolean).join(' · ');
    bar.appendChild(el('span', 'ag-meta', statsTxt));
    var acts = el('div', 'ag-acts');
    var seg = el('div', 'seg sm');
    var flow = el('div', 'ag-flow');
    function setAgView(v) {
      agentView = v;
      flow.classList.toggle('chat', v === 'chat');
      flow.classList.toggle('result', v === 'result');
      $$('button', seg).forEach(function (x) { x.classList.toggle('on', x.dataset.v === v); });
    }
    [['full', '完整'], ['chat', '对话'], ['result', '结果']].forEach(function (o) {
      var btn = el('button', o[0] === agentView ? 'on' : null, o[1]);
      btn.type = 'button';
      btn.dataset.v = o[0];
      btn.onclick = function () { setAgView(o[0]); };
      seg.appendChild(btn);
    });
    acts.appendChild(seg);
    var refBtn = ibtn('refresh', '立刻重读磁盘', 'sm');
    refBtn.onclick = function () { loadAgentInto(b, aid, true); };
    acts.appendChild(refBtn);
    var ext = el('a', 'ib sm');
    ext.href = j.url;
    ext.title = '在独立页面打开子代理';
    ext.setAttribute('aria-label', '在独立页面打开子代理');
    ext.appendChild(ST.icon('open'));
    acts.appendChild(ext);
    bar.appendChild(acts);
    head.appendChild(bar);
    b.appendChild(head);

    if (j.changed_html) {
      var chWrap = el('div', 'ag-extra');
      chWrap.innerHTML = j.changed_html;
      b.appendChild(chWrap);
    }
    if (j.subagents && j.subagents.length) {
      var subBox = el('details', 'files subagents ag-subs');
      var sm = el('summary', null, '下级子代理（' + j.subagents.length + '）');
      subBox.appendChild(sm);
      var ul = el('ul');
      j.subagents.forEach(function (ag) {
        var li = el('li'), a = el('a');
        a.href = '/agent/' + encodeURIComponent(ag.id) + '?from=' + encodeURIComponent(aid);
        a.dataset.agent = ag.id;
        a.appendChild(el('b', null, ag.name));
        var m = [];
        if (ag.model) m.push(ag.model);
        if (ag.state === 'running') m.push('运行中');
        else if (ag.state === 'killed' || ag.state === 'finished') m.push('已结束');
        if (m.length) a.appendChild(el('small', null, m.join(' · ')));
        li.appendChild(a);
        ul.appendChild(li);
      });
      subBox.appendChild(ul);
      b.appendChild(subBox);
    }

    flow.innerHTML = j.html || '<p class="empty">暂无对话记录。</p>';
    setAgView(agentView);
    b.appendChild(flow);
    b.scrollTop = 0;
  }

  function loadAgentInto(b, aid, fresh) {
    if (agentCtrl) { agentCtrl.abort(); agentCtrl = null; }
    b.textContent = '';
    b.appendChild(el('div', 'shimmer'));
    var opt = {};
    if (window.AbortController) { agentCtrl = new AbortController(); opt.signal = agentCtrl.signal; }
    fetch('/api/agent?id=' + encodeURIComponent(aid) + (fresh ? '&fresh=1' : ''), opt).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (j) {
      paintAgentDrawer(b, j, aid);
    }).catch(function (err) {
      if (err && err.name === 'AbortError') return;
      if (b.isConnected) b.textContent = '读取子代理失败：本地服务没有响应。';
    });
  }

  function openAgent(aid, push) {
    var existing = $('.drawer.agent-drawer .dbody');
    var b;
    if (push && existing && existing.isConnected) {
      b = existing;
      agentStack.push({ id: aid, title: aid.slice(0, 8) });
    } else {
      agentStack = [{ id: aid, title: aid.slice(0, 8) }];
      b = ST.openLayer('drawer wide agent-drawer', '子代理');
    }
    loadAgentInto(b, aid, false);
  }

  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var da = e.target.closest && e.target.closest('.agent-drawer a[href^="#"]');
    if (da) {
      var drawerBody = da.closest('.dbody');
      var h = decodeURIComponent((da.getAttribute('href') || '').slice(1));
      if (drawerBody && h) {
        var sel = '[id="' + h.replace(/["\\]/g, '') + '"]';
        var hit = $(sel, drawerBody);
        if (!hit) {
          $$('template.lazy-b', drawerBody).some(function (tpl) {
            if (tpl.content.querySelector(sel)) { hydrate(tpl.parentNode); hit = $(sel, drawerBody); return !!hit; }
            return false;
          });
        }
        if (hit) {
          e.preventDefault();
          ST.bulk(function () { ST.reveal(hit); });
          hit.scrollIntoView({ block: 'center', behavior: ST.reducedMotion() ? 'auto' : 'smooth' });
          hit.classList.remove('flash');
          void hit.offsetWidth;
          hit.classList.add('flash');
          return;
        }
      }
    }
    if (!ST.served) return;
    var a = e.target.closest && e.target.closest('a[data-agent]');
    if (!a) return;
    var aid = a.dataset.agent;
    if (!aid) return;
    e.preventDefault();
    openAgent(aid, !!a.closest('.agent-drawer'));
  });

  document.addEventListener('input', function (e) {
    var inp = e.target;
    if (!inp || !inp.classList || !inp.classList.contains('sub-filter')) return;
    var box = inp.closest('details.subagents');
    if (!box) return;
    var words = ST.terms(inp.value);
    $$('ul > li', box).forEach(function (li) {
      var q = li.dataset.q || '';
      var ok = !words.length || words.every(function (w) { return q.indexOf(w) >= 0; });
      li.hidden = !ok;
    });
  });

  ST.hydrate = hydrate;
  ST.openInfo = openInfo;
  ST.openAgent = openAgent;
})();
