"""总的统计：全部会话的用量、费用（按 API 价格估算）、缓存命中率，按天、模型、推理强度、账号、项目、时段分组；
各账号的额度用量。结果可以直接转成 JSON，页面脚本画图。"""
import collections
import json
from datetime import date, datetime, timedelta

from . import pricing
from .util import parse_iso_local as when

SLOTS = 10          # 图上单独着色的模型数，其余并成“其他”
PLAN_NAMES = {
    'prolite': 'Pro Lite', 'pro': 'Pro', 'plus': 'Plus', 'team': 'Team',
    'enterprise': 'Enterprise', 'free': 'Free', 'max': 'Max',
}


def streaks(days, today):
    """(最长连续天数, 截至今天的连续天数)。今天还没用也不算断。"""
    best = run = 0
    prev = None
    for d in sorted(days):
        run = run + 1 if prev and (d - prev).days == 1 else 1
        best = max(best, run)
        prev = d
    cur, d = 0, today if today in days else today - timedelta(days=1)
    while d in days:
        cur += 1
        d -= timedelta(days=1)
    return best, cur


def compute(cat, src='', account='', days=0):
    """src：claude / codex / gemini / 空（全部）；account：账号的 key，空是全部；days：只看最近几天，0 是全部。"""
    now = datetime.now().astimezone()
    today = now.date()
    start = today - timedelta(days=days - 1) if days else None
    snap = cat.usage_snapshot()
    # 颜色按当前来源的全部时间排定（切时间范围/账号不变色，也不被其他来源挤占槽位）
    order = collections.Counter()
    for row in snap:
        s, model, out, cost = row[0], row[4], row[7], row[13]
        if model and (not src or s.src == src):
            order[model] += cost or out / 1e6
    slot = {m: i for i, (m, _) in enumerate(order.most_common(SLOTS))}

    def keep(s):
        return s and (not src or s.src == src) and (not account or s.account == account)

    total = pricing.Tally()
    by_day, by_model, by_effort = collections.defaultdict(pricing.Tally), collections.defaultdict(pricing.Tally), collections.defaultdict(pricing.Tally)
    by_acct, by_proj, by_sess = collections.defaultdict(pricing.Tally), collections.defaultdict(pricing.Tally), collections.defaultdict(pricing.Tally)
    day_model = collections.defaultdict(lambda: collections.defaultdict(lambda: [0.0, 0]))
    hours = [[0] * 24 for _ in range(7)]
    active, sess_seen = set(), set()
    for s, d, wd, hr, model, effort, inp, out, cr, cw, web, think, p, cost, tok in snap:
        if (src and s.src != src) or (account and s.account != account) or d is None or (start and d < start):
            continue
        total.add_fast(inp, out, cr, cw, web, think, p)
        by_day[d].add_fast(inp, out, cr, cw, web, think, p)
        by_model[model].add_fast(inp, out, cr, cw, web, think, p)
        by_effort[effort].add_fast(inp, out, cr, cw, web, think, p)
        by_acct[s.account].add_fast(inp, out, cr, cw, web, think, p)
        by_proj[(s.src, s.proj)].add_fast(inp, out, cr, cw, web, think, p)
        by_sess[s.id].add_fast(inp, out, cr, cw, web, think, p)
        cell = day_model[d][slot.get(model, SLOTS)]
        cell[0] += cost
        cell[1] += tok
        hours[wd][hr] += 1
        active.add(d)
        sess_seen.add(s.id)
    # 提问和工具调用直接取自持久化/缓存的会话按日汇总，不必把全部会话条目加载到内存
    prompts, tools, per_day_prompts = 0, 0, collections.Counter()
    by_id = {s.id: s for s in cat.sessions}
    kept = [s for s in cat.sessions if keep(s)]
    sums = cat.summaries(kept)
    for s in kept:
        dc = sums[s.id].get('day_counts') or {}
        for dk, (p_cnt, t_cnt) in dc.items():
            d = date.fromisoformat(dk)
            if start and d < start:
                continue
            if p_cnt:
                prompts += p_cnt
                per_day_prompts[d] += p_cnt
                sess_seen.add(s.id)
                active.add(d)
            tools += t_cnt
    first = start or min(active, default=today)
    span = [first + timedelta(days=i) for i in range((today - first).days + 1)]
    best, cur = streaks(active, today)
    peak = max(((w, h) for w in range(7) for h in range(24)), key=lambda x: hours[x[0]][x[1]])
    named_models = [(m, t) for m, t in by_model.items() if m]
    fav = max(named_models or list(by_model.items()), key=lambda kv: kv[1].n, default=(None, None))

    def acct_info(key):
        a = cat.accounts.get(key) or {}
        return {'key': key, 'name': a.get('name') or '未关联账号', 'email': a.get('email', ''), 'src': a.get('src', '')}

    sessions_in = collections.Counter(by_id[i].account for i in sess_seen if i in by_id)
    proj_sessions = collections.Counter((by_id[i].src, by_id[i].proj) for i in sess_seen if i in by_id)
    models = [dict(t.json(), model=m, name=pricing.model_name(m) or '未记录模型', slot=slot.get(m, SLOTS), priced=bool(pricing.key(m)))
              for m, t in sorted(by_model.items(), key=lambda kv: (-kv[1].cost, -kv[1].n))]
    total_json = total.json()
    total_json['unpriced_models'] = [m['name'] for m in models if m['model'] and m['unpriced']]
    by_account = [dict(t.json(), sessions=sessions_in[k], **acct_info(k))
                  for k, t in sorted(by_acct.items(), key=lambda kv: -kv[1].cost)]
    acct_rank = {a['key']: i for i, a in enumerate(by_account)}
    return {
        'range': {'days': days, 'from': span[0].isoformat(), 'to': today.isoformat()},
        'filters': {'src': src, 'account': account},
        'accounts': sorted((acct_info(k) for k in cat.accounts), key=lambda a: (a['src'], a['name'])),
        'total': total_json, 'sessions': len(sess_seen), 'prompts': prompts, 'tools': tools,
        'active_days': len(active), 'streak': cur, 'best_streak': best,
        'peak': {'weekday': peak[0], 'hour': peak[1], 'n': hours[peak[0]][peak[1]]} if total.n else None,
        'favorite': {'name': pricing.model_name(fav[0]) or '未记录模型', 'share': fav[1].n / total.n} if fav[1] and total.n else None,
        'slots': [pricing.model_name(m) for m, _ in order.most_common(SLOTS)],
        'days': [{'d': d.isoformat(), 'cost': round(by_day[d].cost, 6) if d in by_day else 0,
                  'tokens': by_day[d].tokens if d in by_day else 0, 'n': by_day[d].n if d in by_day else 0,
                  'unpriced': by_day[d].unpriced if d in by_day else 0,
                  'prompts': per_day_prompts[d], 'rate': by_day[d].rate() if d in by_day else None,
                  'models': [[k, round(v[0], 6), v[1]] for k, v in sorted(day_model[d].items())]} for d in span],
        'hours': hours,
        'models': models,
        'efforts': [dict(t.json(), effort=e) for e, t in sorted(by_effort.items(), key=lambda kv: -kv[1].n)],
        'by_account': by_account,
        'projects': [dict(t.json(), src=k[0], proj=k[1], sessions=proj_sessions[k])
                     for k, t in sorted(by_proj.items(), key=lambda kv: -kv[1].cost)[:20]],
        'top': [dict(t.json(), page=by_id[i].page, title=sums[i]['title'] if i in sums else cat.summary(by_id[i])['title'],
                     proj=by_id[i].proj, src=by_id[i].src, account=(cat.account(by_id[i]) or {}).get('name', ''))
                for i, t in sorted(by_sess.items(), key=lambda kv: -kv[1].cost)[:12] if i in by_id],
        'quota': quota(cat, account, src, acct_rank) if src in ('', 'claude', 'codex') else [],
    }


def _pick_trend(all_pts, cut_ms, latest_ms):
    """优先取最近 7 天走势；若该账号超过 7 天未更新，回退取其最后活跃前 7 天的走势，避免卡片出现空白走势图。"""
    recent = [p for p in all_pts if p[0] >= cut_ms]
    if len(recent) >= 2:
        pts, mode = recent, 'recent'
    else:
        hist_cut = latest_ms - 7 * 86400 * 1000
        hist = [p for p in all_pts if p[0] >= hist_cut]
        pts, mode = (hist, 'last_active') if len(hist) >= 2 else (recent, 'none')
    step = max(1, len(pts) // 60)
    return pts[::step], mode


def _build_windows(fh, sd, fh_reset=None, sd_reset=None):
    wins = []
    if fh is not None:
        wins.append({'id': '5h', 'label': '5 小时', 'used': fh, 'reset': fh_reset})
    if sd is not None:
        wins.append({'id': '7d', 'label': '7 天', 'used': sd, 'reset': sd_reset})
    return wins


def quota(cat, account='', src='', acct_rank=None):
    """各账号最近一次记下的额度用量（5 小时窗口、7 天窗口、重置时间与套餐信息），以及 7 天走势。
    同时覆盖 Claude 桌面应用的 plan-usage-history.json 与 Codex 记录里的 rate_limits 快照。"""
    now_ms = int(datetime.now().timestamp() * 1000)
    cut = now_ms - 7 * 86400 * 1000
    acct_rank = acct_rank or {}
    out = []
    if src in ('', 'claude'):
        org_acct = {}
        for s in cat.sessions:
            if s.src == 'claude' and s.org and s.account:
                org_acct.setdefault(s.org, s.account)
        for r in cat.sources.app_sessions().values():
            if r.get('_org') and r.get('_account'):
                org_acct.setdefault(r['_org'], r['_account'])
        latest, all_pts = {}, collections.defaultdict(list)
        for org, t, fh, sd in cat.sources.plan_usage():
            if fh is None and sd is None:
                continue
            latest[org] = (t, fh, sd)
            val = sd if isinstance(sd, (int, float)) else fh
            if isinstance(val, (int, float)):
                all_pts[org].append((t, val))
        for org, (t, fh, sd) in latest.items():
            key = org_acct.get(org, '')
            if account and key != account:
                continue
            a = cat.accounts.get(key) or {}
            pts, tmode = _pick_trend(all_pts[org], cut, t)
            out.append({
                'org': org, 'src': 'claude', 'account_key': key,
                'account': a.get('name') or org[:8], 'email': a.get('email', ''), 't': t,
                'five_hour': fh, 'seven_day': sd, 'windows': _build_windows(fh, sd),
                'plan': '', 'credits': None, 'stale': (now_ms - t) > 7 * 86400 * 1000,
                'trend': pts, 'trend_mode': tmode,
            })
    if src in ('', 'codex'):
        latest_x, all_pts_x = {}, collections.defaultdict(list)
        for r in cat.index.quotas('codex'):
            dt = when(r['ts'])
            if not dt:
                continue
            ms = int(dt.timestamp() * 1000)
            owner = cat.owner.get(r['file']) or cat.agent_file_owner.get(r['file'])
            key = r['acct'] or (owner.account if owner else '') or 'codex'
            fh, sd = r['fh'], r['sd']
            if fh is None and sd is None:
                continue
            ex = {}
            if r['extra']:
                try:
                    ex = json.loads(r['extra'])
                except ValueError:
                    ex = {}
            prev = latest_x.get(key)
            if not prev or ms >= prev[0]:
                # 仅在 1 小时内合并拆分上报的 5h/7d 字段，避免把几天前的旧 5h 窗口带到最新快照里
                near = bool(prev and ms - prev[0] <= 3600_000)
                pex = prev[3] if near else {}
                merged_ex = dict(pex, **ex)
                latest_x[key] = (ms, fh if fh is not None else (prev[1] if near else None),
                                 sd if sd is not None else (prev[2] if near else None), merged_ex)
            val = sd if isinstance(sd, (int, float)) else fh
            if isinstance(val, (int, float)):
                all_pts_x[key].append((ms, val))
        for key, (t, fh, sd, ex) in latest_x.items():
            if account and key != account:
                continue
            a = cat.accounts.get(key) or {}
            pts, tmode = _pick_trend(all_pts_x[key], cut, t)
            raw_plan = str(ex.get('plan') or '').strip().lower()
            plan = PLAN_NAMES.get(raw_plan, ex.get('plan') or '')
            resets = [x for x in (ex.get('fh_reset'), ex.get('sd_reset')) if isinstance(x, (int, float))]
            expired = bool(resets) and all(x < now_ms for x in resets)
            out.append({
                'org': 'codex:' + key, 'src': 'codex', 'account_key': key,
                'account': a.get('name') or ('Codex' if key == 'codex' else key[:8]),
                'email': a.get('email', ''), 't': t,
                'five_hour': fh, 'seven_day': sd,
                'windows': _build_windows(fh, sd, ex.get('fh_reset'), ex.get('sd_reset')),
                'plan': plan, 'credits': ex.get('credits'), 'stale': expired or (now_ms - t) > 7 * 86400 * 1000,
                'trend': pts, 'trend_mode': tmode,
            })
    out.sort(key=lambda q: (acct_rank.get(q.get('account_key', ''), 999), -q['t']))
    return out
