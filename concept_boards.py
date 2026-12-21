# -*- coding: utf-8 -*-
"""概念口径（2026-12-21 落地）：把个股的东财概念标签聚合成板块层证据。

为什么要有这一层：观察名单按**行业板块**分组，涨停池里经常出现"行业对不上、概念对得上"
的票（鹿山新材 603051 → 人形机器人），按行业看就是漏检。这一层补的是**概念归属**，
判定口径一个字不改（盘中观察 15 点、收盘 14 章都不动），只给大模型多一列事实。

分工（不许越界）：
  脚本层：批量查东财概念、按池聚合计数、给观察单外涨停标概念、算概念板块的涨幅/家数/成交额。
  大模型层：扩散成片、新方向是否纳入观察名单、助攻是否同一个概念、承接排序里概念权重多少。
  所以本模块**不出结论、不给买点**，只写"谁属于哪个概念、几家"。

数据通道（按可用性逐级回退，全部东财口径，回退来源必须标注）：
  ① 东财数据中心 RPT_F10_CORETHEME_BOARDTYPE 按 SECURITY_CODE 批量反查（本机 push2 被拦时的主通道，
     一行一个板块，含行业与全部概念标签）；
  ② datasource.em_industries（push2 ulist.np f100/f103，多节点回退，可用时应作首选）；
  ③ 新浪概念成分反查（datasource._fallback().industries）。
取到的标签统一过 common/concept_filter 清洗：沪股通/融资融券/指数成分/百日新高/昨日涨停/地域板块
这类非题材噪声剔掉，只留题材概念用于聚合。

用法：
  python3 concept_boards.py --date 2026-12-21 --task intraday      # 看涨停池概念聚合
  python3 concept_boards.py --date 2026-12-21 --task intraday --json
  python3 concept_boards.py --date 2026-12-21 --codes 603051,600376 # 只看几只
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, OrderedDict

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from common import datasource as ds          # noqa: E402
from common import concept_filter as cf      # noqa: E402

CACHE = os.path.join(ROOT, 'data', 'cache')
PREP = os.path.join(ROOT, 'data', 'prep')
CACHE_FILE = os.path.join(CACHE, 'concept_map.json')
CACHE_TTL_DAYS = 3          # 概念标签变化很慢，三天内复用
BATCH = 40                  # 数据中心 in(...) 单次查询的代码数上限
CONCEPT_RELEASE = '2026-12-21'   # 概念口径生效日：之前的日期一律不出概念块（保 12-18 定版 md5）
CACHE_V = 3                 # 清洗规则变了就加一版，旧缓存里的 concepts 自动重算（boards 不用重抓）
DC_REPORT = 'RPT_F10_CORETHEME_BOARDTYPE'


def _code6(code) -> str:
    return re.sub(r'\D', '', str(code or ''))[:6]


def _load_cache() -> dict:
    try:
        return json.load(open(CACHE_FILE, encoding='utf-8'))
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    try:
        os.makedirs(CACHE, exist_ok=True)
        json.dump(cache, open(CACHE_FILE, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception as e:
        print('[概念] 缓存写入失败：%s' % e)


def _dc_batch(codes):
    """数据中心批量反查：返回 {code6: {'industry': [...], 'boards': [...]}}。"""
    out = {}
    codes = [c for c in codes if len(c) == 6]
    for i in range(0, len(codes), BATCH):
        chunk = codes[i:i + BATCH]
        flt = '(SECURITY_CODE in (%s))' % ','.join('"%s"' % c for c in chunk)
        try:
            rows = ds._dc_get(DC_REPORT, 'SECURITY_CODE,BOARD_NAME,BOARD_TYPE',
                              page_size=1000, filter_expr=flt, pages=4)
        except Exception as e:
            print('[概念] 数据中心查询失败（%d 只）：%s' % (len(chunk), e))
            continue
        for r in rows:
            c = _code6(r.get('SECURITY_CODE'))
            nm = (r.get('BOARD_NAME') or '').strip()
            if not c or not nm:
                continue
            box = out.setdefault(c, {'industry': [], 'boards': []})
            if (r.get('BOARD_TYPE') or '') == '行业':
                box['industry'].append(nm)
            else:
                box['boards'].append(nm)
    return out


def stock_boards(codes, date_str=None, refresh=False):
    """{code6: {'industry': str, 'boards': [全量标签], 'concepts': [题材概念], 'source': str}}"""
    cache = _load_cache()
    want = OrderedDict((c, None) for c in (_code6(x) for x in codes) if len(c) == 6)
    need = []
    for c in want:
        rec = cache.get(c) or {}
        if refresh or not rec.get('concepts') or rec.get('v') != CACHE_V:
            need.append(c)
    stale = [c for c in need if (cache.get(c) or {}).get('boards')
             and (cache[c].get('v') != CACHE_V)]
    for c in stale:
        cache[c]['concepts'] = cf.clean(cache[c]['boards'])
        cache[c]['v'] = CACHE_V
    need = [c for c in need if c not in stale]
    if need:
        dc = _dc_batch(need)
        for c in need:
            box = dc.get(c)
            if box and (box['boards'] or box['industry']):
                cache[c] = {'industry': '/'.join(box['industry']),
                            'boards': box['boards'],
                            'concepts': cf.clean(box['boards']),
                            'source': '东财数据中心', 'v': CACHE_V}
        # 数据中心没覆盖到的，退回 ulist（push2 可用时更快），再不行留空
        lack = [c for c in need if not (cache.get(c) or {}).get('concepts')]
        if lack:
            try:
                info = ds.em_industries(lack) or {}
            except Exception:
                info = {}
            for c, v in info.items():
                k = _code6(c)
                tags = [x for x in (v.get('concepts') or '').split(',') if x.strip()]
                if not tags and not v.get('industry'):
                    continue
                cache[k] = {'industry': v.get('industry') or '',
                            'boards': tags,
                            'concepts': cf.clean(tags),
                            'source': '东财push2(ulist)', 'v': CACHE_V}
        _save_cache(cache)
    out = {}
    for c in want:
        rec = cache.get(c) or {}
        out[c] = {'industry': rec.get('industry') or '',
                  'boards': rec.get('boards') or [],
                  'concepts': rec.get('concepts') or [],
                  'source': rec.get('source') or '未取到'}
    return out


def load_watchlist(date_str):
    """观察名单：返回 (codes集合, {code: 组名}, [组名...])。取不到就空，不编造。"""
    fp = os.path.join(PREP, 'next_auction_prep_%s.json' % date_str)
    try:
        prep = json.load(open(fp, encoding='utf-8'))
    except Exception:
        return set(), {}, []
    codes, sector_of, sectors = set(), {}, []
    for g in prep.get('groups') or []:
        sec = g.get('sector') or g.get('title') or ''
        if sec:
            sectors.append(sec)
        for s in g.get('stocks') or []:
            c = _code6(s.get('code') or s.get('thscode'))
            if c:
                codes.add(c)
                sector_of[c] = sec
    return codes, sector_of, sectors


def load_pool(date_str, task='intraday'):
    """取当日涨停池（东财三池之一），失败返回 []。"""
    d = date_str.replace('-', '')
    try:
        items, _total, _err = ds.em_limit_up(d)
        return [{'code': _code6(x.get('code')), 'name': x.get('name'),
                 'lbc': x.get('lbc'), 'hybk': x.get('hybk')} for x in (items or [])]
    except Exception as e:
        print('[概念] 涨停池取数失败：%s' % e)
        return []


def aggregate(items, date_str=None, watch=None, min_count=1):
    """按概念聚合一个股票池。

    items: [{'code','name',...}]
    watch: 观察名单 code 集合（None 表示不做内外区分）
    返回 {'concepts': [...], 'by_stock': {...}, 'outside_hits': [...], 'unverified': [...]}
    """
    items = [x for x in (items or []) if x.get('code')]
    boards = stock_boards([x['code'] for x in items], date_str)
    watch = watch if watch is not None else set()
    by_stock, unverified = {}, []
    tally = {}
    for x in items:
        c = x['code']
        info = boards.get(c) or {}
        cons = info.get('concepts') or []
        if not cons:
            unverified.append(x.get('name') or c)
            continue
        outside = bool(watch) and c not in watch      # 观察单没取到时不分内外，绝不默认"全在名单内"
        by_stock[c] = {'name': x.get('name'), 'concepts': cons,
                       'industry': info.get('industry') or '',
                       'outside': outside, 'lbc': x.get('lbc')}
        for t in cons:
            box = tally.setdefault(t, {'concept': t, 'count': 0, 'stocks': [],
                                       'outside_stocks': [], 'in_watch': 0, 'outside': 0})
            box['count'] += 1
            box['stocks'].append(x.get('name') or c)
            if outside:
                box['outside'] += 1
                box['outside_stocks'].append(x.get('name') or c)
            elif watch:
                box['in_watch'] += 1
    rows = sorted(tally.values(), key=lambda r: (-r['count'], -r['outside'], r['concept']))
    rows = [r for r in rows if r['count'] >= min_count]
    outside_hits = [{'name': v['name'], 'code': k, 'lbc': v['lbc'],
                     'industry': v['industry'], 'concepts': v['concepts']}
                    for k, v in by_stock.items() if v['outside']]
    outside_hits.sort(key=lambda r: (-(r.get('lbc') or 0), r.get('name') or ''))
    return {'concepts': rows, 'by_stock': by_stock, 'watch_ok': bool(watch),
            'outside_hits': outside_hits, 'unverified': unverified,
            'pool_size': len(items),
            'covered': len(by_stock),
            'source': '东财概念标签＋concept_filter 清洗（非题材噪声已剔）'}


def board_metrics(names, date_str=None, top=6):
    """概念板块的涨幅/领涨/家数/成交额（只算 top 个，成分股加总，口径写明）。

    push2 板块列表在本机被拦时，涨幅走数据中心报表（em_boards 已含该回退），
    家数与成交额只能用"成分股加总"，此时 members/up/down/amount_yi 来自全市场快照。
    """
    names = [n for n in (names or [])][:top]
    if not names:
        return {}
    pct_map, leader_map, via = {}, {}, ''
    try:
        boards = ds.em_boards('concept', date_str=date_str) or []
        for b in boards:
            nm = b.get('name')
            if not nm:
                continue
            pct_map[nm] = b.get('pct')
            leader_map[nm] = b.get('leader') or b.get('leader_inflow')
            via = via or (b.get('via') or b.get('source') or '')
    except Exception as e:
        print('[概念] 板块榜取数失败：%s' % e)
    out = {}
    for n in names:
        out[n] = {'pct': pct_map.get(n), 'leader': leader_map.get(n) or '未核实'}
    try:
        cap = ds.board_capacity(names) or {}
    except Exception as e:
        print('[概念] 成分加总失败：%s' % e)
        cap = {}
    for n in names:
        c = cap.get(n) or {}
        out[n].update({'members': c.get('members'), 'up': c.get('up'),
                       'down': c.get('down'), 'amount_yi': c.get('amount_yi'),
                       'cap_note': c.get('note') or c.get('source') or '未核实'})
    out['_via'] = via or '未核实'
    return out


def summary(date_str, items=None, watch=None, sectors=None, top=12, top_metrics=6):
    """给判定请求单/报告用的完整概念口径证据包。"""
    if items is None:
        items = load_pool(date_str)
    if watch is None:
        watch, _sector_of, sectors = load_watchlist(date_str)
    agg = aggregate(items, date_str, watch=watch)
    rows = agg['concepts'][:top]
    metrics = board_metrics([r['concept'] for r in rows], date_str, top=top_metrics)
    return {'口径': '概念（东财概念标签，已剔非题材噪声）',
            '数据源': agg['source'],
            '观察单内外': ('已区分' if agg.get('watch_ok') else '观察单未取到，内外不分（不按"全在名单内"处理）'),
            '池子': {'涨停/池内只数': agg['pool_size'], '标到概念只数': agg['covered'],
                     '未取到概念': agg['unverified']},
            '观察单组（行业口径）': sectors or [],
            '概念聚合': [{'概念': r['concept'], '涨停家数': r['count'],
                          '名单内': r['in_watch'], '名单外': r['outside'],
                          '个股': r['stocks'],
                          '名单外个股': r['outside_stocks']} for r in rows],
            '名单外涨停（概念补标）': agg['outside_hits'],
            '概念板块度量': metrics,
            '说明': '脚本只给计数与度量；扩散成片、是否纳入新组、助攻概念边界、承接概念权重由大模型判定。'}


def render_lines(sm, max_concepts=10):
    """把 summary 渲染成几行 Markdown（给报告正文用）。"""
    L = []
    pool = sm.get('池子') or {}
    if sm.get('观察单内外') and sm.get('观察单内外') != '已区分':
        L.append('> 口径提示：%s。' % sm['观察单内外'])
    L.append('> 概念口径：%s；池内 %s 只、标到概念 %s 只%s。'
             % (sm.get('口径'), pool.get('涨停/池内只数'), pool.get('标到概念只数'),
                '' if not pool.get('未取到概念') else '，未取到概念：%s' % '、'.join(pool['未取到概念'][:6])))
    L.append('')
    rows = (sm.get('概念聚合') or [])[:max_concepts]
    if rows:
        L.append('| 概念 | 涨停家数 | 名单内 | 名单外 | 个股 |')
        L.append('| --- | --- | --- | --- | --- |')
        for r in rows:
            L.append('| %s | %d | %d | %d | %s |'
                     % (r['概念'], r['涨停家数'], r['名单内'], r['名单外'], '、'.join(r['个股'][:8])))
    else:
        L.append('概念聚合未取到（东财概念标签不可用），记未核实。')
    m = {k: v for k, v in (sm.get('概念板块度量') or {}).items() if not str(k).startswith('_')}
    if m:
        L.append('')
        parts = []
        for k, v in m.items():
            if k.startswith('_'):
                continue
            seg = '**%s** 涨幅%s%%' % (k, v.get('pct') if v.get('pct') is not None else '未核实')
            if v.get('up') is not None or v.get('down') is not None:
                seg += '、%s涨/%s跌' % (v.get('up'), v.get('down'))
            if v.get('amount_yi') is not None:
                seg += '、成交 %.1f 亿' % float(v['amount_yi'])
            if v.get('leader') and v.get('leader') != '未核实':
                seg += '、领涨 %s' % v['leader']
            parts.append(seg)
        L.append('概念板块度量（前 %d 个，涨跌家数与成交额为成分股加总）：%s'
                 % (len(parts), '；'.join(parts)))
    out = sm.get('名单外涨停（概念补标）') or []
    if out:
        L.append('')
        L.append('**观察单外涨停补概念**（%d 只，按行业口径会漏、按概念口径能归组）：' % len(out))
        for r in out[:10]:
            L.append('- %s（%s，%s%s）→ %s'
                     % (r['name'], r['code'], r.get('industry') or '行业未核实',
                        '' if not r.get('lbc') else '，%d板' % r['lbc'],
                        '、'.join((r.get('concepts') or [])[:6]) or '未核实'))
    return L


def assist_boundary(groups, assist_map, date_str=None):
    """竞价助攻的概念边界核对（只核对，不改一字助攻计数）。

    groups: prep 的 groups（含 sector + stocks[code/name]）
    assist_map: {组名: [助攻股名...]}
    返回 {组名: {'组内概念': [...], '助攻': [{'name','概念','同概念':[...],'结论'}], '同源': n, '不同源': n}}
    结论口径：助攻股与组内任一成员至少共享 1 个题材概念 → 同源；否则 → 不同源（只提示，不否决）。
    """
    if not assist_map:
        return {}
    groups = list(groups or [])
    want = []
    for g in groups:
        for s in (g.get('stocks') or []):
            c = _code6(s.get('code') or s.get('thscode'))
            if c:
                want.append(c)
    names = []
    for v in assist_map.values():
        names.extend(v or [])
    name2code = {}
    try:
        items, _t, _e = ds.em_limit_up((date_str or '').replace('-', ''))
        for x in items or []:
            name2code[(x.get('name') or '').strip()] = _code6(x.get('code'))
    except Exception:
        items = []
    for n in names:
        c = name2code.get((n or '').strip())
        if c:
            want.append(c)
    boards = stock_boards(want, date_str)
    out = {}
    for g in groups:
        sec = g.get('sector') or g.get('title') or ''
        group_cons = set()
        for s in (g.get('stocks') or []):
            c = _code6(s.get('code') or s.get('thscode'))
            group_cons |= set((boards.get(c) or {}).get('concepts') or [])
        rows, same, diff = [], 0, 0
        for n in (assist_map.get(sec) or []):
            c = name2code.get((n or '').strip())
            cons = set((boards.get(c) or {}).get('concepts') or [])
            shared = sorted(cons & group_cons)
            if cons and group_cons:
                same += 1 if shared else 0
                diff += 0 if shared else 1
                verdict = '同源' if shared else '不同源'
            else:
                verdict = '未核实'
            rows.append({'name': n, '概念': sorted(cons)[:6], '同概念': shared[:6], '结论': verdict})
        out[sec] = {'组内概念': sorted(group_cons)[:8], '助攻': rows, '同源': same, '不同源': diff}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description='概念口径聚合（只给证据，不出结论）')
    ap.add_argument('--date', required=True)
    ap.add_argument('--task', default='intraday',
                    choices=['intraday', 'auction', 'noon', 'close', 'newhigh'])
    ap.add_argument('--codes', default='', help='只看这几只（逗号分隔），默认当日涨停池')
    ap.add_argument('--top', type=int, default=12)
    ap.add_argument('--no-metrics', action='store_true', help='不查概念板块涨幅/家数（更快）')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--out', default='', help='把 Markdown 追加写入该文件')
    a = ap.parse_args(argv)

    if a.codes:
        items = [{'code': _code6(c), 'name': _code6(c)} for c in a.codes.split(',') if c.strip()]
        watch, _so, sectors = load_watchlist(a.date)
    else:
        items = load_pool(a.date, a.task)
        watch, _so, sectors = load_watchlist(a.date)
    sm = summary(a.date, items=items, watch=watch, sectors=sectors,
                 top=a.top, top_metrics=0 if a.no_metrics else min(6, a.top))
    if a.json:
        print(json.dumps(sm, ensure_ascii=False, indent=1))
        return 0
    lines = render_lines(sm)
    text = '\n'.join(lines)
    print(text)
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, 'a', encoding='utf-8') as f:
            f.write('\n' + text + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
