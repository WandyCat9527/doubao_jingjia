# -*- coding: utf-8 -*-
"""
中午复盘（11:31 推送）—— 竞价系统子功能，与其余三个输出共用同一套方法。

方法：情绪为道、主线为法、抢筹为术、助攻为器，只做天量龙头弱转强。
中午只判进度、不下最终结论、不产生任何新买点；唯一买点是 09:25 竞价抢筹上跳弱转强。

用法：
  python3 noon_review.py --date 2026-12-17            # 当日 11:30 实盘（盘中运行）
  python3 noon_review.py --date 2026-12-17 --replay   # 事后回放：用 30 分钟K还原 11:30 快照

数据源（与竞价系统一致）：
  1) 新浪批量行情 / 30分钟K：指数与观察股 11:30 收盘价、涨跌幅、开盘价、最高最低
  2) 东财涨停/炸板/跌停池：家数、封板率、连板梯队、首封时间、炸板次数、行业构成
  3) 当日预备文件 next_auction_prep_<today>.json + 当日竞价结论 collect_<today>.json
  4) 前几日 review_analysis_<prev>.json：梯队天数、龙头5日涨幅核实值（不临时重算冒充精确值）

口径纪律：未核实项明说，不编造家数/5日涨幅/成交额/名单；一只股只归一个概念；
         只触及涨停未封板不计涨停；同花顺与东财池口径不同，不混用不相减。
"""
from common import prior as _prior
from common import intraday_ref as _iref
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import os
import re
import sys
import json
import argparse
import datetime
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import datasource as ds
from common import model_gate
from common import mailer
from common import ths_cross as cx
from review_engine import (load_config, prev_trade_day, next_trade_day,
                           hybk_to_concept, CONCEPT_MERGE)

HERE = os.path.dirname(os.path.abspath(__file__))
PREP_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))
REPORT_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'reports'))

MIN_B = ('https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/'
         'CN_MarketDataService.getKLineData?symbol={}&scale=30&ma=no&datalen={}')
_K30 = {}


def b(s):
    return '**%s**' % s if s else '**未核实**'


def pct(x, nd=2):
    return '未核实' if x is None else ('%+.2f%%' % x)


# ---------------- 11:30 快照 ----------------

def k30(market_code, datalen=24):
    """新浪30分钟K（含当日 11:30 那根）。返回 bar 列表或 None。"""
    if market_code in _K30:
        return _K30[market_code]
    url = MIN_B.format(market_code, datalen)
    try:
        req = urllib.request.Request(url, headers={
            'Referer': 'https://finance.sina.com.cn', 'User-Agent': 'Mozilla/5.0'})
        txt = urllib.request.urlopen(req, timeout=8).read().decode('utf-8', 'ignore')
        m = re.search(r'\((.*)\)', txt, re.S)
        bars = json.loads(m.group(1)) if m else None
    except Exception:
        bars = None
    if not isinstance(bars, list) or not bars:
        try:
            import time
            time.sleep(0.6)
            req = urllib.request.Request(url, headers={
                'Referer': 'https://finance.sina.com.cn', 'User-Agent': 'Mozilla/5.0'})
            txt = urllib.request.urlopen(req, timeout=8).read().decode('utf-8', 'ignore')
            m = re.search(r'\((.*)\)', txt, re.S)
            bars = json.loads(m.group(1)) if m else None
        except Exception:
            bars = bars
    _K30[market_code] = bars
    return bars


def half_day(market_code, date_str):
    """从 30 分钟K还原该日 09:30 开盘、11:30 收盘、上午最高/最低。"""
    bars = k30(market_code)
    if not isinstance(bars, list):
        return None
    today = [x for x in bars if str(x.get('day', '')).startswith(date_str)]
    if not today:
        return None
    # 只取上午（时间标签含秒：'2026-12-17 11:30:00'），11:30 那根即上午收盘
    morning = [x for x in today if str(x['day'])[11:19] <= '11:30:00']
    if not morning:
        return None
    noon = next((x for x in morning if str(x['day'])[11:16] == '11:30'), None)
    first = morning[0]
    try:
        return {
            'open': float(first['open']),
            'close': float(noon['close']) if noon else float(today[-1]['close']),
            'high': max(float(x['high']) for x in morning),
            'low': min(float(x['low']) for x in morning),
            'at_noon': bool(noon),
        }
    except Exception:
        return None


def prior_close_of(code, date_str):
    """前收：优先 30分钟K 上一交易日收盘，兜底日K。"""
    bars = k30(ds.to_market_code(code))
    if isinstance(bars, list):
        idx = next((i for i, x in enumerate(bars) if str(x.get('day', '')).startswith(date_str)), None)
        if idx:
            try:
                return float(bars[idx - 1]['close'])
            except Exception:
                pass
    kb = ds.sina_kline(ds.to_market_code(code), 30)
    if isinstance(kb, list):
        i = next((k for k, x in enumerate(kb) if x['date'] == date_str), None)
        if i and i > 0:
            return kb[i - 1]['close']
        if i is None and kb:
            return kb[-1]['close']
    return None


def limit_pct(code, name=''):
    c = str(code)
    if c.startswith(('30', '688')):
        return 20.0 if not (name or '').upper().startswith('N') else 44.0
    if c.startswith(('8', '4')):
        return 30.0
    return 10.0


def fmt_seal(t):
    """东财首封时间 92500/143000 -> HH:MM:SS；缺值写未核实。"""
    try:
        t = int(t)
    except Exception:
        return '未核实'
    if t <= 0:
        return '未核实'
    hh, mm, ss = t // 10000, (t // 100) % 100, t % 100
    return '%02d:%02d:%02d' % (hh, mm, ss)


def near(a, bb, tol=0.006):
    return a is not None and bb is not None and abs(a - bb) <= max(tol, bb * 0.0015)


def collect(date_str, replay):
    """采集 11:30 口径快照。live=盘中直采；replay=30分钟K还原。"""
    prep_fp = os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % date_str)
    prep = json.load(open(prep_fp, encoding='utf-8')) if os.path.exists(prep_fp) else {}
    ymd = date_str.replace('-', '')
    lu, lu_tot, e1 = ds.em_limit_up(ymd)
    lb, lb_tot, e2 = ds.em_limit_break(ymd)
    ld, ld_tot, e3 = ds.em_limit_down(ymd)

    idx_cfg = load_config().get('indices') or {
        '上证指数': 'sh000001', '深证成指': 'sz399001',
        '创业板指': 'sz399006', '科创50': 'sh000688',
    }
    idx = {}
    half_amount = None
    if not replay:
        q = ds.sina_quotes(list(idx_cfg.values())) or {}
        for name, code in idx_cfg.items():
            v = q.get(ds.to_market_code(code)) if isinstance(q, dict) else None
            if isinstance(v, dict) and v.get('price') and v.get('prev_close'):
                idx[name] = {'price': v['price'], 'pct': round((v['price'] / v['prev_close'] - 1) * 100, 2),
                             'prev_close': v['prev_close']}
        a_sh = (q.get('sh000001') or {}).get('amount') if isinstance(q, dict) else None
        a_sz = (q.get('sz399001') or {}).get('amount') if isinstance(q, dict) else None
        if a_sh and a_sz:
            half_amount = (a_sh / 1e8, a_sz / 1e8)
    if not idx:
        for name, code in idx_cfg.items():
            hd = half_day(code, date_str)
            if not hd:
                continue
            bars = ds.sina_kline(code, 60)
            prev = None
            if isinstance(bars, list):
                i = next((k for k, x in enumerate(bars) if x['date'] == date_str), None)
                if i and i > 0:
                    prev = bars[i - 1]['close']
                elif i is None and bars:
                    prev = bars[-1]['close']
            idx[name] = {'price': hd['close'],
                         'pct': round((hd['close'] / prev - 1) * 100, 2) if prev else None,
                         'prev_close': prev, 'high': hd['high'], 'low': hd['low']}

    # 新浪全市场快照：换手率(turnoverratio)/成交额/流通市值，一次抓全（分工：换手＝新浪行情）
    sina_map = {}
    if not replay:
        try:
            snap = ds.all_market_snapshot(max_pages=60)
            if isinstance(snap, list):
                sina_map = {str(r.get('code')): r for r in snap if r.get('code')}
        except Exception:
            sina_map = {}

    # 观察股 11:30 行情
    watch = []
    for g in prep.get('groups') or []:
        for s in g.get('stocks') or []:
            watch.append(dict(s, sector=g.get('sector')))
    prices = {}
    if not replay:
        codes = [ds.to_market_code(s['code']) for s in watch]
        q = ds.sina_quotes(codes) or {}
        for s in watch:
            v = q.get(ds.to_market_code(s['code'])) if isinstance(q, dict) else None
            if isinstance(v, dict) and v.get('price'):
                prices[s['code']] = {'price': v['price'], 'open': v.get('open'),
                                     'high': v.get('high'), 'low': v.get('low'),
                                     'amount': v.get('amount')}
    if not prices:
        for s in watch:
            hd = half_day(ds.to_market_code(s['code']), date_str)
            if hd:
                prices[s['code']] = {'price': hd['close'], 'open': hd['open'],
                                     'high': hd['high'], 'low': hd['low'], 'amount': None}

    # 池内个股：只对"热点板块成分"补 11:30 行情（控制请求量）
    for x in (lu or []):
        code = str(x.get('code') or '')
        if code and code not in prices:
            hd = half_day(ds.to_market_code(code), date_str)
            if hd:
                prices[code] = {'price': hd['close'], 'open': hd['open'],
                                'high': hd['high'], 'low': hd['low'], 'amount': None}

    # 同花顺交叉校验（只对照，不改主口径）
    em_sum = {'lu_tot': lu_tot, 'lb_tot': lb_tot, 'ld_tot': ld_tot}
    sp_em = max((lu or []), key=lambda x: int(x.get('lbc') or 1), default=None)
    em_sum['max_lbc'] = int((sp_em or {}).get('lbc') or 0)
    em_sum['space_name'] = (sp_em or {}).get('name')
    ths = cx.check(date_str, em_sum, replay=replay)

    return {
        'date': date_str, 'replay': replay,
        'ths': ths,
        'captured_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'prep': prep, 'indices': idx, 'half_amount': half_amount,
        'lu': lu or [], 'lu_tot': lu_tot, 'lb': lb or [], 'lb_tot': lb_tot,
        'ld': ld or [], 'ld_tot': ld_tot,
        'prices': prices,
        'sina_map': sina_map,
        'errors': [x for x in (e1, e2, e3) if x],
    }


# ---------------- 分析 ----------------

def stock_noon_state(rec, px, prior_close):
    """个股 11:30 状态（只给事实：涨停/炸板/红绿盘、涨跌幅、开盘涨幅）。

    评价（超预期/符合预期/低于预期）由模型判定（判定点 n4），脚本不再预设。
    """
    if not px or not px.get('price') or not prior_close:
        return {'state': '未核实', 'chg': None, 'open_pct': None}
    chg = round((px['price'] / prior_close - 1) * 100, 2)
    lp = limit_pct(rec.get('code'), rec.get('name'))
    up = round(prior_close * (1 + lp / 100), 2)
    dn = round(prior_close * (1 - lp / 100), 2)
    lbc = _prior.lianban(rec.get('prior_state')) or int(rec.get('lbc') or 1)
    if near(px['price'], up):
        state = '涨停封板（%d板）' % lbc if lbc > 1 else '涨停'
    elif near(px['price'], dn):
        state = '跌停'
    elif px.get('high') and near(px['high'], up):
        state = '冲板失败/炸板'
    elif chg >= 7:
        state = '大涨未封'
    elif chg >= 0:
        state = '红盘'
    else:
        state = '绿盘'
    return {'state': state, 'chg': chg,
            'open_pct': round((px['open'] / prior_close - 1) * 100, 2) if px.get('open') else None}


def one_word_assist(rec, px, prior_close):
    """一字助攻：09:30 开盘即涨停价 且 11:30 仍封住。
    返回 ('封死', open_pct) / ('打开未回封', open_pct) / (None, None)。"""
    if not px or not px.get('open') or not prior_close:
        return None, None
    lp = limit_pct(rec.get('code'), rec.get('name'))
    up = round(prior_close * (1 + lp / 100), 2)
    if not near(px['open'], up):
        return None, None
    opct = round((px['open'] / prior_close - 1) * 100, 2)
    if near(px['price'], up):
        return '封死', opct
    return '打开未回封', opct


def board_rows(coll, prev_ana):
    """按概念聚合：涨停家数、龙头、梯队天数、5日涨幅（昨日核实值）、一字助攻。"""
    lu = coll['lu']
    prep_sectors = [g.get('sector') for g in (coll['prep'].get('groups') or [])]

    def norm(c):
        if not c:
            return '未归类'
        if c in prep_sectors:
            return c
        for ps in prep_sectors:
            if ps and c and (c in ps or ps in c):
                return ps
        return c

    cnt = {}
    members = {}
    for x in lu:
        c = norm(hybk_to_concept(x.get('hybk')) or (x.get('hybk') or '未归类'))
        cnt[c] = cnt.get(c, 0) + 1
        members.setdefault(c, []).append(x)
    rows = []
    prev_by_concept = {}
    for a in (prev_ana or {}).get('analyses') or []:
        prev_by_concept[a.get('concept')] = a
    concepts = sorted(set(list(cnt.keys()) + prep_sectors),
                      key=lambda c: -(cnt.get(c, 0)))
    for c in concepts:
        ms = members.get(c, [])
        ld = max(ms, key=lambda x: int(x.get('lbc') or 1)) if ms else None
        pa = prev_by_concept.get(c) or {}
        ld_state = ((pa.get('leader') or {}).get('state') or {})
        rows.append({
            'concept': c,
            'lu_cnt': cnt.get(c, 0),
            'leader': {'name': (ld or {}).get('name'), 'code': str((ld or {}).get('code') or ''),
                       'lbc': int((ld or {}).get('lbc') or 0),
                       'fbt': (ld or {}).get('first_seal'), 'zbc': int((ld or {}).get('open_times') or 0),
                       'seal_fund': (ld or {}).get('seal_fund')},
            'echelon_days': pa.get('echelon_days'),
            'pct5': ld_state.get('pct5'),
            'passed': pa.get('passed'),
            'in_prep': c in prep_sectors,
            'members': [(str(x.get('code') or ''), x.get('name'), int(x.get('lbc') or 1),
                         int(x.get('open_times') or 0)) for x in ms],
        })
    return rows


def ths_cross_text(coll, rows=None):
    """同花顺交叉校验文案：只陈述对照结果，不改任何主口径数字。"""
    t = coll.get('ths') or {}
    if not t or not t.get('ok'):
        return '同花顺交叉校验未核实（接口抓取失败），本次仅东财单源口径'
    seg = []
    for label, key, em in (('涨停', 'up_cnt', coll.get('lu_tot')),
                           ('炸板', 'br_cnt', coll.get('lb_tot')),
                           ('跌停', 'dn_cnt', coll.get('ld_tot'))):
        v = t.get(key)
        if v is None:
            seg.append('%s同花顺未核实' % label)
        elif em is not None and int(em) == int(v):
            seg.append('%s%d只（一致）' % (label, v))
        else:
            seg.append('%s同花顺%s只/东财%s只' % (label, v, em if em is not None else '未核实'))
    max_b = t.get('max_board')
    seg.append('连板天梯最高%s板（%s）' % (max_b if max_b else '未核实', cx.layers_text(t.get('layers'))))
    by = t.get('by_code') or {}
    if rows:
        bad = []
        for r in rows[:6]:
            ld = r.get('leader') or {}
            lg = ld.get('lbc')
            th = (by.get(str(ld.get('code') or '')) or {}).get('cnt')
            if lg and th and int(lg) != int(th):
                bad.append('%s 东财%db/同花顺%db' % (ld.get('name'), int(lg), int(th)))
        ok_leaders = len([r for r in rows[:6] if r.get('leader')]) - len(bad)
        if bad:
            seg.append('龙头连板数不一致：%s' % '、'.join(bad))
        elif ok_leaders > 0:
            seg.append('主线龙头连板数与东财一致')
    conflicts = t.get('conflicts') or []
    if conflicts:
        seg.append('关键冲突：%s（%s）' % ('；'.join(conflicts), cx.verdict(conflicts)))
    else:
        seg.append('家数、空间板均与东财%s' % cx.verdict([]))
    if coll.get('replay'):
        seg.append('同花顺池为当日终态，时点与11:30不同，此处只作口径对照')
    return '；'.join(seg)


def emotion_block(coll, prev_emo):
    lu, lb, ld = coll['lu_tot'] or 0, coll['lb_tot'] or 0, coll['ld_tot'] or 0
    seal = (lu / (lu + lb) * 100) if (lu + lb) else None
    sp = max((x for x in coll['lu']), key=lambda x: int(x.get('lbc') or 1), default=None)
    lines = []
    for name, v in coll['indices'].items():
        lines.append('%s %.2f点%s' % (name, v['price'], pct(v.get('pct'))))
    idx_txt = '；'.join(lines) + '（上午收盘）'
    if coll.get('half_amount'):
        idx_txt += '；沪深半日成交额约%.0f亿 / %.0f亿' % coll['half_amount']
    else:
        idx_txt += '；沪深半日成交额未核实（回放口径无法还原成交额）'
    d = ''
    if prev_emo:
        d = '，昨日同口径涨停%s、炸板%s、跌停%s（对比为昨日收盘口径，时点差异已注明）' % (
            prev_emo.get('涨停家数'), prev_emo.get('炸板家数'), prev_emo.get('跌停家数'))
    lines2 = '涨停%d只、炸板%d只、跌停%d只，封板率%s%s。' % (
        lu, lb, ld, ('%.1f%%' % seal) if seal else '未核实', d)
    if coll['replay']:
        lines2 += '（本次为事后回放，家数为收盘池口径，11:30 当时家数未核实）'
    if sp:
        sp_txt = '空间板最高%d板：%s（首封%s，炸板%d次）。' % (
            int(sp.get('lbc') or 1), b(sp.get('name')), fmt_seal(sp.get('first_seal')),
            int(sp.get('open_times') or 0))
    else:
        sp_txt = '空间板未核实。'
    return idx_txt, lines2, sp_txt, {'lu': lu, 'lb': lb, 'ld': ld, 'seal': seal,
                                     'space': (sp or {}).get('name'),
                                     'space_lbc': int((sp or {}).get('lbc') or 0)}


def _secs(t):
    """HHMMSS -> 当日秒数，失败返回 None。"""
    try:
        t = str(int(t)).zfill(6)
        return int(t[0:2]) * 3600 + int(t[2:4]) * 60 + int(t[4:6])
    except Exception:
        return None


def _trend_calc(bars, source, note=None):
    """把 [{time,price,avg}] 算成反转核查指标：振幅、上午高低点、低点时间、均价与站上均价时间占比。"""
    prices = [b['price'] for b in bars if b.get('price')]
    if not prices:
        return None
    hi, lo = max(prices), min(prices)
    lo_t = next((b['time'] for b in bars if b.get('price') == lo), None)
    avgs = [b['avg'] for b in bars if b.get('avg')]
    above = sum(1 for b in bars if b.get('avg') and b.get('price') and b['price'] >= b['avg'])
    tot = sum(1 for b in bars if b.get('avg'))
    return {'source': source,
            '振幅%': round((hi / lo - 1) * 100, 2) if lo else None,
            '上午高点': hi, '上午低点': lo,
            '低点时间': (str(lo_t) or '')[0:5] if lo_t else None,
            '均价': round(sum(avgs) / len(avgs), 2) if avgs else None,
            '价格在均价上方占比%': round(above / tot * 100, 1) if tot else None,
            '均价口径': '分时均价线逐分钟相同比较（成交量加权均价）',
            'note': note}


def _is_reversal(x):
    """是否反转候选：炸板过、或首封晚于最后封板（中间开过板）。判据包只给反转候选取分时。"""
    try:
        if int(x.get('open_times') or 0) > 0:
            return True
    except Exception:
        pass
    fs, ls = _secs(x.get('first_seal')), _secs(x.get('last_seal'))
    return bool(fs and ls and ls > fs)


def reversal_facts(code, date_str, px=None, until=None):
    """反转股核查（分工：东财分时给振幅、低点、均价线承接）。

    取数优先级：①东财分时 em_trends（口径第一优先）②**腾讯分时 tx_minline（备用主路径，可回放最近5日）**
    ③新浪分时 sina_minline（当日实时，原生官方均价）④新浪 30 分钟K（只给振幅与高低点，均价不冒充）。
    中午口径只取 ≤ until（默认 11:30）的分时点，避免把下午算进"上午"。
    """
    cut = until or '11:30'
    def trim(bars):
        return [b for b in (bars or []) if (b.get('time') or '00:00')[-8:][:5] <= cut]

    tf = trim(ds.em_trends(code, date_str))
    if tf:
        return _trend_calc(tf, '东财分时')

    # ② 腾讯分时（备用主路径：支持回放最近 5 个交易日，均价＝累计额÷(累计量×100)，与东财同口径）
    tx = trim(ds.tx_minline(code, date_str))
    if tx:
        r = _trend_calc(tx, '腾讯分时（东财分时不可达，备用主路径；均价为成交量加权均价，可回放5日）')
        if r:
            return r

    # ③ 新浪分时（当日实时，原生官方均价；只给最近交易日，需做日期校验）
    ml = trim(ds.sina_minline(code))
    if ml:
        # 新浪分时只给最近交易日，无历史回补；用当日日K收盘价做日期一致性校验，不符就明确告警
        chk = None
        try:
            bars = ds.sina_kline(ds.to_market_code(code), 10) or []
            day_bar = next((b for b in bars if b.get('date') == date_str), None)
            last_px = ml[-1]['price']
            if day_bar and day_bar.get('close'):
                chk = abs(last_px / day_bar['close'] - 1) * 100
        except Exception:
            chk = None
        # 新浪分时只给最近交易日、date 参数无效：回放且校验不到日期时一律不采用（防张冠李戴）
        today = datetime.datetime.now().strftime('%Y-%m-%d')
        if chk is None and date_str != today:
            return None if False else {
                'source': '未核实', 'note': '分时源：东财不可达、腾讯超出5日窗口、新浪分时无法校验日期（非当日），不采用'}
        src = '新浪分时（腾讯/东财均不可达；均价为新浪官方均价线）'
        note = None
        if chk is not None and chk > 0.5:
            src = '新浪分时（**日期可能错位**：末价与%s收盘差%.1f%%，非当日则只作参考）' % (date_str, chk)
        elif chk is None:
            note = '未能用当日日K校验分时日期，价格若与当日不符以日K为准'
        r = _trend_calc(ml, src, note=note)
        if r:
            r['日期校验差%'] = round(chk, 2) if chk is not None else None
        return r

    hd = half_day(ds.to_market_code(code), date_str)
    if not hd:
        return {'source': '未核实', 'note': '东财分时、新浪分时、新浪30分钟K均未取到'}
    return {'source': '新浪30分钟K（分时源均不可达，降级）',
            '振幅%': round((hd['high'] / hd['low'] - 1) * 100, 2) if hd.get('low') else None,
            '上午高点': hd.get('high'), '上午低点': hd.get('low'), '低点时间': '未核实',
            '均价': None, '价格在均价上方占比%': None,
            '均价口径': '未核实——分时源均不可达，30分钟K 无法还原均价线，不冒充承接结论'}


def kline_ctx(codes, date_str):
    """批量取20日K，算5日均量、20日高（不含当日）、当日开盘对前收。

    口径：全部用新浪日K（与竞价系统同一源）；取不到的个股跳过，报告写未核实。
    """
    import concurrent.futures
    out = {}

    def one(c):
        try:
            bars = ds.sina_kline(ds.to_market_code(c), 30)
        except Exception:
            return c, None
        if not isinstance(bars, list) or len(bars) < 6:
            return c, None
        hist = [b for b in bars if b['date'] < date_str]
        if not hist:
            return c, None
        vols = [b['volume'] for b in hist[-5:] if b.get('volume')]
        highs = [b['high'] for b in hist[-20:] if b.get('high')]
        last = hist[-1]
        pct5 = None
        if len(hist) >= 6:
            base = hist[-6]['close'] if hist[-6].get('close') else None
            if base:
                pct5 = round((last['close'] / base - 1) * 100, 2)
        return c, {'vol5': (sum(vols) / len(vols)) if vols else None,
                   'high20': max(highs) if highs else None,
                   'prev_close': last['close'], 'pct5': pct5}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for c, v in ex.map(one, list(codes)):
            if v:
                out[c] = v
    return out


def pattern_facts(coll, rows, prev_ana, date_str):
    """形态判据包：只给事实，不给结论。供模型按方法文档自行判定形态。

    每只候选给出：封板时序、炸板、封单、换手、量比（半日量/5日均量）、
    20日平台位置、当日开盘与前收关系、所属行业、板块内封板顺序、昨日状态。
    """
    lu = coll.get('lu') or []
    lb = coll.get('lb') or []
    codes = list({str(x.get('code')) for x in lu + lb if x.get('code')})
    kx = kline_ctx(codes, date_str)
    sina_map = coll.get('sina_map') or {}
    q = ds.sina_quotes(codes) or {}
    qmap = {str(k): v for k, v in q.items()} if isinstance(q, dict) else {}
    prev_pool = {}
    try:
        plu, _t, _e = ds.em_limit_up(prev_trade_day(date_str).replace('-', ''))
        prev_pool = {str(x.get('code')): x for x in (plu or [])}
    except Exception:
        prev_pool = {}
    # 反转候选分时并发预取（串行 30 只要 40s+，并发压到 5s 内）
    rev = [str(x.get('code')) for x in lu + lb if x.get('code') and _is_reversal(x)]
    trend_map = {}
    if rev:
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            for c, v in zip(rev, ex.map(lambda c: reversal_facts(c, date_str), rev)):
                trend_map[c] = v
    prev_leader = {}
    for a in ((prev_ana or {}).get('analyses') or []):
        ld = a.get('leader') or {}
        if ld.get('name'):
            prev_leader[a.get('concept')] = {'name': ld.get('name'), 'lbc': ld.get('lbc')}

    def row_of(x):
        c = str(x.get('code'))
        k = kx.get(c) or {}
        v = qmap.get(ds.to_market_code(c)) or {}
        vol = v.get('volume')
        vol5 = k.get('vol5')
        ratio = round((vol / 100.0) / vol5, 2) if (vol and vol5) else None
        chg = None
        if v.get('price') and v.get('prev_close'):
            chg = round((v['price'] / v['prev_close'] - 1) * 100, 2)
        hi20 = k.get('high20')
        pos20 = round((v.get('price') or 0) / hi20 * 100 - 100, 2) if (hi20 and v.get('price')) else None
        low_open = bool(v.get('prev_close') and v.get('open') and v['open'] < v['prev_close'] * 0.98)
        return {
            'name': x.get('name'), 'code': c, 'hybk': x.get('hybk'),
            'lbc': int(x.get('lbc') or 1),
            '在涨停池': True, '炸板次数': int(x.get('open_times') or 0),
            '首封': x.get('first_seal'), '最后封板': x.get('last_seal'),
            '打开跨度分钟': round(((_secs(x.get('last_seal')) or 0) - (_secs(x.get('first_seal')) or 0)) / 60.0, 1)
                       if x.get('last_seal') and x.get('first_seal') else None,
            '封单额': x.get('seal_fund'),
            '换手%（新浪）': (sina_map.get(c) or {}).get('turnover'),
            '换手%（东财池字段·互校）': x.get('turnover'),
            '成交额': (sina_map.get(c) or {}).get('amount') or x.get('amount'),
            '5日涨幅%（新浪日K）': k.get('pct5'),
            '反转分时': (trend_map.get(c) or {'source': '未核实', 'note': '分时未取到'}
                         if _is_reversal(x) else
                        {'source': '未取（非反转候选）',
                         'note': '分工口径：分时只核反转股（炸板/开板/冲板回落），全天未开板的不取分时'}),
            '当日涨幅%': chg, '开盘低于前收2%': low_open,
            '半日量/5日均量': ratio, '收盘价距20日高%': pos20,
            '昨日涨停': c in prev_pool, '昨日板数': (prev_pool.get(c) or {}).get('lbc'),
            '昨日首封': (prev_pool.get(c) or {}).get('first_seal'),
        }

    out = {'date': date_str, '情绪': {'涨停': coll.get('lu_tot'), '炸板': coll.get('lb_tot'),
                                   '跌停': coll.get('ld_tot')},
           '涨停股': [], '炸板股': [], '板块分组': {}, '昨日龙头': prev_leader,
           '方法口径': {
               '凹字板': '早盘秒板后打开长时间震荡，中午只判打开时长与承接，尾盘直角回封才成立；低开换手拉板不算凹字',
               '天量换手与缩量加速': '天量换手板 vs 半量/缩量加速，缩量一字加速不接力',
               '平台突破': '突破前期平台高，需结合当日量能与板块同步',
               '卡位与传承': '孤高卡位（本板块唯一高板、无跟随）vs 低位传承（低位接力前龙头）',
               '首阴与反包': '主动带板块（自身率先封板并带动板块）vs 被动修复（跟随他人回封）',
               '纪律': '形态只判地位与观察优先级，不产生买点；未核实明说，不编造'}}
    for x in lu:
        out['涨停股'].append(row_of(x))
    for x in lb:
        if str(x.get('code')) not in {str(y.get('code')) for y in lu}:
            r = row_of(x)
            r['在涨停池'] = False
            out['炸板股'].append(r)
    for r in out['涨停股'] + out['炸板股']:
        hb = (r.get('hybk') or '未核实').strip()
        out['板块分组'].setdefault(hb, []).append(
            {'name': r['name'], 'lbc': r['lbc'], '首封': r['首封']})
    for hb in out['板块分组']:
        out['板块分组'][hb].sort(key=lambda z: (z['首封'] or '999999'))
    return out


GATE = None


def noon_announcements(prep, date_str, prev_ana=None):
    """上午盘中公告核实（分工：大模型现查的活，脚本先把事实抓齐）。

    源：东财个股公告（np-anotice）＋巨潮补充互证，窗口＝当日 09:15~11:30。
    只留异动/风险提示/监管函/问询/立案/留置四类；标题去股票名前缀后跨源去重。
    复用 overnight 的同一套实现，保证隔夜与中午口径一致。
    """
    try:
        import overnight as ov
    except Exception as e:
        return {'ok': False, 'note': '公告模块不可用：%s' % e, 'items': []}
    stocks = ov.build_watchlist(prep or {}, prev_ana or {})
    if not stocks:
        return {'ok': False, 'note': '观察单为空，公告无对象', 'items': []}
    since = datetime.datetime.strptime(date_str + ' 09:15:00', '%Y-%m-%d %H:%M:%S')
    until = datetime.datetime.strptime(date_str + ' 11:30:00', '%Y-%m-%d %H:%M:%S')
    now = datetime.datetime.now()
    if now < until:
        until = now
    em = ov.fetch_announcements(stocks, since, until) or []
    cn = ov.fetch_cninfo_announcements(stocks, since, until) or []

    def norm(a):
        return (a.get('code'), re.sub(r'^[^:：]{1,10}[:：]', '', (a.get('title') or '').strip()))

    have = set(norm(a) for a in em)
    uniq = [a for a in cn if norm(a) not in have]
    items = sorted(em + uniq, key=lambda x: x.get('time') or '', reverse=True)
    return {'ok': True, 'items': items, '东财': len(em), '巨潮': len(cn),
            '巨潮独有': len(uniq), '窗口': '09:15~11:30'}


def _watch_fact(rec, px, st):
    """观察股中午事实（不含评价）：涨跌幅、涨跌停价、是否触板、是否封住、开盘涨幅、上午高低、换手。"""
    prior = rec.get('prior_close')
    lp = limit_pct(rec.get('code'), rec.get('name'))
    up = round(prior * (1 + lp / 100), 2) if prior else None
    dn = round(prior * (1 - lp / 100), 2) if prior else None
    hi = (px or {}).get('high')
    touched_up = bool(up and hi and hi >= up - 0.005)
    sealed = bool(up and (px or {}).get('price') and abs((px or {}).get('price') - up) < 0.005)
    touched_dn = bool(dn and (px or {}).get('low') and (px or {}).get('low') <= dn + 0.005)
    bits = []
    if sealed:
        bits.append('封住涨停')
    elif touched_up:
        bits.append('触板未封')
    elif touched_dn:
        bits.append('触及跌停')
    if (px or {}).get('open') and prior:
        bits.append('开盘%+.2f%%' % ((px['open'] / prior - 1) * 100))
    if hi and (px or {}).get('low') and (px or {}).get('low'):
        bits.append('上午振幅%.2f%%' % ((hi / px['low'] - 1) * 100))
    return {'name': rec.get('name'), 'code': rec.get('code'), '涨跌幅%': st.get('chg'),
            '状态': st.get('state'), '触板': touched_up, '封住': sealed, '触及跌停': touched_dn,
            '开盘涨幅%': st.get('open_pct'),
            '上午高': hi, '上午低': (px or {}).get('low'), '涨停价': up, '跌停价': dn,
            '事实': '、'.join(bits) if bits else '无异常'}


def build_report(coll, rows, prev_emo, auction_head, prev_ana=None, date_str=None, pattern=None):
    global GATE
    dt = datetime.datetime.strptime(coll['date'], '%Y-%m-%d')
    date_str = date_str or coll['date']
    GATE = model_gate.Gate('noon', date_str)
    GATE.load()
    replay = coll['replay']
    idx_txt, emo_txt, sp_txt, E = emotion_block(coll, prev_emo)
    L = []
    L.append('超哥，%d月%d日中午复盘（数据截至11:30上午收盘%s）：%s' % (
        dt.month, dt.day, '，事后回放' if replay else '', auction_head))
    L.append('')
    L.append('中午只判进度、不下最终结论；上午盘中涨停、反包、拉升一律不追，不产生新买点。')
    L.append('')

    # 一、情绪与空间板
    L.append('一、情绪与空间板')
    L.append('- ' + idx_txt + '。')
    L.append('- ' + emo_txt)
    L.append('- ' + sp_txt)
    L.append('- 同花顺校验（只对照、不改主口径）：%s。' % ths_cross_text(coll, rows))
    _ann = coll.get('announcements') or {}
    if _ann.get('ok'):
        if _ann.get('items'):
            L.append('- 上午公告核实（东财%d条、巨潮%d条，巨潮独有%d条；窗口%s）：' % (
                _ann.get('东财', 0), _ann.get('巨潮', 0), _ann.get('巨潮独有', 0), _ann.get('窗口')))
            for a in _ann['items'][:8]:
                L.append('  · %s %s %s（%s%s）' % (
                    a.get('time', '')[:16], b(a.get('stock') or ''), a.get('title'),
                    a.get('source') or '东财公告', '·风险类' if a.get('risk') else ''))
        else:
            L.append('- 上午公告核实：观察名单无新增异动/风险提示/监管类公告（东财%d条、巨潮%d条均无命中）。' % (
                _ann.get('东财', 0), _ann.get('巨潮', 0)))
    else:
        L.append('- 上午公告核实：**未核实**（%s）。' % (_ann.get('note') or '公告源不可达'))
    phase = '未核实'
    if prev_emo:
        p_lu, p_ld = prev_emo.get('涨停家数') or 0, prev_emo.get('跌停家数') or 0
        if E['lu'] >= p_lu and E['ld'] <= p_ld:
            phase = '修复延续'
        elif E['ld'] > p_ld and E['lu'] < p_lu:
            phase = '退潮加深'
        else:
            phase = '分化、未确认反转'
    L.append('- 规则阈值对照（不是结论，只给模型参照）：按"涨停≥昨日且跌停≤昨日"机械比对落在「%s」；'
             '今日涨停%d/炸板%d/跌停%d，封板率%s。' % (
        b(phase), E['lu'], E['lb'], E['ld'], ('%.0f%%' % E['seal']) if E['seal'] else '未核实'))
    L.append('')
    L.append(GATE.ask('n1_情绪定性', '一、情绪与空间板',
        '上午半天的情绪怎么定：是修复延续、分化还是退潮加深，证伪条件是什么',
        evidence={'date': date_str, '昨日': prev_emo, '涨停': E['lu'], '炸板': E['lb'],
                  '跌停': E['ld'], '封板率': E['seal'], '空间板': E.get('space'),
                  '指数': idx_txt, '脚本口径': phase},
        hint='半天数据不足以定全天，明确写"待收盘确认"的条件；不改仓位'))
    L.append('')

    # 二、主线梯队
    L.append('二、主线梯队（中午只判进度，收盘再确认）')
    top = [r for r in rows if r['lu_cnt'] >= 2 or r['in_prep']][:6]
    for r in top:
        ld = r['leader']
        one_word = r.get('one_word') or {'tot': 0, 'detail': ''}
        t1 = '5日涨幅%s%s' % (pct(r['pct5']), '（昨日收盘口径）' if r['pct5'] is not None else '（未核实）')
        pass_txt = ('主线三条过%s条（复盘口径）' % r['passed']) if r['passed'] is not None else '主线三条未核实'
        L.append('- %s：梯队%s天，涨停%d只；龙头%s%d板（首封%s、炸板%d次），%s；%s；一字助攻%d只%s。' % (
            b(r['concept']), r['echelon_days'] or '未核实', r['lu_cnt'],
            b(ld['name']), ld['lbc'], fmt_seal(ld['fbt']), ld['zbc'], t1, pass_txt,
            one_word['tot'], ('（%s）' % one_word['detail']) if one_word['detail'] else ''))
    outside = [r for r in rows if not r['in_prep'] and r['lu_cnt'] >= 3][:3]
    for r in outside:
        L.append('- 观察单外新扩散：%s涨停%d只，龙头%s%d板，5日涨幅未核实，一字助攻0只，只观察，收盘梯队延续再评估。' % (
            b(r['concept']), r['lu_cnt'], (r['leader']['name'] or '未核实'), r['leader']['lbc']))
    # 概念标签口径（2026-12-21 落地）：上面 rows 是"行业→概念"映射口径，按行业看会漏
    # （鹿山新材 603051 → 人形机器人），这里补一层个股概念标签聚合，一只股可多属、重叠不加总。
    concept_ev = {}
    try:
        import concept_boards as _cb
        if date_str < _cb.CONCEPT_RELEASE:      # 闸门：生效日之前不出概念块（保定版口径）
            raise StopIteration
        _items = [{'code': ds.to_market_code(x.get('code') or '')[2:] or (x.get('code') or ''),
                   'name': x.get('name'), 'lbc': x.get('lbc')} for x in (coll.get('lu') or [])]
        _watch = set()
        for _g in (coll['prep'].get('groups') or []):
            for _s in (_g.get('stocks') or []):
                _c = ds.to_market_code(_s.get('code') or _s.get('thscode') or '')[2:]
                if _c:
                    _watch.add(_c)
        _sm = _cb.summary(date_str, items=_items, watch=_watch,
                          sectors=[_g.get('sector') for _g in (coll['prep'].get('groups') or [])],
                          top=10, top_metrics=0)
        _top = (_sm.get('概念聚合') or [])[:8]
        if _top:
            L.append('- 概念标签口径（东财标签，一只股可多属、重叠不加总）：%s。' % '、'.join(
                '%s%d只' % (r['概念'], r['涨停家数']) for r in _top))
            _out = (_sm.get('名单外涨停（概念补标）') or [])[:5]
            if _out:
                L.append('- 名单外涨停补概念（行业口径会漏）：%s。' % '；'.join(
                    '%s→%s' % (r['name'], '、'.join((r.get('concepts') or [])[:3]) or '未核实') for r in _out))
            concept_ev = {'概念标签口径': _top,
                          '观察单外补概念': (_sm.get('名单外涨停（概念补标）') or [])[:8],
                          '口径': _sm.get('口径')}
    except StopIteration:
        pass
    except Exception as _e:
        print('[概念口径] 午盘聚合失败（不阻塞）：%s' % _e)
    L.append('')
    L.append(GATE.ask('n2_主线梯队解读', '二、主线梯队',
        '上午的梯队进度说明什么：哪条线在加强、哪条在退、龙头卡位是否已定，下午看什么',
        evidence={'date': date_str, '板块': [{'概念': r['concept'], '涨停': r['lu_cnt'],
                                         '梯队天': r['echelon_days'], '龙头': r['leader']['name'],
                                         '龙头连板': r['leader']['lbc'],
                                         '一字助攻': (r.get('one_word') or {}).get('tot'),
                                         '5日涨幅': r['pct5'], '主线三条过': r['passed']}
                                        for r in top],
                  '观察单外': [{'概念': r['concept'], '涨停': r['lu_cnt']} for r in outside],
                  **concept_ev},
        hint='只判进度与卡位，不做全天结论；数据未核实就写未核实'))
    L.append('')

    # 三、形态：事实由脚本算，判定交模型（--pattern-json）
    L.append('三、形态')
    facts = pattern_facts(coll, rows, prev_ana, date_str)
    fp_facts = os.path.join(PREP_DIR, 'pattern_facts_%s.json' % date_str)
    os.makedirs(PREP_DIR, exist_ok=True)
    with open(fp_facts, 'w', encoding='utf-8') as f:
        json.dump(facts, f, ensure_ascii=False, indent=1)
    items = (pattern or {}).get('items') if isinstance(pattern, dict) else None
    if items:
        for it in items:
            L.append('- %s：%s' % (it.get('title'), it.get('verdict')))
            if it.get('detail'):
                L.append('  %s' % it['detail'])
        L.append('  - 口径：形态只判地位与观察优先级，不产生买点；判定依据为上文判据包，证据不足即写未核实。')
    else:
        _brief = [{'name': f.get('name'), '板数': f.get('lbc'), '炸板次数': f.get('炸板次数'),
                   '首封': f.get('首封'), '打开跨度分钟': f.get('打开跨度分钟'),
                   '封单额': f.get('封单额'), '换手%（新浪）': f.get('换手%（新浪）'),
                   '半日量/5日均量': f.get('半日量/5日均量'),
                   '5日涨幅%（新浪日K）': f.get('5日涨幅%（新浪日K）'),
                   '收盘价距20日高%': f.get('收盘价距20日高%'),
                   '反转分时': (f.get('反转分时') or {}).get('source')}
                  for f in (facts.get('涨停股') or [])[:15]]
        L.append(GATE.ask('n3_形态三梯队11类', '三、形态',
            '按方法文档的形态三梯队11类逐项定性：先分类（首板/连板加速/卡位/传承/反包/凹字/'
            '天量换手/平台突破/首阴反包/断板修复/其他），再给每只的形态名与理由，最后给观察优先级；'
            '证据不足的写未核实，不许硬套。',
            evidence={'date': date_str, '判据包': os.path.basename(fp_facts),
                      '候选': _brief,
                      '口径': '形态只判地位与观察优先级，不产生买点'},
            hint='逐只给"形态名＋依据"，不要只写板块；凹字/天量/平台突破必须引封板时序与量能数字'))
    L.append('')

    # 四、昨日观察单核对
    L.append('四、昨日观察单核对')
    # 盘中观察 10:30 快照：只引用、不补跑（缺就写未采集）
    _intra_lines, _intra_ev = _iref.lines(date_str, ('noon', '1030'), cn='午盘盘中观察')
    for _l in _intra_lines:
        L.append(_l)
    watch_facts = []
    prep_groups = coll['prep'].get('groups') or []
    if not prep_groups:
        L.append('- 当日预备文件缺失或板块为空，逐组核对未核实（不编造）。')
    for g in prep_groups:
        sector = g.get('sector')
        r = next((x for x in rows if x['concept'] == sector), None)
        ow = r.get('one_word') if r else None
        L.append('- %s（梯队%s天，一字助攻%d只%s）' % (
            b(sector), (r or {}).get('echelon_days') or g.get('_detail', {}).get('梯队', '未核实'),
            (ow or {}).get('tot', 0), ('：' + ow['detail']) if ow and ow.get('detail') else ''))
        for s in g.get('stocks') or []:
            px = coll['prices'].get(s['code'])
            st = stock_noon_state(s, px, s.get('prior_close'))
            _fact = _watch_fact(s, px, st)
            watch_facts.append(dict(_fact, 板块=sector))
            _chg = pct(st['chg']) if st.get('chg') is not None else '行情未核实'
            _st = st.get('state') if st.get('state') != '未核实' else '状态未核实'
            L.append('  · %s %s｜%s（%s；竞价期望%s）' % (
                b(s['name']), _chg, _st, _fact['事实'], s.get('expectation') or '未核实'))
    if watch_facts:
        L.append(GATE.ask('n4_观察单评价', '四、昨日观察单核对',
            '逐只判 超预期/符合预期/低于预期 并给一句理由；再按组小结（超预期几只、符合几只、'
            '低于几只、未核实几只）。判断依据只看本章事实列与竞价期望，不许拿收盘结果倒推。',
            evidence={'date': date_str, '口径': '脚本只给事实（11:30价、涨跌幅、是否触板、开盘涨幅、'
                                              '上午高低、换手）；评价由模型给，脚本不预设超预期',
                      '观察单事实': watch_facts[:40],
                      '竞价结论': auction_head,
                      '午盘盘中观察': _intra_ev.get('午盘盘中观察') or '未采集'},
            hint='评价要落到"相对竞价期望"上；触板未封与封住要分开说；未核实就写未核实'))
    L.append('')

    # 五、助攻
    L.append('五、助攻')
    total_one = sum((r.get('one_word') or {}).get('tot', 0) for r in top)
    for r in top:
        ow = r.get('one_word') or {'tot': 0, 'detail': ''}
        L.append('- %s：一字助攻%d只%s；龙头自身一字不计。' % (
            b(r['concept']), ow['tot'], ('（' + ow['detail'] + '）') if ow.get('detail') else ''))
    cap = 0
    if total_one >= 3:
        cap = 70
    elif total_one == 2:
        cap = 50
    elif total_one == 1:
        cap = 30
    L.append('- 盘中拉板与一字助攻分开计：盘中拉板不计助攻、不追。')
    L.append('- 仓位：最高一字助攻%d只对应上限%d%%，但抢筹缺席时不构成买点，仓位0。' % (total_one, cap))
    L.append('')

    # 六、四条核对
    L.append('六、四条核对')
    emo_ok = phase in ('修复延续',) or (E['ld'] <= (prev_emo or {}).get('跌停家数', 999) if prev_emo else False)
    L.append('- 情绪为道：%s（涨停%d/跌停%d/封板率%s）。' % (
        '过' if emo_ok else '拦', E['lu'], E['ld'],
        ('%.0f%%' % E['seal']) if E['seal'] else '未核实'))
    main_ok = any((r.get('passed') or 0) >= 2 for r in rows)
    L.append('- 主线为法：%s（主线三条命中≥2条的板块%s）。' % (
        '过' if main_ok else '拦',
        '、'.join(r['concept'] for r in rows if (r.get('passed') or 0) >= 2) or '无'))
    L.append('- 抢筹为术：拦——09:25 竞价无已核实的天量龙头抢筹上跳弱转强，上午盘中行为不追。')
    L.append('- 助攻为器：%s（最高一字助攻%d只）。' % (
        '过' if total_one >= 2 else '拦', total_one))
    L.append('')

    # 七、重点关注排序
    L.append('七、重点关注排序')
    strong = [r for r in top if r['lu_cnt'] >= 3 and r['leader']['lbc'] >= 2][:3]
    L.append('- 板块超预期：%s；下午看封板质量、龙头能否回封，明日竞价看一字助攻能否出现；超预期不等于买点。' % (
        '、'.join('%s（涨停%d只、龙头%d板）' % (b(r['concept']), r['lu_cnt'], r['leader']['lbc'])
                 for r in strong) if strong else '无（无同时满足涨停≥3只且龙头≥2板的板块）'))
    sup = []
    for g in prep_groups:
        for s in (g.get('stocks') or []):
            st = stock_noon_state(s, coll['prices'].get(s['code']), s.get('prior_close'))
            _fx = _watch_fact(s, coll['prices'].get(s['code'], {}), st)
            if _fx['封住'] or _fx['触板'] or (_fx['涨跌幅%'] or 0) >= 3:
                sup.append((s['name'], st['chg'], _fx['事实']))
    L.append('- 个股显强（事实口径，不是评价）：%s；只观察不追盘中板。' % (
        '、'.join('%s（%s，%s）' % (b(n), pct(c), stt) for n, c, stt in sup[:5]) if sup else '无'))
    L.append('- 符合预期承接：逐组核对中的红盘股，看能否延续到收盘。')
    low_boards = [g.get('sector') for g in prep_groups
                  if r_of(rows, g.get('sector')) and (r_of(rows, g.get('sector')).get('lu_cnt') or 0) == 0]
    L.append('- 低于预期降级：%s；准主线板块只降优先级、不剔除，至梯队断裂确认才移出。' % (
        '、'.join(b(x) for x in low_boards) or '无'))
    L.append('- 脚本提示（只作对照，不作结论）：下午看炸板家数是否收窄、空间板能否守住、首板群是否继续扩散；'
             '明日竞价只认天量龙头抢筹上跳弱转强加一字助攻，一字加速仍不追。')
    L.append('')
    L.append(GATE.ask('n5_下午重点', '七、重点关注排序',
        '下午与明日竞价真正要盯的 2-3 件事、要放弃的，各给触发条件',
        evidence={'date': date_str, '强板块': [{'概念': r['concept'], '涨停': r['lu_cnt'],
                                          '龙头': r['leader']['name'], '龙头连板': r['leader']['lbc']}
                                         for r in strong],
                  '个股显强(事实)': [n for n, c, stt in sup[:5]], '涨停': E['lu'], '跌停': E['ld'],
                  '封板率': E['seal']},
        hint='下午盘中拉升一律不追；触发条件必须是可观测的（炸板家数、空间板是否守住、一字数）'))
    L.append('')
    L.append(GATE.ask('n6_明日竞价重点', '七、重点关注排序',
        '明日竞价要提前准备什么：盯哪几只（龙头/一字助攻候选/断板修复），各自的触发条件与否定条件，'
        '以及哪些板块明天直接放弃。不许把今天的强势当成明天的买点。',
        evidence={'date': date_str, '强板块': [{'概念': r['concept'], '涨停': r['lu_cnt'],
                                          '龙头': r['leader']['name'], '龙头连板': r['leader']['lbc']}
                                         for r in strong],
                  '一字助攻合计': total_one,
                  '今日涨停/跌停': [E['lu'], E['ld']],
                  '观察单期望': [{'板块': g.get('sector'),
                                '股': [x.get('name') for x in (g.get('stocks') or [])[:4]]}
                               for g in prep_groups][:8]},
        hint='只写可观测的触发条件（竞价高开幅度、量比、一字家数），不写感觉；给不出就写未核实'))
    L.append('')
    L.append('方法推演学习，不构成投资建议。')
    text = '\n'.join(L)
    return GATE.fill(text)


def r_of(rows, concept):
    return next((x for x in rows if x['concept'] == concept), None)


def auction_head_text(date_str):
    """首行结论取当日竞价结论（中午不产生新买点、不改竞价结论）。"""
    fp = os.path.join(REPORT_DIR, '%d月%d日竞价结论.md' % (
        int(date_str[5:7]), int(date_str[8:10])))
    if os.path.exists(fp):
        try:
            first = open(fp, encoding='utf-8').read().splitlines()
            for ln in first[:4]:
                s = ln.strip().lstrip('#').strip()
                if '放弃' in s or '买点' in s:
                    return s
        except Exception:
            pass
    return '放弃，无买点，仓位0（中午不产生新买点）'


def main():
    ap = argparse.ArgumentParser(description='中午复盘（11:31 推送）')
    ap.add_argument('--date', required=True)
    ap.add_argument('--replay', action='store_true', help='事后回放：用30分钟K还原11:30快照')
    ap.add_argument('--no-email', action='store_true')
    ap.add_argument('--pattern-json', help='模型形态判定结果 JSON（items:[{title,verdict,detail}]）')
    ap.add_argument('--verdict', help='模型判定闸门 JSON（默认按路径自动加载）')
    args = ap.parse_args()
    coll = collect(args.date, args.replay)
    prev_fp = os.path.join(PREP_DIR, 'review_analysis_%s.json' % prev_trade_day(args.date))
    prev_ana = json.load(open(prev_fp, encoding='utf-8')) if os.path.exists(prev_fp) else None
    prev_emo = None
    if prev_ana:
        e = prev_ana.get('emotion') or {}
        t = prev_ana.get('totals') or {}
        prev_emo = {'涨停家数': t.get('涨停'), '炸板家数': t.get('炸板'), '跌停家数': t.get('跌停')}
    print('[公告] 上午盘中公告核实...')
    coll['announcements'] = noon_announcements(coll.get('prep') or {}, args.date, prev_ana)
    print('     东财%d条、巨潮%d条（巨潮独有%d）' % (
        (coll['announcements'].get('东财') or 0), (coll['announcements'].get('巨潮') or 0),
        (coll['announcements'].get('巨潮独有') or 0)))
    rows = board_rows(coll, prev_ana)

    # 一字助攻（组内身位低于龙头 且 09:30 即涨停 且 11:30 仍封）
    for r in rows:
        tot, detail = 0, []
        names = []
        for code, name, lbc, zbc in r['members']:
            if r['leader']['lbc'] and lbc >= r['leader']['lbc']:
                continue
            rec = {'code': code, 'name': name}
            prior = None
            for g in coll['prep'].get('groups') or []:
                for s in g.get('stocks') or []:
                    if s['code'] == code:
                        prior = s.get('prior_close')
            if prior is None:
                prior = prior_close_of(code, coll['date'])
            if prior is None:
                continue
            kind, _opct = one_word_assist(rec, coll['prices'].get(code), prior)
            if kind == '封死':
                tot += 1
                key = '3板' if lbc >= 3 else ('2板' if lbc == 2 else '首板')
                names.append('%s(%s)' % (name, key))
        if tot:
            r['one_word'] = {'tot': tot, 'detail': '、'.join(names)}
    os.makedirs(REPORT_DIR, exist_ok=True)
    snap_fp = os.path.join(PREP_DIR, 'noon_%s.json' % args.date)
    json.dump(coll, open(snap_fp, 'w', encoding='utf-8'), ensure_ascii=False)
    pattern = None
    if args.pattern_json:
        pattern = json.load(open(args.pattern_json, encoding='utf-8'))
    report = build_report(coll, rows, prev_emo, auction_head_text(args.date), prev_ana, args.date, pattern)
    out = os.path.join(REPORT_DIR, '%d月%d日中午复盘.md' % (
        int(args.date[5:7]), int(args.date[8:10])))
    open(out, 'w', encoding='utf-8').write(report)
    jf, mf = GATE.save_request()
    if jf:
        print('[判定请求单]', mf)
        print('[判定覆盖]', GATE.summary())
    print('[快照]', snap_fp)
    print('[报告生成]', out)
    print(report.splitlines()[0])
    if not args.no_email:
        try:
            terms = ['超预期', '符合预期', '低于预期', '未核实', '涨停', '跌停', '仓位0']
            terms += [r['concept'] for r in rows] + [(r['leader']['name'] or '') for r in rows]
            for g in coll['prep'].get('groups') or []:
                for s in g.get('stocks') or []:
                    terms.append(s['name'])
            mailer.send_report_email('%d月%d日中午复盘' % (
                int(args.date[5:7]), int(args.date[8:10])), report, bold_terms=terms)
        except Exception as e:
            print('[邮件] 跳过:', e)


if __name__ == '__main__':
    main()
