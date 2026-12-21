#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三梯队 11 类形态·盘中量化筛（脚本算事实，模型只定性）。

**本模块不新造口径**：11 类清单、涨停价、量能、反转硬条件全部复用仓库已有实现——
  - 11 类清单与梯队分组：`FORM_11`／`TIERS`（原在 `intraday.py`，现挪到这里，全仓库只留一份）
  - 涨停价／跌停价：`common.volref.limit_price`＋`LIMIT_TOL=0.02`
  - 涨跌幅上限（ST 5%／创业科创 20%／北交 30%／其余 10%）：`common.volref.limit_pct_for`
    （原为 `auction._limit_pct_for`，已上移到 volref，竞价与盘中同源）
  - 量能倍数：`common.datasource.is_tianliang`（当日量÷前5日均量）＋盘中按交易进度折算
  - 天量质量（换手≥20% 优质／<8% 打折）：`common.signals.tianliang_grade`
  - 日内反转硬条件（振幅≥8%、现价≥最高×0.99、最低≤昨收×0.96、成交额≥5亿）：
    `common.reversal` 的 AMPL_MIN／CLOSE_NEAR_HIGH／DIP_VS_PREV／AMOUNT_MIN
  - 分时均价与高低点：`intraday.minline_summary` 同一份 trends2 数据

盘中唯一新增的"折算"是把量能按交易进度外推：折算量 = 累计量 ÷ (已交易分钟/240)，
进度 <15%（约 09:40 前）不折算、记未核实，不外推。这条写在 `progress_of()`，改它要同步文档。

输出四态：**确定 / 候选 / 无 / 未核实**，每条带逐只命中名单与依据数字。
结论词（退潮、接力、放行…）一律不写，交给 `model_gate` 的大模型判定。

硬约束（用户定过，别改）：跌停板打开**不称凹字**，只写"承接修复"；平台突破未核前期横盘高点**写无、不认定**。
"""

import datetime

from common import datasource as ds
from common import reversal as rv
from common import signals
from common.volref import LIMIT_TOL, limit_price, limit_pct_for

# 三梯队 11 类（收盘复盘固定分类，盘中只做筛，不展开）——全仓库唯一一份
TIERS = [
    ('第一梯队', ['天量换手', '凹字板', '空间板威压']),
    ('第二梯队', ['卡位传承', '地天板', '首阴反包']),
    ('第三梯队', ['强转弱', '天地板', '一字加速', '日内反转', '平台突破']),
]
FORM_11 = [(t, list(ns)) for t, ns in TIERS]
FORMS = [n for _, ns in TIERS for n in ns]

SPACE_MIN_LBC = 3          # 空间板：最高连板 ≥3 才算"空间"
PLATFORM_RANGE_MAX = 10.0  # 横盘区间幅度上限（%）
PLATFORM_VOL_RATIO = 1.5   # 平台突破放量倍数（与天量同一 1.5 档）
MIN_PROGRESS = 0.15        # 量能折算所需最小交易进度
DIP_5PCT = 0.95            # 地天板：盘中跌破前收 5%


# ------------------------------------------------------------------ 小工具

def _f(v):
    try:
        if v in (None, '', '-'):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _at_limit(px, limit):
    return (px is not None and limit is not None and abs(px - limit) <= LIMIT_TOL)


def _fmt_pct(v):
    return ('%+.2f%%' % v) if v is not None else '未核实'


def progress_of(elapsed_min):
    """交易进度＝已交易分钟/240。刚开盘（<15%）返回 None：量能不外推。"""
    m = _f(elapsed_min)
    if m is None or m <= 0:
        return None
    p = min(m, 240.0) / 240.0
    return p if p >= MIN_PROGRESS else None


def elapsed_minutes(now, date_str):
    """已交易分钟：09:30–11:30、13:00–15:00 两段，午休与盘前不计。"""
    try:
        t = now.strftime('%H:%M')
    except Exception:
        return None
    def _m(hhmm):
        h, m = hhmm.split(':')
        return int(h) * 60 + int(m)
    cur, am_o, am_c, pm_o, pm_c = _m(t), _m('09:30'), _m('11:30'), _m('13:00'), _m('15:00')
    if cur < am_o:
        return 0
    if cur <= am_c:
        return cur - am_o
    if cur < pm_o:
        return 120
    return min(120 + (cur - pm_o), 240)


# ------------------------------------------------------------------ 单只事实

def stock_facts(s, q, kline_bars, bars, elapsed_min, today=None, turnover=None, pool_item=None):
    """一只个股的盘中形态事实。缺什么留 None，不猜。

    池数据（东财涨停/炸板池）优先于分时推断：池里给了 `open_times`／`first_seal`／`last_seal`／`turnover`，
    这是交易所口径的开板次数与首末封时间，比分钟线收盘价推断可靠，两份都有时以池为准并标注来源。
    """
    q = q or {}
    today = today or datetime.date.today().isoformat()
    code = str(s.get('code') or '')
    name = s.get('name')
    pi = pool_item or {}
    pc = _f(q.get('prev_close')) or _f(s.get('prior_close'))
    lp = limit_pct_for(code, name, s.get('limit_pct'))     # 复用 volref，竞价同源
    limit, down = limit_price(pc, lp), limit_price(pc, -lp)
    price, openp = _f(q.get('price')), _f(q.get('open'))
    high, low = _f(q.get('high')), _f(q.get('low'))
    vol, amt = _f(q.get('volume')), _f(q.get('amount'))
    f = {'名称': name, '代码': code, '连板': s.get('lbc') or pi.get('lbc') or 0, '前收': pc,
         '涨停价': limit, '跌停价': down, '涨跌幅上限%': lp, '现价': price,
         '开盘': openp, '最高': high, '最低': low, '成交量(股)': vol, '成交额': amt}
    if pc and price:
        f['涨幅%'] = round((price / pc - 1) * 100, 2)
    if pc and openp:
        f['开盘涨幅%'] = round((openp / pc - 1) * 100, 2)
    if pc and high is not None and low is not None:
        f['振幅%'] = round((high - low) / pc * 100, 2)

    f['涨停'] = _at_limit(price, limit)
    f['曾触板'] = (high is not None and _at_limit(high, limit))
    f['跌停'] = _at_limit(price, down)
    f['曾跌停'] = (low is not None and _at_limit(low, down))
    f['曾跌破5%'] = (low is not None and pc is not None and low <= pc * DIP_5PCT)
    f['低开'] = (openp is not None and pc is not None and openp < pc)
    f['深水过'] = (low is not None and pc is not None and low <= pc * rv.DIP_VS_PREV)   # 反转硬条件③

    # ---- 开板事实：池数据（open_times/first_seal/last_seal）优先，分时兜底
    pool_open = _f(pi.get('open_times'))
    if pi:
        f['池'] = ('涨停池' if pi.get('_state') == '涨停' else '炸板池')
    f['触板时间'] = _seal_hm(pi.get('first_seal'))
    f['回封时间'] = _seal_hm(pi.get('last_seal'))
    f['打开分钟'] = _minutes_between(_seal_txt(pi.get('first_seal')), _seal_txt(pi.get('last_seal'))) \
        if (pool_open and pi.get('first_seal') and pi.get('last_seal')) else None
    if pool_open is not None:
        f['打开过'] = pool_open > 0
        f['开板来源'] = '东财%s open_times=%d' % (f.get('池', '池'), int(pool_open))
    elif bars:
        prices = [(b.get('time'), _f(b.get('price'))) for b in bars if _f(b.get('price'))]
        touched = [(t, p) for t, p in prices if _at_limit(p, limit)]
        after = [(t, p) for t, p in prices if touched and t > touched[0][0] and not _at_limit(p, limit)]
        f['打开过'] = bool(touched) and bool(after)
        if not f['触板时间'] and touched:
            f['触板时间'] = touched[0][0][-5:]
        if f['打开过']:
            opened_at, last_seal = touched[0][0], None
            for i in range(1, len(prices)):
                if (not _at_limit(prices[i][1], limit)) and _at_limit(prices[i - 1][1], limit):
                    opened_at = prices[i][0]
                elif _at_limit(prices[i][1], limit) and (not _at_limit(prices[i - 1][1], limit)):
                    last_seal = prices[i][0]
            f['回封时间'] = last_seal[-5:] if last_seal else None
            f['打开分钟'] = _minutes_between(opened_at, last_seal or prices[-1][0])
        f['开板来源'] = '分时分钟线推断'
    else:
        f['打开过'] = None
        f['开板来源'] = '未核实（池与分时都没拿到）'
    f['未开板'] = bool(f['涨停']) and f['打开过'] is False
    f['分时口径'] = '分时(东财/腾讯)' if bars else '日线高低点(分时不可达)'

    # ---- 量能：复用 ds.is_tianliang，盘中按进度折算
    turn = turnover if turnover is not None else pi.get('turnover')
    prox = progress_of(elapsed_min)
    if len(kline_bars or []) >= 6:
        ok, ratio = ds.is_tianliang(kline_bars, asof_date=today)     # 当日累计量/前5日均量(手)
        if ratio:
            f['量比5日(未折算)'] = ratio
            if prox:
                f['量能倍数'] = round(ratio / prox, 2)
                f['量能口径'] = '折算全天量/前5日均量(进度%.0f%%)' % (prox * 100)
                f['天量评级'] = signals.tianliang_grade(f['量能倍数'], turnover=turn)
            else:
                f['量能口径'] = '交易进度不足15%，不折算'

    # ---- 日K：昨日阴 / 前日涨停 / 横盘平台
    hist = [b for b in (kline_bars or []) if isinstance(b, dict) and b.get('date') != today]
    f['日K根数'] = len(hist)
    if len(hist) >= 3:
        y, y2, y3 = hist[-1], hist[-2], hist[-3]
        c1, o1 = _f(y.get('close')), _f(y.get('open'))
        f['昨日阴线'] = (c1 is not None and o1 is not None and c1 < o1)
        c2, c3 = _f(y2.get('close')), _f(y3.get('close'))
        f['前日涨停'] = bool(c2 and c3 and c2 / c3 >= 1 + (lp - 0.5) / 100.0)
    plat = hist[-10:] if len(hist) >= 10 else (hist[-5:] if len(hist) >= 5 else [])
    if len(plat) >= 5:
        ph = max(_f(b.get('high')) or 0 for b in plat)
        pl = min(_f(b.get('low')) or 1e9 for b in plat)
        if ph and pl and pl < 1e9:
            f['平台高点'] = round(ph, 2)
            f['平台幅度%'] = round((ph - pl) / pl * 100, 2) if pl else None
            f['平台均量(手)'] = round(sum(_f(b.get('volume')) or 0 for b in plat) / len(plat))
    return f


def _minutes_between(t1, t2):
    try:
        a = datetime.datetime.strptime(str(t1)[-8:-3], '%H:%M')
        b = datetime.datetime.strptime(str(t2)[-8:-3], '%H:%M')
        return int((b - a).total_seconds() // 60)
    except Exception:
        return None


def _seal_txt(v):
    """东财池 first_seal/last_seal：93009 → '09:30:09'。"""
    try:
        s = str(int(v)).zfill(6)
        return '%s:%s:%s' % (s[:2], s[2:4], s[4:])
    except Exception:
        return None


def _seal_hm(v):
    t = _seal_txt(v)
    return t[:5] if t else None


def pool_index(pools):
    """东财三池 → {code: {name, lbc, open_times, turnover, first_seal, last_seal, _state}}。"""
    idx = {}
    for key, state in (('涨停', '涨停'), ('炸板', '炸板')):
        for x in ((pools or {}).get(key) or {}).get('items') or []:
            c = str(x.get('code') or '')
            if not c:
                continue
            rec = dict(x)
            rec['_state'] = state
            idx[c] = rec
    return idx


# ------------------------------------------------------------------ 11 类

def _hit(name, why):
    return {'名称': name, '依据': why}


def _item(form, status, hits=None, cands=None, note=''):
    tier = next((t for t, ns in TIERS if form in ns), '')
    return {'梯队': tier, '形态': form, '状态': status,
            '命中': hits or [], '候选': cands or [], '说明': note}


def _st(hits, cands, unknown=None):
    if hits:
        return '确定'
    if cands:
        return '候选'
    if unknown:
        return '未核实'
    return '无'


def screen(facts_list, pools=None, groups=None):
    """11 类四态。facts_list＝`stock_facts` 产物；groups=[{sector, top_lbc, stocks:[facts]}]。"""
    pools = pools or {}
    F = facts_list or []
    items = {}

    # 1 天量换手（复用 is_tianliang 折算值 + signals.tianliang_grade 质量）
    hits, cands = [], []
    for f in F:
        k = f.get('量能倍数')
        if k is None:
            continue
        grade = (f.get('天量评级') or {}).get('quality') or '质量未核实'
        base = '折算量 %.2f×前5日均量（%s），%s，涨幅 %s' % (k, f.get('量能口径', ''), grade,
                                                    _fmt_pct(f.get('涨幅%')))
        if k >= 2.0 and f.get('涨停'):
            hits.append(_hit(f['名称'], base))
        elif k >= 1.5 and (f.get('涨停') or (f.get('涨幅%') or -99) >= 7):
            cands.append(_hit(f['名称'], base))
    items['天量换手'] = _item('天量换手', _st(hits, cands), hits, cands,
                          '量能按交易进度折算，盘中是过程值；缺日K不参与本项')

    # 2 凹字板（跌停打开＝承接修复，不称凹字）
    hits, cands, notes = [], [], []
    for f in F:
        om = f.get('打开分钟')
        if f.get('曾触板') and f.get('打开过') and f.get('涨停'):
            rec = '触板 %s → 打开 → 回封 %s（打开 %s 分钟）' % (
                f.get('触板时间') or '—', f.get('回封时间') or '—', om if om is not None else '—')
            if om is not None and om < 3:
                cands.append(_hit(f['名称'], rec + '，打开过短、下杀深度未核'))
            else:
                hits.append(_hit(f['名称'], rec))
        elif f.get('曾触板') and f.get('打开过') and not f.get('涨停'):
            cands.append(_hit(f['名称'], '触板 %s 后打开，现 %s（未回封）'
                              % (f.get('触板时间') or '—', _fmt_pct(f.get('涨幅%')))))
        if f.get('曾跌停') and not f.get('跌停'):
            notes.append('%s 跌停打开＝承接修复（不称凹字）' % f['名称'])
    items['凹字板'] = _item('凹字板', _st(hits, cands), hits, cands,
                          '；'.join(notes) or '只认涨停打开后回封；打开不足3分钟只记候选')

    # 3 空间板威压（高度按"今日高度"算：池 lbc 含今日；观察单 lbc 是昨日，涨停则+1）
    b = _space_board(F, pool_index(pools))
    if (b.get('连板') or 0) >= SPACE_MIN_LBC:
        st = b.get('状态')
        if st in ('打开回封', '打开未回封', '断板'):
            why = '%d 板（空间板）盘中%s%s' % (b['连板'], st,
                                            ('，回封 ' + b['回封时间']) if b.get('回封时间') else
                                            ('，现在 %s' % _fmt_pct(b.get('涨幅%'))))
            items['空间板威压'] = _item('空间板威压', '确定', [_hit(b['名称'], why)], [],
                                    '高度打开＝压制兑现，尾盘回封与否决定放行')
        elif st == '封死':
            items['空间板威压'] = _item('空间板威压', '候选', [],
                                    [_hit(b['名称'], '%d 板（空间板）盘中未开板，威压未释放' % b['连板'])],
                                    '封死＝压制在，打开＝压制兑现')
        else:
            items['空间板威压'] = _item('空间板威压', '未核实', [],
                                    [_hit(b['名称'], '%d 板，开板状态取不到' % b['连板'])], '缺池与分时数据')
    else:
        items['空间板威压'] = _item('空间板威压', '无', [], [],
                                '全市场最高连板 < %d，无空间板' % SPACE_MIN_LBC)

    # 4 卡位传承
    hits, cands = [], []
    for grp in (groups or []):
        top = grp.get('top_lbc') or 0
        if top < 2:
            continue
        stocks = grp.get('stocks') or []
        leader = next((x for x in stocks if (x.get('连板') or 0) >= top), None)
        for x in stocks:
            lb = x.get('连板') or 0
            if lb >= top or not x.get('涨停') or lb + 1 < top:
                continue
            ev = '低位股 %s 今日封板（今日 %d 板）vs 组内原最高板 %s（昨日 %d 板，今日 %s）' % (
                x['名称'], lb + 1, (leader or {}).get('名称', '—'), top, _fmt_pct((leader or {}).get('涨幅%')))
            if leader and (leader.get('涨幅%') or 0) < 0:
                hits.append(_hit(x['名称'], ev))
            else:
                cands.append(_hit(x['名称'], ev))
    items['卡位传承'] = _item('卡位传承', _st(hits, cands), hits, cands, '需收盘高度定格；旧龙头未走弱只记候选')

    # 5 地天板
    hits = [_hit(f['名称'], '盘中最低 %s（%s），现涨停 %s' % (
        f.get('最低'), _fmt_pct((f['最低'] / f['前收'] - 1) * 100) if (f.get('最低') and f.get('前收')) else '—',
        f.get('涨停价'))) for f in F if f.get('曾跌破5%') and f.get('涨停')]
    items['地天板'] = _item('地天板', '确定' if hits else '无', hits, [], '低开或盘中跌超5%拉至涨停封死才算')

    # 6 首阴反包
    hits, cands = [], []
    for f in F:
        if not (f.get('前日涨停') and f.get('昨日阴线')):
            continue
        if f.get('涨停'):
            hits.append(_hit(f['名称'], '日K：前日涨停、昨日首阴，今日反包涨停'))
        elif (f.get('涨幅%') or -99) >= 7:
            cands.append(_hit(f['名称'], '日K：前日涨停、昨日首阴，今日 %s 未封' % _fmt_pct(f.get('涨幅%'))))
    items['首阴反包'] = _item('首阴反包', _st(hits, cands), hits, cands, '依赖日K，缺K不判')

    # 7 强转弱
    hits, cands = [], []
    for f in F:
        op = f.get('开盘涨幅%')
        if op is None or not f.get('曾触板'):
            continue
        if op >= 3 and (f.get('涨幅%') or 0) < 0:
            hits.append(_hit(f['名称'], '高开 %s、冲板后翻绿 %s' % (_fmt_pct(op), _fmt_pct(f.get('涨幅%')))))
        elif op >= 3 and (f.get('涨幅%') or 0) < 3:
            cands.append(_hit(f['名称'], '高开 %s、冲板后回落至 %s' % (_fmt_pct(op), _fmt_pct(f.get('涨幅%')))))
    items['强转弱'] = _item('强转弱', _st(hits, cands), hits, cands, '高开+触板是前提')

    # 8 天地板
    hits = [_hit(f['名称'], '曾触涨停 %s，现触及跌停 %s' % (f.get('涨停价'), f.get('跌停价')))
            for f in F if f.get('曾触板') and f.get('跌停')]
    cands = [_hit(f['名称'], '曾触涨停，现 %s（接近跌停）' % _fmt_pct(f.get('涨幅%')))
             for f in F if f.get('曾触板') and not f.get('跌停') and (f.get('涨幅%') or 0) <= -7]
    items['天地板'] = _item('天地板', _st(hits, cands), hits, cands, '涨停打开跌至跌停才算')

    # 9 一字加速
    hits = [_hit(f['名称'], '%d 连板，涨停 %s 未开板' % (f.get('连板'), f.get('涨停价')))
            for f in F if f.get('涨停') and f.get('未开板') and (f.get('连板') or 0) >= 2]
    items['一字加速'] = _item('一字加速', '确定' if hits else '无', hits, [], '只定高度、不计买点')

    # 10 日内反转（复用 common/reversal 定版硬条件，收盘价→现价）
    hits, cands = [], []
    for f in F:
        amp, price, high, amt = f.get('振幅%'), f.get('现价'), f.get('最高'), f.get('成交额')
        if amp is None or price is None or high is None:
            continue
        conds = (amp >= rv.AMPL_MIN and price >= high * rv.CLOSE_NEAR_HIGH
                 and f.get('深水过') and (amt or 0) >= rv.AMOUNT_MIN)
        why = '振幅 %.2f%%、最低 %s、现价距最高 %s、成交额 %.2f亿' % (
            amp, _fmt_pct((f['最低'] / f['前收'] - 1) * 100) if (f.get('最低') and f.get('前收')) else '—',
            _fmt_pct((price / high - 1) * 100), (amt or 0) / 1e8)
        if conds and (f.get('涨幅%') or 0) > 0:
            hits.append(_hit(f['名称'], why))
        elif amp >= rv.AMPL_MIN and (f.get('涨幅%') or 0) > 0:
            cands.append(_hit(f['名称'], why + '（硬条件未全满足）'))
    items['日内反转'] = _item('日内反转', _st(hits, cands), hits, cands,
                          '口径同收盘：振幅≥%.0f%%、现价≥最高×%.2f、最低≤昨收×%.2f、成交额≥%.0f亿'
                          % (rv.AMPL_MIN, rv.CLOSE_NEAR_HIGH, rv.DIP_VS_PREV, rv.AMOUNT_MIN / 1e8))

    # 11 平台突破（未核前高写无）
    hits, cands, unknown = [], [], []
    for f in F:
        rng, ph = f.get('平台幅度%'), f.get('平台高点')
        if rng is None or ph is None:
            if (f.get('涨幅%') or 0) >= 5:
                unknown.append('%s（缺日K，前高未核，按规则不认定）' % f['名称'])
            continue
        if rng > PLATFORM_RANGE_MAX:
            continue
        price = f.get('现价')
        if not price or price <= ph * 1.002:
            continue
        k = f.get('量能倍数')
        if k is not None and k >= PLATFORM_VOL_RATIO:
            hits.append(_hit(f['名称'], '前 %d 日横盘区间 %.2f%%、前高 %.2f，现价 %.2f 放量 %.2f×'
                             % (min(f.get('日K根数') or 0, 10), rng, ph, price, k)))
        else:
            cands.append(_hit(f['名称'], '突破前高 %.2f（现价 %.2f），量能 %s 未达 %.1f×'
                              % (ph, price, ('%.2f×' % k) if k is not None else '未核实', PLATFORM_VOL_RATIO)))
    items['平台突破'] = _item('平台突破', _st(hits, cands, unknown), hits, cands,
                          '；'.join(unknown) or '未核横盘前高一律不认定')

    return {'items': items, 'order': FORMS, 'board': b}


def _space_board(F, pidx):
    """空间板＝今日高度最高的连板股。

    高度口径：东财池 `lbc` 已含今日；观察单 `lbc` 是昨日高度，今日涨停才 +1。
    状态：封死／打开回封／打开未回封／断板（未触板），同高度优先取"还封着或打开过"的那只。
    """
    cands = []
    for x in F:
        h = (x.get('连板') or 0) + (1 if x.get('涨停') else 0)
        if x.get('涨停'):
            st = '封死' if x.get('未开板') else '打开回封'
        elif x.get('曾触板'):
            st = '打开未回封'
        elif x.get('连板'):
            st = '断板'
        else:
            st = '未核实'
        cands.append({'名称': x['名称'], '代码': x.get('代码'), '连板': h, '状态': st,
                      '涨幅%': x.get('涨幅%'), '回封时间': x.get('回封时间'),
                      '打开过': (None if x.get('打开过') is None else x['打开过'])})
    for c, x in (pidx or {}).items():
        lb = int(x.get('lbc') or 0)
        ot = _f(x.get('open_times'))
        sealed = (x.get('_state') == '涨停')
        st = ('封死' if sealed and (ot or 0) == 0 else ('打开回封' if sealed else '打开未回封'))
        cands.append({'名称': x.get('name'), '代码': c, '连板': lb, '状态': st,
                      '涨幅%': (_f(x.get('change_pct')) if _f(x.get('change_pct')) is None
                               else round(_f(x.get('change_pct')), 2)),
                      '回封时间': _seal_hm(x.get('last_seal')) if (ot or 0) > 0 else None,
                      '打开过': (ot > 0) if ot is not None else None})
    if not cands:
        return {}
    rank = {'打开回封': 0, '封死': 1, '打开未回封': 0, '断板': 2, '未核实': 3}
    cands.sort(key=lambda c: (-(c['连板'] or 0), rank.get(c['状态'], 3)))
    return cands[0]


def render(screen_res, max_hits=4):
    """渲染成报告可直接用的几行（不用表格，遵守格式硬要求）。

    一行一类：`- **形态**：确定/候选/无` + `确定：…；候选：…`，命中和候选分开标，别混成一句。
    """
    L = []
    for form in screen_res['order']:
        it = screen_res['items'][form]
        seg = []
        for label, key in (('确定', '命中'), ('候选', '候选')):
            rows = [(h['名称'], h['依据']) for h in it.get(key) or []][:max_hits]
            if rows:
                seg.append('%s：%s' % (label, '；'.join('**%s**（%s）' % (n, w) for n, w in rows)))
        line = '- **%s**：%s' % (form, it['状态'])
        if seg:
            line += '——' + '｜'.join(seg)
        if it.get('说明'):
            line += '。%s' % it['说明']
        L.append(line)
    return L
