#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中观察（10:30 / 14:00 / 手动）—— 攒证据，不定买点。

定位（用户 2026-12-21 定版《盘中观察：业务逻辑、技术逻辑与报告格式》）：
  - 唯一买点仍是竞价抢筹弱转强 + 一字助攻；盘中拉升、回封、反转一律不追。
  - **不改竞价结论与仓位**，只验证竞价判断在盘中是延续还是被推翻。
  - 结论喂三处：中午复盘第四章、收盘复盘第十一章、次日观察名单更新。

分工：脚本只取数、算指标、落盘；所有定性/排序/三态判定走 model_gate（大模型判定）。

用法：
  python3 intraday.py --date 2026-12-21 --stage 1030
  python3 intraday.py --date 2026-12-21 --stage 1400
  python3 intraday.py --date 2026-12-21 --stage manual            # 手动（文件名带当时的 HHMM）
  python3 intraday.py --date 2026-12-21 --stage 1030 --no-email    # 只出文件不发信
  沙箱：加 --dry-run/--test，产物落 data_test/、强制不发信
"""

import argparse
import datetime
import json
import os
import sys

from common import sandbox

sandbox.bootstrap()          # 必须第一件事：--dry-run/--test 时全部输出改到 data_test/

from common import datasource as ds
from common import forms_live, mailer, model_gate, prior
HERE = os.path.dirname(os.path.abspath(__file__))
PREP = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))
REPORTS = sandbox.redirect(os.path.join(HERE, 'data', 'reports'))

INDEX_CODES = [('sh000001', '上证指数'), ('sz399001', '深证成指'),
               ('sz399006', '创业板指'), ('sh000688', '科创50')]

# 三梯队 11 类：清单在 common/forms_live.py（全仓库唯一一份，收盘/中午/盘中同源）
FORM_11 = forms_live.FORM_11


def _now():
    return datetime.datetime.now()


def _ymd(d):
    return d.replace('-', '')


def _pct(v, nd=2):
    return '未核实' if v is None else ('%+.*f%%' % (nd, v))


def _yi(v):
    return '未核实' if v is None else '%.2f亿' % (float(v) / 1e8)


def _load_json(path):
    try:
        return json.load(open(path, encoding='utf-8'))
    except Exception:
        return None


# ---------------------------------------------------------------- 取数

def load_watchlist(date_str):
    """观察名单（竞价预备文件）＋竞价事实。取不到就返回空，不编造。"""
    prep = _load_json(os.path.join(PREP, 'next_auction_prep_%s.json' % date_str)) or {}
    facts = _load_json(os.path.join(PREP, 'auction_facts_%s.json' % date_str)) or {}
    samples = _load_json(os.path.join(PREP, 'auction_samples_%s.json' % date_str)) or {}
    groups = []
    for g in (prep.get('groups') or []):
        stocks = []
        lbcs = []
        for s in (g.get('stocks') or []):
            lb = prior.lianban(s.get('prior_state'))
            lbcs.append(lb)
            stocks.append({
                'name': s.get('name'), 'code': s.get('code'), 'ths': s.get('thscode'),
                'limit_pct': s.get('limit_pct'), 'prior_close': s.get('prior_close'),
                'prior_state': s.get('prior_state'), 'expectation': s.get('expectation'),
                'lbc': lb, 'broken': prior.is_broken(s.get('prior_state')),
            })
        top = max(lbcs) if lbcs else 0
        for s in stocks:
            if s['broken']:
                s['role'] = '风险股'
            elif s['lbc'] and s['lbc'] == top and top >= 2:
                s['role'] = '龙头'
            elif s['lbc'] >= 2:
                s['role'] = '梯队股'
            else:
                s['role'] = '低位助攻'
        groups.append({'sector': g.get('sector') or g.get('title') or '未核实',
                       'stocks': stocks, 'top_lbc': top})
    return prep, facts, samples, groups


def read_auction_review(date_str):
    """竞价结论里的三档评价（超预期/符合预期/低于预期）与备选排序，尽量原样取回。"""
    fp = os.path.join(REPORTS, '%s竞价结论.md' % date_str)
    return open(fp, encoding='utf-8').read() if os.path.exists(fp) else ''


def repair_candidates(samples):
    """竞价修复股：末段（09:24:30）上跳 ≥2 点，但仍低开或平开（≤+0.5%）。"""
    st = (samples.get('stages') or {})
    a = ((st.get('0920') or {}).get('data') or {})
    b = ((st.get('092430') or {}).get('data') or {})
    out = []
    for ths, x in b.items():
        if not isinstance(x, dict):
            continue
        p2 = x.get('indicative_pct')
        p1 = (a.get(ths) or {}).get('indicative_pct')
        if p2 is None or p1 is None:
            continue
        jump = p2 - p1
        if jump >= 2.0 and p2 <= 0.5:
            out.append({'name': x.get('name'), 'ths': ths, 'pct_0920': p1, 'pct_092430': p2,
                        'jump': jump})
    out.sort(key=lambda r: -r['jump'])
    return out


def fetch_quotes(groups):
    codes = []
    for g in groups:
        for s in g['stocks']:
            if s.get('code'):
                codes.append(s['code'])
    quotes = {}
    try:
        quotes = ds.sina_quotes(codes) or {}
    except Exception as e:
        print('[行情] 新浪批量失败：%s' % e)
    idx = {}
    try:
        idx = ds.sina_quotes([c for c, _ in INDEX_CODES]) or {}
    except Exception as e:
        print('[指数] 失败：%s' % e)
    return quotes, idx


def fetch_pools(date_str):
    d = _ymd(date_str)
    out = {}
    for key, fn in (('涨停', ds.em_limit_up), ('炸板', ds.em_limit_break), ('跌停', ds.em_limit_down)):
        try:
            items, total, err = fn(d)
            out[key] = {'items': items or [], 'total': total if total is not None else len(items or []),
                        'error': err}
        except Exception as e:
            out[key] = {'items': [], 'total': 0, 'error': str(e)}
    return out


def fetch_boards(date_str):
    """东财概念板块榜。em_boards 只返回 list（不同通道字段略有差异），这里统一成 list。"""
    try:
        r = ds.em_boards('concept', date_str=date_str)
        boards = r[0] if isinstance(r, tuple) else r
        return boards or []
    except Exception as e:
        print('[板块榜] 失败：%s' % e)
        return []


def board_row(b):
    """板块榜统一字段（2026-12-21 修）：em_boards 两个通道给的键不一样，
    push2 是 pct/up/down/leader，数据中心回退只有 pct＋领涨股名（leader_inflow），
    以前这里按 change_pct/up_down/lead_stock 取，两个通道都取空 → 新方向 8 个板块涨幅全 null。"""
    if not isinstance(b, dict):
        return {'板块': '未核实', '涨幅': None, '涨跌家数': None, '领涨': '未核实', '成交额': None}
    up, down = b.get('up'), b.get('down')
    if up is None and down is None:
        ud = b.get('up_down') or b.get('znum')
    else:
        ud = '%s涨/%s跌' % (up, down)
    return {'板块': b.get('name') or '未核实',
            '涨幅': b.get('pct') if b.get('pct') is not None else b.get('change_pct'),
            '涨跌家数': ud,
            '领涨': b.get('leader') or b.get('leader_inflow') or b.get('lead_stock') or '未核实',
            '成交额': b.get('amount')}


def concept_summary(date_str, groups, pools):
    """概念口径证据包（2026-12-21 落地）：涨停池按东财概念标签聚合，名单外涨停补概念。

    脚本只管计数与度量，扩散成片/是否纳入新组/概念权重由大模型判；失败返回空壳，不阻塞报告。
    """
    try:
        import concept_boards as cb
        items = [{'code': ds.to_market_code(x.get('code') or '')[2:] or (x.get('code') or ''),
                  'name': x.get('name'), 'lbc': x.get('lbc')}
                 for x in (pools.get('涨停') or {}).get('items') or []]
        watch = set()
        for g in groups:
            for s in g.get('stocks') or []:
                c = ds.to_market_code(s.get('code') or s.get('ths') or '')[2:]
                if c:
                    watch.add(c)
        return cb.summary(date_str, items=items, watch=watch,
                          sectors=[g.get('sector') for g in groups], top=10, top_metrics=0)
    except Exception as e:
        print('[概念口径] 失败（不阻塞报告）：%s' % e)
        return {'口径': '概念（未取到）', '数据源': '失败：%s' % e, '概念聚合': [],
                '名单外涨停（概念补标）': [], '概念板块度量': {}, '池子': {}}


def fetch_minline(code, date_str):
    """分时：东财 trends2 主源，失败降级腾讯分钟线，双失败返回 (None, '未核实')。"""
    try:
        t = ds.em_trends(code, date_str=date_str)
        if t:
            return t, '东财趋势(trends2)'
    except Exception:
        pass
    try:
        t = ds.tx_minline(code, date_str=date_str)
        if t:
            return t, '腾讯分钟线'
    except Exception:
        pass
    return None, '未核实'


def minline_summary(bars):
    if not bars:
        return None
    hi = max(bars, key=lambda x: x.get('price') or 0)
    lo = min(bars, key=lambda x: (x.get('price') if x.get('price') else 1e9))
    last = bars[-1]
    avg = last.get('avg')
    price = last.get('price')
    rel = None
    if avg and price:
        rel = (price / avg - 1.0) * 100.0
    return {'高点': hi.get('price'), '高点时间': hi.get('time'),
            '低点': lo.get('price'), '低点时间': lo.get('time'),
            '现价': price, '均价': avg, '相对均价%': rel}


def screen_forms(date_str, groups, quotes, ml_bars, pools, now):
    """形态筛：逐只算事实 → 11 类四态。日K 用 `ds.sina_kline`（收盘复盘同源），开板口径用东财池，缺数据不判。"""
    if not groups:
        return None
    elapsed = forms_live.elapsed_minutes(now, date_str)
    pidx = forms_live.pool_index(pools)
    facts, grp_facts = [], []
    for grp in groups:
        rows = []
        for s in grp['stocks']:
            code = s.get('code')
            if not code:
                continue
            try:
                kl = ds.sina_kline(code, datalen=20)
                kl = kl if isinstance(kl, list) else None
            except Exception:
                kl = None
            pi = pidx.get(str(code))
            f = forms_live.stock_facts(s, quotes.get(ds.to_market_code(code)), kl,
                                       ml_bars.get(s['name']), elapsed, today=date_str,
                                       pool_item=pi)
            facts.append(f)
            rows.append(f)
        grp_facts.append({'sector': grp['sector'], 'top_lbc': grp['top_lbc'], 'stocks': rows})
    return forms_live.screen(facts, pools, grp_facts)


# ---------------------------------------------------------------- 报告

def build(date_str, stage, label, prep, facts, samples, groups, quotes, idx,
          pools, boards, ml_map, repairs, au_text, forms=None):
    g = model_gate.Gate('intraday', date_str, suffix=label)
    L = []
    now = _now()
    snap = now.strftime('%H:%M')
    concept_sm = concept_summary(date_str, groups, pools)
    if date_str < '2026-12-21':        # 闸门：概念口径生效日之前不出块（保定版口径）
        concept_sm = {'口径': '概念（未启用）', '概念聚合': [], '名单外涨停（概念补标）': [],
                      '概念板块度量': {}, '池子': {}}
    # ---------- 头部
    _stage_cn = {'1030': '10:30 定时', '1400': '14:00 定时'}.get(stage, '手动')
    L.append('# %s月%s日盘中观察（%s，快照 %s）' % (int(date_str[5:7]), int(date_str[8:10]), _stage_cn, snap))
    L.append('')
    L.append('> **攒证据，不定买点。** 竞价结论与仓位不变，盘中拉升、回封、反转一律不追；'
             '本报告只验证竞价判断是延续还是被推翻，结论喂中午验证、收盘结账、次日名单更新。')
    L.append('')
    L.append('快照时刻：%s %s–%s（数据口径：个股与指数＝新浪；三池与板块榜＝东财；分时＝东财主源、腾讯备选，逐只标注）'
             % (date_str, snap, snap))
    L.append('')

    # ---------- 盘面总览
    idx_line = []
    for mc, nm in INDEX_CODES:
        q = idx.get(mc) or {}
        p = q.get('price'); pc = q.get('prev_close')
        pct = (p / pc - 1) * 100 if (p and pc) else None
        idx_line.append('%s %s' % (nm, _pct(pct)))
    up = len(pools['涨停']['items']); zb = len(pools['炸板']['items']); dt = len(pools['跌停']['items'])
    seal_rate = (up / (up + zb) * 100.0) if (up + zb) else None
    amt = None
    try:
        a = ds.index_amount(now.strftime('%Y-%m-%d'))
        amt = (a or {}).get('total')
    except Exception:
        amt = None
    L.append('**盘面总览**')
    L.append('')
    L.append('- 指数：%s' % '、'.join(idx_line))
    L.append('- 三池：涨停 **%d** 只、炸板 **%d** 只、跌停 **%d** 只，封板率 %s'
             % (up, zb, dt, ('%.1f%%' % seal_rate) if seal_rate is not None else '未核实'))
    L.append('- 两市成交额：%s（指数口径，盘中为过程值，不是收盘定格值）' % _yi(amt))
    _emo = facts.get('情绪家数') or {}
    _ow = (facts.get('一字口径') or {}).get('拆分') or (facts.get('一字口径') or {}).get('counts') or {}
    _dt_auction = _emo.get('跌停')
    L.append('- 竞价对照：竞价涨停 **%s** 只、竞价跌停 **%s** 只、竞价一字 **%s** 只（撮合价口径）、竞价虚封 **%s** 只'
             % (_emo.get('竞价涨停', '未核实'), _dt_auction if _dt_auction is not None else '未核实',
                _ow.get('一字', '未核实'), _ow.get('虚封', '未核实')))
    L.append(g.ask('i1_盘面定性', '盘面总览',
                   '一句话定性：情绪相对竞价是回暖还是转弱，依据只写上面这些盘中可观测数，不预测全天',
                   evidence={'指数': idx_line, '涨停': up, '炸板': zb, '跌停': dt,
                             '封板率': seal_rate, '成交额': amt,
                             '竞价': facts.get('情绪家数') or {}}))
    L.append('')

    # ---------- 板块承接排序
    watch_sectors = [x['sector'] for x in groups]
    new_boards = [b for b in boards
                  if (b.get('name') or '') not in watch_sectors][:8]
    L.append('## 板块承接排序')
    L.append('')
    L.append('> 顺序由大模型判定，脚本只供原始数：涨停/炸板家数、一字与开板、龙头相对均价、板块涨跌家数、成交额。')
    L.append('')
    sec_facts = []
    for grp in groups:
        rows = []
        for s in grp['stocks']:
            q = quotes.get(ds.to_market_code(s.get('code') or '')) or {}
            p = q.get('price'); pc = q.get('prev_close')
            pct = (p / pc - 1) * 100 if (p and pc) else None
            rows.append({'name': s['name'], 'role': s['role'], '现价': p, '涨幅%': pct,
                         '成交额': q.get('amount'),
                         '相对均价%': (ml_map.get(s.get('name')) or {}).get('相对均价%'),
                         '分时来源': (ml_map.get(s.get('name')) or {}).get('来源')})
        zt_in = [x['name'] for x in pools['涨停']['items'] if (x.get('hybk') or '') and
                 (x.get('hybk') in grp['sector'] or grp['sector'] in (x.get('hybk') or ''))]
        sec_facts.append({'板块': grp['sector'], '本组涨停命中': zt_in, '个股': rows})
    L.append(g.ask('i2_承接排序', '板块承接排序',
                   '把观察名单各组与竞价新方向按承接强弱编号排序（1、2、3…），每名写一句依据（回封/均价/涨跌家数/成交额），'
                   '最差的那组必须写明"无承接"的原因；只排观察名单和新方向，不扩大到全市场',
                   evidence={'观察名单各组': sec_facts,
                             '竞价新方向': [board_row(b) for b in new_boards],
                             '概念聚合（涨停池·概念口径）': concept_sm.get('概念聚合') or '未核实'}))
    L.append('')

    # ---------- 一、观察名单逐组
    L.append('## 一、观察名单逐组')
    L.append('')
    for i, grp in enumerate(groups, 1):
        rows = []
        for s in grp['stocks']:
            q = quotes.get(ds.to_market_code(s.get('code') or '')) or {}
            p = q.get('price'); pc = q.get('prev_close')
            pct = (p / pc - 1) * 100 if (p and pc) else None
            ml = ml_map.get(s.get('name')) or {}
            rows.append({'名称': s['name'], '分组': s['role'], '连板': s['lbc'],
                         '竞价预期原文': s.get('expectation'), '现价': p, '涨幅%': pct,
                         '成交额': q.get('amount'), '分时': ml})
        L.append('### %s（第 %d 组，备选身份：观察名单）' % (grp['sector'], i))
        L.append('')
        L.append(g.ask('ig%d_逐组' % i, '一、观察名单逐组·%s' % grp['sector'],
                       '本组一句话结论（延续/分化/退）＋梯队扩散或分化的证据（涨停家数增减、一字开板承接、助攻增减）'
                       '＋四类个股逐只点名（现价、涨幅、承接强弱）＋形态提示＋与竞价评价（超预期/符合预期/低于预期）的呼应：'
                       '是延续还是反转。没有数据的写未核实，不许编。',
                       evidence={'板块': grp['sector'], '本组最高板': grp['top_lbc'], '个股': rows},
                       hint='逐只点名，不许只写"分化"两字；个股名加粗。'))
        L.append('')

    # ---------- 二、新方向补充
    L.append('## 二、新方向补充（竞价非观察单靠前板块，只扫一眼）')
    L.append('')
    try:
        import concept_boards as _cb
        for _ln in _cb.render_lines(concept_sm, 8):
            L.append(_ln)
        L.append('')
    except Exception as _e:
        print('[概念口径] 渲染失败（不阻塞）：%s' % _e)
    L.append(g.ask('i9_新方向', '二、新方向补充',
                   '逐个新方向定性：单点脉冲还是扩散成片（依据涨幅、涨跌家数、领涨股、梯队高度）；'
                   '给出是否评估纳入观察名单新组的结论；必须明说"仅补充观察、不下买点"',
                   evidence={'板块榜': [board_row(b) for b in new_boards] or '未核实（板块榜取不到）',
                             '概念聚合（涨停池·概念口径，一只股可多属、重叠不加总）':
                                 concept_sm.get('概念聚合') or '未核实',
                             '观察单外涨停补概念': (concept_sm.get('名单外涨停（概念补标）') or [])[:8],
                             '概念板块度量': {k: v for k, v in (concept_sm.get('概念板块度量') or {}).items()
                                          if not str(k).startswith('_')} or '未核实'}))
    L.append('')

    # ---------- 三、负反馈源
    L.append('## 三、负反馈源（跌停股、炸板大面股所在板块）')
    L.append('')
    dt_rows = [{'名称': x.get('name'), '代码': x.get('code'), '涨幅%': x.get('change_pct'),
                '行业': x.get('hybk'), '连板': x.get('lbc')} for x in pools['跌停']['items']]
    zb_rows = sorted([x for x in pools['炸板']['items']], key=lambda x: -(x.get('open_times') or 0))[:10]
    L.append('跌停 %d 只：%s' % (len(dt_rows), '、'.join(['**%s**' % r['名称'] for r in dt_rows if r.get('名称')]) or '无'))
    L.append('')
    L.append('炸板（按炸板次数取前 10）：%s'
             % ('、'.join(['**%s**（%s 次，%s）' % (x.get('name'), x.get('open_times'), x.get('hybk'))
                           for x in zb_rows]) or '无'))
    L.append('')
    L.append(g.ask('i10_负反馈', '三、负反馈源',
                   '负反馈是收敛还是扩散：跌停家数相对竞价增/减、是否有一字跌停打开、炸板大面股集中在哪个板块；'
                   '有没有波及观察名单前排（点名是哪些）',
                   evidence={'跌停': dt_rows, '炸板前10': [{'名称': x.get('name'), '炸板次数': x.get('open_times'),
                                                          '行业': x.get('hybk')} for x in zb_rows],
                             '竞价跌停': (facts.get('情绪家数') or {}).get('竞价跌停', '未核实')}))
    L.append('')

    # ---------- 四、形态筛
    L.append('## 四、形态筛（三梯队 11 类）')
    L.append('')
    L.append('> 硬约束：跌停板打开不称**凹字**，只写**承接修复**；平台突破未核前期横盘高点一律写**无**，不做认定。')
    L.append('')
    if forms:
        L.append('**脚本命中（口径同中午第三章、收盘形态结账：涨停价 `common/volref.py`、量能 `ds.is_tianliang` 折算、'
                 '反转硬条件 `common/reversal.py`）**：')
        L.append('')
        L.extend(forms_live.render(forms))
        L.append('')
        form_facts = {'脚本四态': {k: v['状态'] for k, v in forms['items'].items()},
                      '命中': {k: v['命中'] for k, v in forms['items'].items() if v['命中']},
                      '候选': {k: v['候选'] for k, v in forms['items'].items() if v['候选']},
                      '空间板': forms.get('board')}
    else:
        L.append('**脚本命中**：未核实（形态筛未跑，不编造）')
        L.append('')
        form_facts = {'未核实': '形态筛未跑'}
    L.append(g.ask('i11_形态', '四、形态筛',
                   '按三梯队 11 类逐项给三态：确定 / 候选（写明待确认条件）/ 无。脚本已给四态与逐只依据，'
                   '你只做复核与措辞，不许改脚本算出的命中事实；缺数据的写未核实。只写盘中此刻能确认的，'
                   '和中午形态章、收盘结账互引但不在此展开；跌停打开写承接修复、平台突破未核前高写无。',
                   evidence=form_facts,
                   hint='11 类一个都不许漏：天量换手、凹字板、空间板威压、卡位传承、地天板、首阴反包、强转弱、天地板、一字加速、日内反转、平台突破。'))
    L.append('')

    # ---------- 五、与竞价呼应结论
    L.append('## 五、与竞价呼应结论')
    L.append('')
    L.append(g.ask('i12_排序修正', '五、与竞价呼应·备选排序',
                   '竞价备选排序在盘中是否被推翻：推翻必须写客观依据；没被推翻也要写明原因（例如龙头封板不可买、主线三条未过）；'
                   '明确重申仓位结论不变',
                   evidence={'竞价结论节选': au_text[:1200] or '未核实（当日竞价结论文件缺失）'}))
    L.append('')
    L.append(g.ask('i13_修复验证', '五、与竞价呼应·修复股',
                   '逐只结账竞价修复股（末段上跳但仍低开/平开）：现在翻红没有、站上分时均价没有，'
                   '分别判修复成立 / 弱修复 / 修复失败。没有修复股就写"无"',
                   evidence=[dict(r, 盘中=(ml_map.get(r['name']) or {})) for r in repairs] or '无修复股'))
    L.append('')
    nxt = {'1030': '中午复盘第四章', '1400': '收盘复盘第十一章',
           'noon': '当日午间复盘第四章'}.get(label,
          '收盘复盘第十一章（本档为收盘定格，喂当日结账与次日名单）' if label == 'close'
          else '最近的后续节点（中午或收盘）')
    L.append(g.ask('i14_后续重点', '五、与竞价呼应·后续重点',
                   '本版喂给 %s。写下一节点要盯的 2–3 件事（只写盘中可观测的触发条件），并给一字助攻动态：'
                   '新封一字、炸板打开各是谁，用来提前修正次日竞价预期，但不改当日仓位' % nxt,
                   evidence={'涨停池一字候选': [x.get('name') for x in pools['涨停']['items']
                                          if x.get('first_seal') and str(x.get('first_seal')).startswith('0925')][:10],
                             '炸板': [x.get('name') for x in zb_rows][:10]}))
    L.append('')
    L.append('---')
    L.append('')
    L.append('方法推演学习，不构成投资建议。')
    return g, '\n'.join(L)


# ---------------------------------------------------------------- 落盘/发信

def sent_marker(label, date_str):
    return os.path.join(PREP, '%s-intraday-observation-%s-email-sent.json' % (date_str, label))


def _send_or_mark(args, text, html, date_str, label, base, already_written=False):
    """发信 + 写防重标记。只发本人一个邮箱；失败不写标记（下次可重试、不盲目重试）。"""
    mark = sent_marker(label, date_str)
    if args.no_email:
        return False
    if os.path.exists(mark) and not args.force:
        print('[邮件] 已有发送标记（%s），不重发' % mark)
        return False
    cfg = mailer.load_config() or {}
    to = cfg.get('to') or []
    if isinstance(to, str):
        to = [x.strip() for x in to.split(',') if x.strip()]
    to = to[:1]                      # 盘中观察只发本人，不抄送
    subject = '%s月%s日%s盘中观察' % (int(date_str[5:7]), int(date_str[8:10]), _now().strftime('%H:%M'))
    ok = mailer.send_text(subject, mailer.md_to_plain(text), to=to, html_body=html)
    if ok:
        json.dump({'label': label, 'date': date_str, 'subject': subject, 'to': to,
                   'sent_at': _now().strftime('%F %T'),
                   'text': os.path.join(REPORTS, base + '-text.md'),
                   'html': os.path.join(REPORTS, base + '-email.html')},
                  open(mark, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print('[邮件] 发送标记已写：%s' % mark)
    else:
        print('[邮件] 未发送成功；不写标记')
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=_now().strftime('%Y-%m-%d'))
    ap.add_argument('--stage', default='manual', choices=['1030', '1400', 'manual'])
    ap.add_argument('--no-email', action='store_true')
    ap.add_argument('--force', action='store_true', help='已有发送标记也强制再发（默认防重）')
    ap.add_argument('--render-only', action='store_true',
                    help='不重新取数：用已存的 raw 稿＋当前 verdict 重出并发送（模型判定后走这条）')
    ap.add_argument('--label', default='',
                    help='手动档指定标签（如 manual-1325）：两遍执行必须带同一个 label，'
                         '否则 --render-only 找不回第一遍的 raw 稿')
    args = ap.parse_args()
    date_str = args.date
    now = _now()
    if args.label:
        label = args.label
    elif args.stage != 'manual':
        label = args.stage
    else:
        label = 'manual-%s' % now.strftime('%H%M')

    print('[盘中观察] %s 开始 日期=%s 档=%s' % (now.strftime('%F %T'), date_str, label))

    base0 = '%s-intraday-observation-%s' % (date_str, label)
    if args.render_only:
        raw_fp = os.path.join(REPORTS, base0 + '-raw.md')
        if not os.path.exists(raw_fp):
            print('[盘中观察] 找不到原始稿 %s：必须先跑一次取数（不加 --render-only）' % raw_fp)
            sys.exit(2)
        raw = open(raw_fp, encoding='utf-8').read()
        g = model_gate.Gate('intraday', date_str, suffix=label)
        g.load()
        text = g.fill(raw)
        fp_md = os.path.join(REPORTS, base0 + '-text.md')
        open(fp_md, 'w', encoding='utf-8').write(text)
        html = mailer.md_to_html(text, title='%s盘中观察' % label)
        open(os.path.join(REPORTS, base0 + '-email.html'), 'w', encoding='utf-8').write(html)
        print('[报告] %s（按判定重出）' % fp_md)
        _send_or_mark(args, text, html, date_str, label, base0)
        print('[盘中观察] 完成 %s' % _now().strftime('%F %T'))
        return

    prep, facts, samples, groups = load_watchlist(date_str)
    if not groups:
        print('[盘中观察] 当日观察名单（next_auction_prep_%s.json）缺失：不编造名单，只出盘面与负反馈' % date_str)
    au_text = read_auction_review(date_str)
    repairs = repair_candidates(samples)
    quotes, idx = fetch_quotes(groups)
    pools = fetch_pools(date_str)
    boards = fetch_boards(date_str)

    # 分时只取重点：各组龙头 + 梯队股 + 修复股（限量，控制耗时）
    ml_map = {}
    ml_bars = {}
    targets = []
    for grp in groups:
        for s in grp['stocks']:
            if s['role'] in ('龙头', '梯队股'):
                targets.append(s)
    for r in repairs:
        targets.append({'name': r['name'], 'code': (r['ths'] or '')[:6], 'ths': r.get('ths')})
    seen = set()
    for s in targets[:14]:
        if not s.get('code') or s['name'] in seen:
            continue
        seen.add(s['name'])
        bars, src = fetch_minline(s['code'], date_str)
        summ = minline_summary(bars)
        if summ:
            summ['来源'] = src
            ml_map[s['name']] = summ
        if bars:
            ml_bars[s['name']] = bars

    # 形态筛：脚本算事实（复用 forms_live：涨停价 volref、量能 is_tianliang、反转 reversal 口径）
    forms = screen_forms(date_str, groups, quotes, ml_bars, pools, now)
    if forms:
        _st = forms['items']
        print('[形态筛] ' + '／'.join('%s=%s' % (k, v['状态']) for k, v in _st.items()))

    g, text = build(date_str, args.stage, label, prep, facts, samples, groups, quotes, idx,
                    pools, boards, ml_map, repairs, au_text, forms=forms)
    raw_text = text
    text = g.fill(text)
    jf, mf = g.save_request()

    os.makedirs(REPORTS, exist_ok=True)
    base = '%s-intraday-observation-%s' % (date_str, label)
    open(os.path.join(REPORTS, base + '-raw.md'), 'w', encoding='utf-8').write(raw_text)
    fp_md = os.path.join(REPORTS, base + '-text.md')
    open(fp_md, 'w', encoding='utf-8').write(text)
    print('[报告] %s' % fp_md)
    if mf:
        print('[判定请求单] %s' % mf)
        print('[判定覆盖]', g.summary() if hasattr(g, 'summary') else '（见请求单）')

    html = mailer.md_to_html(text, title='%s盘中观察' % label)
    fp_html = os.path.join(REPORTS, base + '-email.html')
    open(fp_html, 'w', encoding='utf-8').write(html)
    # 2026-12-21 起：概念聚合表允许渲染成 <table>（md_to_html 已支持），旧的
    # "html 不许出现 table" 硬要求作废，不再告警。

    _send_or_mark(args, text, html, date_str, label, base, already_written=True)

    print('[盘中观察] 完成 %s' % _now().strftime('%F %T'))


if __name__ == '__main__':
    main()
