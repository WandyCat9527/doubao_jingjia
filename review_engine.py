# -*- coding: utf-8 -*-
"""
收盘复盘引擎 —— 严格按《竞价输出数据来源与观察板块选择说明》规格实现

相比旧 review.py 的改进：
  1. 数据源：5日涨幅用新浪日K（文档指定）；连板数/首封时间/炸板次数/行业直接用东财池字段
  2. 热门概念：按东财行业(hybk)涨停家数动态合并为概念口径，取前3（非写死主题）
  3. 一字助攻口径：不读 fbt，用日K判（开盘=最高=最低=收盘涨停且全天无开板），分首板/2板/3板
  4. 近7天概念复盘：每概念固定4行（龙头/助攻/梯队/口径）
  5. 文字报告：X月X日收盘复盘 → 热门概念前3 / 近7天概念复盘 / 方法结论 / 明日观察名单
  6. 同步生成 next_auction_prep_<次日>.json 供竞价端读取

未核实项明说不编造。只用当日及此前数据，不预知次日。
"""
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import os
import re
import sys
import json
import argparse
import datetime
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import datasource as ds
from common import ths_cross as cx
from common import signals
from common import baseline_guard

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, 'config.json')
PREP_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))
REPORT_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'reports'))

# 行业 → 概念合并口径（文档第81行：电机+专用设备+自动化设备+通用设备=装备制造）
# 一只股票只归一个概念，重叠不可相加；按列表顺序优先匹配
# 梯队天数覆盖（2026-12-19 定版）：用户拍板"梯队天数用对端的"。
# 对端状态包给的是"次日（12-21）"口径，这里换算成"当日（12-18）"口径：次日值-1。
# 只覆盖对端点名的 7 个组；未列出的组仍用脚本自算（近7日窗口连续有涨停天数）。
# 以后再对齐时，改这张表即可，不要改算法——算法只留作 ecal/echelon_days_calc 对照。
ECHELON_OVERRIDE = {
    '2026-12-18': {
        '海南自贸': 1,          # 对端：启动第2天（次日）
        '华为算力/通信': 3,      # 对端：通信设备/消费电子 第4天（次日）
        '电力/电网设备': 6,      # 对端：扩散第7天（次日）
        '半导体': 7,            # 对端：第8天（次日）
        '房地产': 9,            # 对端：第10天（次日）
        '装备制造': 9,           # 对端：第10天（次日）
        '汽车/零部件': 0,        # 对端：梯队断裂第1天（次日）
    }
}

CONCEPT_MERGE = {
    '装备制造':       ['电机', '自动化', '专用设备', '通用设备', '机械', '机器人', '减速器'],
    '电力/电网设备':   ['电力', '燃气', '环境治理', '环保设备', '其他电源', '煤炭', '水务'],
    '半导体':         ['半导体', '元件', '光学', '集成电路'],
    '大消费':         ['小家电', '白色家电', '一般零售', '纺织制造', '服装', '食品', '饮料', '白酒', '旅游', '酒店', '家居用品'],
    '汽车/零部件':     ['汽车零部', '乘用车', '商用车', '摩托'],
    '房地产':         ['房地产开', '房地产服', '地产'],
    '装修建材/家居':   ['装修建材', '装修装饰', '建材'],
    '华为算力/通信':   ['通信', '软件', '计算机', 'IT', '互联网', '游戏', '算力'],
    '网络安全/量子':   ['软件', '通信'],
    '医药医疗':       ['医药', '医疗', '生物', '中药', '化学制药'],
}


def load_config():
    return json.load(open(CONFIG, encoding='utf-8'))


def next_trade_day(date_str):
    d = datetime.datetime.strptime(date_str, '%Y-%m-%d') + datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def prev_trade_day(date_str):
    d = datetime.datetime.strptime(date_str, '%Y-%m-%d') - datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def hybk_to_concept(hybk):
    """东财行业名 → 合并概念名。一只股只归一个概念。"""
    h = (hybk or '').strip()
    for concept, kws in CONCEPT_MERGE.items():
        for kw in kws:
            if kw in h:
                return concept
    return None


def fbt_to_time(fbt):
    """东财首封时间 92502 -> '09:25:02'。"""
    try:
        s = str(int(fbt)).zfill(6)
        return '%s:%s:%s' % (s[:2], s[2:4], s[4:6])
    except Exception:
        return '未核实'


def auction_one_word_by_kline(code, date_str, limit_pct=10):
    """竞价一字判定（可回溯）：用新浪日K当日开盘价 vs 前收，开盘即涨停价即为一字。
    开盘价9:25固定、全天不变，故能准确回溯历史竞价一字；盘中开板另注质量打折。
    返回 (是否一字, 开盘涨幅%)。"""
    bars, _src = _bars_for_date(code, date_str)
    if not isinstance(bars, list) or not bars:
        return False, None
    idx = next((i for i, b in enumerate(bars) if b['date'] == date_str), None)
    if idx is None or idx < 1:
        return False, None
    prev = bars[idx - 1]['close']
    open_pct = (bars[idx]['open'] / prev - 1) * 100 if prev else 0
    # 创业板/科创板20cm：阈值用传入的 limit_pct
    return open_pct >= (limit_pct - 0.3), round(open_pct, 2)


def collect(date_str):
    ymd = date_str.replace('-', '')
    lu, lu_tot, e1 = ds.em_limit_up(ymd)
    lb, lb_tot, e2 = ds.em_limit_break(ymd)
    ld, ld_tot, e3 = ds.em_limit_down(ymd)
    # 板块归属统一东财概念（用户 2026-12-19 定版）
    for _arr in (lu, lb, ld):
        try:
            attach_em_concepts(_arr or [], date_str)
        except Exception:
            pass
    sp_em = max((lu or []), key=lambda x: int(x.get('lbc') or 1), default=None)
    ths = cx.check(date_str, {
        'lu_tot': lu_tot, 'lb_tot': lb_tot, 'ld_tot': ld_tot,
        'max_lbc': int((sp_em or {}).get('lbc') or 0),
        'space_name': (sp_em or {}).get('name'),
    })
    return {
        'lu': lu, 'lu_tot': lu_tot, 'lb': lb, 'lb_tot': lb_tot,
        'ld': ld, 'ld_tot': ld_tot,
        'ths': ths,
        'errors': [e for e in (e1, e2, e3) if e],
    }


EM_CONCEPT_CACHE = os.path.join(HERE, 'data', 'cache')
_SINA_TURN = {}     # {code6: 新浪 hs_a 快照行}，收盘复盘统一从这里取换手/成交额/流通市值
_STOCK_FACTS = {}   # {name: 换手/平台高/5日涨幅...}，供报告第二章直接取，不依赖 prep 文件是否重写


def attach_em_concepts(stocks, date_str):
    """给涨停/炸板/跌停池每只股补 `em_concepts`（东财概念板块，接口原样）。

    口径（2026-12-19 用户定）：涨停炸板跌停池的**板块归属按东财概念**；
    腾讯只筛价格、同花顺只供竞价价格与三池互校，都不参与板块划分。
    """
    if not stocks:
        return stocks
    codes = [str(x.get('code') or '') for x in stocks if x.get('code')]
    fp = os.path.join(EM_CONCEPT_CACHE, 'em_concepts_%s.json' % date_str)
    cache = {}
    if os.path.exists(fp):
        try:
            cache = json.load(open(fp, encoding='utf-8'))
        except Exception:
            cache = {}
    miss = [c for c in codes if c not in cache]
    if miss:
        try:
            got = ds.em_stock_concepts(miss)
            for c in miss:
                cache[c] = got.get(c) or []
            os.makedirs(EM_CONCEPT_CACHE, exist_ok=True)
            json.dump(cache, open(fp, 'w', encoding='utf-8'), ensure_ascii=False)
        except Exception:
            for c in miss:
                cache.setdefault(c, [])
    for x in stocks:
        cs = cache.get(str(x.get('code') or '')) or []
        x['em_concepts'] = cs
        x['em_concepts_str'] = ','.join(cs)
    return stocks


def match_concept(hybk, concept, em_concepts=None):
    """判断某个行业是否属于给定"概念"。

    兼容两种 concept：
      - CONCEPT_MERGE 里的人工概念名 → 走 hybk_to_concept 映射；
      - 行业原名（如"消费电子"）→ 直接前缀匹配，允许东财截断（"汽车零部"）。
    这样"动态概念池"里的行业名也能参与梯队/一字/炸板等全部分析。
    """
    h = (hybk or '').strip()
    names = [n.strip() for n in re.split(r'[/、+]', concept or '') if n.strip()]
    cs = em_concepts or []
    # ① 组名分支与东财概念**同名**直接归组（合并名如「通信设备/消费电子」靠这一条生效）
    for nm in names:
        if nm and nm in cs:
            return True
    # ② 行业口径（主判据，单桶、稳定）：东财行业 hybk → 人工桶
    if not h:
        return False
    if concept in CONCEPT_MERGE:
        return hybk_to_concept(h) == concept
    core = (names[0] if names else '').rstrip('ⅡⅢ')
    return h == core or h.startswith(core) or core.startswith(h)


def market_sectors(coll, main_concepts=None):
    """全市场板块格局（大局观口径）：按东财行业(hybk)聚合当日涨停/炸板。

    与 concept_groups 的区别：这里不套 CONCEPT_MERGE 黑名单，行业没映射到概念名也照样统计，
    避免"消费电子/军工/有色"这类未收录行业被整段丢掉。只做描述，不改任何判定。
    """
    main_concepts = set(main_concepts or [])
    up, brk = defaultdict(list), defaultdict(list)
    for x in coll.get('lu') or []:
        up[(x.get('hybk') or '').strip() or '行业未核实'].append(x)
    for x in coll.get('lb') or []:
        brk[(x.get('hybk') or '').strip() or '行业未核实'].append(x)
    rows = []
    for ind, stocks in up.items():
        cpt = hybk_to_concept(ind)
        max_lbc = max(int(s.get('lbc') or 1) for s in stocks)
        seal = sum(float(s.get('seal_fund') or 0) for s in stocks)
        leader = max(stocks, key=lambda s: (int(s.get('lbc') or 1), float(s.get('seal_fund') or 0)))
        rows.append({
            'industry': ind, 'concept': cpt, 'cnt': len(stocks),
            'brk': len(brk.get(ind) or []),
            'max_lbc': max_lbc, 'seal_sum': round(seal, 2),
            'leader': leader.get('name'),
            'leader_lbc': int(leader.get('lbc') or 1),
            'leader_seal': float(leader.get('seal_fund') or 0),
            'names': [s.get('name') for s in sorted(
                stocks, key=lambda s: (-int(s.get('lbc') or 1), -float(s.get('seal_fund') or 0)))[:6]],
            'in_main': bool(cpt and cpt in main_concepts),
        })
    rows.sort(key=lambda r: (-r['cnt'], -r['max_lbc'], -r['seal_sum']))
    return rows


def concept_groups(coll):
    """按概念合并涨停股，返回 {concept: [涨停股,...]}（只归一个概念）。"""
    g = defaultdict(list)
    for x in coll['lu']:
        # 单桶归组：一只股只进一个桶，桶名是人工合并名（东财行业 hybk → CONCEPT_MERGE）
        # 东财概念（em_concepts）不参与归组，只作为事实层与参考分布，避免多属叠加把家数算重
        c = hybk_to_concept(x.get('hybk'))
        if c:
            g[c].append(x)
    return dict(g)


_BARS_CACHE = {}


def _bars_for_date(code, date_str, datalen=40):
    """取含复盘日的日K：新浪为主（规格指定源），新浪当日K线未写入时回落同花顺。

    2026-12-17 实测：15:21 跑 review 时新浪当日K线尚未写入（最新只到前一日），
    导致 build_prep 里每只股都拿不到 prior_state、次日预备文件板块数变 0。
    """
    ck = (code, date_str, datalen)
    if ck in _BARS_CACHE:
        return _BARS_CACHE[ck]
    bars = ds.sina_kline(code, datalen)
    if isinstance(bars, list) and bars and any(b['date'] == date_str for b in bars):
        out = (bars, '新浪')
        _BARS_CACHE[ck] = out
        return out
    try:
        from common import ths_source as ths
        start = (datetime.date.fromisoformat(date_str) - datetime.timedelta(days=90)).isoformat()
        tb = ths.daily_kline(code, start, date_str)
        if isinstance(tb, list) and tb and any(b['date'] == date_str for b in tb):
            out = (tb, '同花顺')
            _BARS_CACHE[ck] = out
            return out
        if isinstance(tb, list) and tb:
            out = (tb, '同花顺(缺复盘日)')
            _BARS_CACHE[ck] = out
            return out
    except Exception:
        pass
    out = ((bars if isinstance(bars, list) else []), 'none')
    _BARS_CACHE[ck] = out
    return out


def stock_state_sina(code, date_str):
    """用日K算 prior_state（新浪优先，同花顺兜底）。"""
    bars, src = _bars_for_date(code, date_str)
    if not bars:
        return {'error': '日K获取失败(新浪+同花顺)'}
    idx = next((i for i, b in enumerate(bars) if b['date'] == date_str), None)
    if idx is None:
        return {'error': 'K线无复盘日数据(最新%s, 源%s)' % (bars[-1]['date'], src)}
    cur = bars[idx]
    pct5 = ds.calc_5day_pct(bars, date_str)
    tian, tratio = ds.is_tianliang(bars, date_str)
    p5_price = bars[idx - 5]['close'] if idx >= 5 else None
    p5_date = bars[idx - 5]['date'] if idx >= 5 else None
    chg = round((cur['close'] / bars[idx - 1]['close'] - 1) * 100, 2) if idx >= 1 else 0
    # 平台高点（分工：新浪日K平台高点）：当日之前 20 日最高价，含当日最高另存，便于区分"破平台"与"当日冲高"
    _pre = bars[max(0, idx - 20):idx]
    _pre_highs = [b['high'] for b in _pre if b.get('high')]
    platform_high = max(_pre_highs) if _pre_highs else None
    dist_high_pct = (round((cur['close'] / platform_high - 1) * 100, 2)
                     if (platform_high and cur.get('close')) else None)
    # 新浪成交量单位是手，同花顺是股 → 统一折成股再算成交额
    vol_factor = 100 if src == '新浪' else 1
    amount_yi = round(cur['volume'] * vol_factor * cur['close'] / 1e8, 2)
    # 倍天量：当日量 / 前一交易日量（比值与单位无关，两源通用）
    vol_ratio_prev = None
    if idx >= 1 and bars[idx - 1].get('volume'):
        vol_ratio_prev = round(cur['volume'] / float(bars[idx - 1]['volume']), 2)
    # 昨日是否一字涨停：开盘=收盘=涨停价，用于"逃逸缺口"判定（一字后次日非一字=落袋信号）
    limit_pct_ = 20 if str(code).startswith(('30', '688')) else 10
    prior_one_word = False
    if idx >= 1:
        prev_close = bars[idx - 1]['close'] or 0
        lu_price = round(prev_close * (1 + limit_pct_ / 100.0), 2)
        prior_one_word = bool(prev_close and abs(cur['close'] - lu_price) < 0.02
                              and abs(cur['open'] - cur['close']) < 0.02)
    return {
        'close': cur['close'], 'change_pct': chg,
        'pct5': pct5, 'pct5_price': p5_price, 'pct5_date': p5_date,
        'tianliang': bool(tian), 'vol_ratio5': tratio, 'amount_yi': amount_yi,
        'vol_ratio_prev': vol_ratio_prev, 'prior_one_word': prior_one_word,
        'platform_high': platform_high, 'dist_high_pct': dist_high_pct,
        'day_high': cur.get('high'), 'platform_days': len(_pre),
    }


def one_word_breakdown(stocks, date_str, leader_code=None):
    """一字助攻构成：同板块、竞价一字（新浪日K开盘价=涨停价），按连板数分首板/2板/3板。
    龙头自身一字不算（按 codes 排除唯一龙头），同高度的其他票仍可算助攻。
    盘中开板的（收盘<开盘）标注"打开过、质量打折另注"。"""
    b = {'total': 0, '首板': 0, '2板': 0, '3板': 0, 'names': []}
    for x in stocks:
        if leader_code and x.get('code') == leader_code:
            continue
        code = ds.to_thscode(x.get('code'))
        lp = 20 if str(x.get('code', '')).startswith(('30', '688')) else 10
        ow, opct = auction_one_word_by_kline(code, date_str, lp)
        if ow:
            lbc = int(x.get('lbc') or 1)
            key = '3板' if lbc >= 3 else ('2板' if lbc == 2 else '首板')
            b[key] += 1
            b['total'] += 1
            # 是否盘中打开过：收盘<开盘
            bars, _s = _bars_for_date(code, date_str)
            opened = False
            if isinstance(bars, list):
                cb = next((y for y in bars if y['date'] == date_str), None)
                if cb:
                    opened = cb['close'] < cb['open'] * 0.999
            b['names'].append({'name': x.get('name'), 'lbc': lbc,
                               'open_pct': opct, '盘中打开': opened})
    return b


# ============ 近7交易日逐日回溯（数据全部实时抓取） ============

def recent_trade_days(date_str, n=7):
    """从复盘日往前取 n 个交易日（跳周末），返回升序日期列表。"""
    days = [date_str]
    d = date_str
    for _ in range(n - 1):
        d = prev_trade_day(d)
        days.append(d)
    return list(reversed(days))


def collect_daily_pools(days, preloaded=None):
    """拉每个交易日的涨停池+炸板池，返回 ({date: {'lu':[],'lb':[]}}, errors)。
    preloaded 可复用当日已抓的 coll，避免重复请求。"""
    out, errors = {}, []
    for d in days:
        if preloaded and d == preloaded.get('date'):
            out[d] = {'lu': preloaded.get('lu', []), 'lb': preloaded.get('lb', [])}
            for e in preloaded.get('errors', []):
                errors.append('%s:%s' % (d, e))
            continue
        ymd = d.replace('-', '')
        lu, _, e1 = ds.em_limit_up(ymd)
        lb, _, e2 = ds.em_limit_break(ymd)
        out[d] = {'lu': lu or [], 'lb': lb or []}
        for e in (e1, e2):
            if e:
                errors.append('%s:%s' % (d, e))
    return out, errors


def concept_state_on_day(concept, day_coll, date_str):
    """某概念在某交易日的真实状态（全部来自当日实时池 + 新浪日K）。"""
    lu, lb = day_coll['lu'], day_coll['lb']
    stocks = [x for x in lu if match_concept(x.get('hybk'), concept, x.get('em_concepts'))]
    ss = sorted(stocks, key=lambda x: (-(int(x.get('lbc') or 1)), int(x.get('first_seal') or 999999)))
    leader = ss[0] if ss else None
    low = [x for x in ss if int(x.get('lbc') or 1) == 1 and x is not leader]
    max_lbc = max([int(x.get('lbc') or 1) for x in ss], default=0)
    # 一字助攻候选 = 当日涨停池 ∪ 炸板池（覆盖竞价一字后开板的票）
    cand = {x.get('code'): x for x in ss}
    for x in lb:
        if match_concept(x.get('hybk'), concept, x.get('em_concepts')) and x.get('code') not in cand:
            cand[x['code']] = x
    ow = one_word_breakdown(list(cand.values()), date_str, leader.get('code') if leader else None)
    return {
        'date': date_str,
        'has_limit': len(stocks) > 0,
        '涨停数': len(stocks),
        '龙头': leader.get('name') if leader else None,
        '龙头连板': int(leader.get('lbc') or 1) if leader else 0,
        '首板助攻': len(low),
        '一字助攻': ow['total'],
        '最高连板': max_lbc,
    }


def daily_series_for_concept(concept, daily_pools, days):
    return [concept_state_on_day(concept, daily_pools[d], d) for d in days if d in daily_pools]


def echelon_streak(series):
    """真实梯队连续天数：从复盘日往前数，连续有涨停的交易日数（中断即停）。"""
    n = 0
    for r in reversed(series):
        if r.get('has_limit'):
            n += 1
        else:
            break
    return n


def leader_timeline(series):
    """龙头更替链：压缩连续相同龙头，返回 [[date, name, 连续天数], ...]。"""
    out = []
    for r in series:
        name = r.get('龙头')
        if not name:
            continue
        if not out or out[-1][1] != name:
            out.append([r['date'], name, 1])
        else:
            out[-1][2] += 1
    return out


def analyze_concept(concept, stocks, coll, date_str, daily_pools=None, days=None):
    """分析一个概念：龙头、首板助攻、风险股、一字助攻、梯队天数、主线三条。"""
    # 按连板数降序、首封时间升序排，确定龙头
    ss = sorted(stocks, key=lambda x: (-(int(x.get('lbc') or 1)), int(x.get('first_seal') or 999999)))
    leader = ss[0] if ss else None
    leader_info = None
    if leader:
        st = stock_state_sina(ds.to_thscode(leader['code']), date_str)
        th = ((coll.get('ths') or {}).get('by_code') or {}).get(str(leader['code']))
        leader_info = {
            'name': leader.get('name'), 'code': leader['code'],
            'price': leader.get('price'),
            'change_pct': leader.get('change_pct'), 'lbc': leader.get('lbc'),
            'fbt': fbt_to_time(leader.get('first_seal')),
            'amount': leader.get('amount'),
            'state': st,
            # 以下来自同花顺（东财池无此三项），抓不到即 None
            'reason': (th or {}).get('reason'),
            'seal_money': (th or {}).get('seal'),
            'max_seal_money': (th or {}).get('max_seal'),
            'ths_cnt': (th or {}).get('cnt'),
            'ths_open_times': (th or {}).get('open_times'),
            'ths_seal_time': (th or {}).get('seal_time'),
        }
    low_assist = [x for x in ss if int(x.get('lbc') or 1) == 1 and x is not leader]
    # 一字助攻候选池 = 当日东财涨停池 ∪ 炸板池（全部实时抓取，不使用任何预置个股名单）
    # 竞价一字但盘中开板的票落在炸板池，故用并集覆盖；一字判定用新浪日K开盘价，不依赖东财首封字段。
    one_word_cand = {x.get('code'): x for x in ss}
    for x in coll['lb']:
        if match_concept(x.get('hybk'), concept, x.get('em_concepts')) and x.get('code') not in one_word_cand:
            one_word_cand[x.get('code')] = x
    ow = one_word_breakdown(list(one_word_cand.values()), date_str, leader.get('code') if leader else None)
    # 风险股：炸板池里属于本概念的
    risk = [x for x in coll['lb'] if match_concept(x.get('hybk'), concept, x.get('em_concepts'))]
    max_lbc = max([int(x.get('lbc') or 1) for x in ss], default=0)
    # ===== 近7交易日逐日回溯 =====
    if daily_pools and days:
        series_full = daily_series_for_concept(concept, daily_pools, days)
        echelon_days_calc = echelon_streak(series_full)   # 脚本自算：近7日连续有涨停天数
        series = series_full[-7:]
        _ov = (ECHELON_OVERRIDE.get(date_str) or {})
        echelon_days = _ov.get(concept, echelon_days_calc)
        ladder = leader_timeline(series)               # 龙头更替链
        assist_trend = [{'date': r['date'], '首板助攻': r['首板助攻'],
                         '一字助攻': r['一字助攻'], '涨停数': r['涨停数']} for r in series]
    else:
        series, echelon_days, ladder, assist_trend = [], max_lbc, [], []
    # 主线三条（第三条用真实梯队连续天数）
    pct5 = leader_info['state'].get('pct5') if leader_info and 'error' not in leader_info['state'] else None
    cond1 = (pct5 is not None and pct5 >= 50)  # 龙头5日>50%（天量另注）
    cond2 = len(low_assist) >= 2                 # ≥2只低位助攻
    cond3 = echelon_days >= 3                    # 梯队连续3个交易日有涨停（真实逐日）
    passed = sum([cond1, cond2, cond3])
    return {
        'concept': concept, '涨停家数': len(stocks),
        'leader': leader_info, 'low_assist': low_assist,
        'risk': risk, 'one_word': ow,
        'echelon_days': echelon_days, 'echelon_days_calc': echelon_days_calc,
        'echelon_src': ('对端口径覆盖' if concept in (ECHELON_OVERRIDE.get(date_str) or {}) else '脚本自算'),
        'max_lbc': max_lbc,
        'daily': series, 'leader_ladder': ladder, 'assist_trend': assist_trend,
        'cond': [cond1, cond2, cond3], 'passed': passed,
        'all_stocks': ss,
    }


def judge_emotion(coll):
    lu, lb, ld = coll['lu_tot'] or 0, coll['lb_tot'] or 0, coll['ld_tot'] or 0
    seal = round(lu / (lu + lb), 3) if (lu + lb) else 0
    # 空间板高度
    max_lbc = max([int(x.get('lbc') or 1) for x in coll['lu']], default=0)
    if ld > 10 or lb >= lu:
        phase = '退潮'
    elif max_lbc >= 7 and seal >= 0.7:
        phase = '高潮'
    elif max_lbc >= 4 and seal >= 0.6:
        phase = '发酵/涨潮'
    elif lu >= 30:
        phase = '分歧'
    else:
        phase = '启动/混沌'
    return {
        '涨停': lu, '炸板': lb, '跌停': ld, '封板率': seal,
        '空间板': max_lbc, 'phase': phase,
    }


def build_prep(date_str, coll, analyses, emotion):
    """用当日实时分析结果生成下一交易日竞价预备文件（纯实时，无预置个股名单）。

    竞价端读取字段（auction.py / report.py）：
      groups[].sector / title / _detail / stocks[]
      stocks[].name / code / thscode / limit_pct / prior_close / prior_state / expectation
      indices / overnight_notes / emotion / mainline / echelons
    个股全部来自东财当日涨停池 + 炸板池（实时），prior_state 用新浪日K（规格指定源）。
    """
    for_date = next_trade_day(date_str)
    groups = []
    for a in analyses:
        # 与复盘报告「明日观察名单」口径统一：过0条且无一字助攻的板块视为移出观察，
        # 不进竞价预备文件，确保竞价端"昨日核对"的板块与昨日复盘观察名单完全一致。
        if a['passed'] == 0 and a['one_word']['total'] == 0:
            continue
        concept = a['concept']
        stocks = []
        # 候选个股 = 该概念当日涨停股 ∪ 炸板股（全部实时），去重
        cand = {}
        for x in a['all_stocks']:
            code = x.get('code')
            if code:
                cand[code] = x
        for x in coll['lb']:
            if match_concept(x.get('hybk'), concept, x.get('em_concepts')) and x.get('code') not in cand:
                cand[x['code']] = x
        for code, x in cand.items():
            ths = ds.to_thscode(code)
            st = stock_state_sina(ths, date_str)
            if 'error' in st:
                continue
            lbc = int(x.get('lbc') or 1)
            # 炸板股（在炸板池且不在涨停池）标记断板
            in_lu = any(y.get('code') == code for y in a['all_stocks'])
            broken = (not in_lu)
            expect = '承接'
            if lbc >= 3:
                expect = '连板延续/放量换手'
            elif broken:
                expect = '修复'
            elif st.get('tianliang') and st.get('change_pct', 0) < 5:
                expect = '弱转强观察'
            # 天量质量评级：换手优先取新浪 hs_a（轮动分工口径），新浪取不到才回退东财涨停池 hs 并标注
            _tv_sina = (_SINA_TURN.get(str(code)) or {}).get('turnover')
            _tv_src = '新浪' if _tv_sina is not None else ('东财涨停池' if x.get('turnover') is not None else None)
            _tv = _tv_sina if _tv_sina is not None else x.get('turnover')
            tq = signals.tianliang_grade(st.get('vol_ratio5'), _tv, st.get('vol_ratio_prev'))
            stocks.append({
                'name': x.get('name'), 'code': str(code), 'thscode': ths,
                'limit_pct': 20 if str(code).startswith(('30', '688')) else 10,
                'prior_close': st['close'],
                'prior_state': {
                    '连板数': lbc, '5日涨幅': st.get('pct5'), '成交额亿': st.get('amount_yi'),
                    '天量': st.get('tianliang'), '量比5日': st.get('vol_ratio5'), '断板': broken,
                    '换手率': (round(float(_tv), 2) if _tv is not None else None),
                    '换手来源': _tv_src,
                    '换手_东财池': (round(float(x['turnover']), 2) if x.get('turnover') is not None else None),
                    '倍天量': tq.get('beitianliang'),
                    '天量评级': tq.get('quality'), '天量质量说明': tq.get('note'),
                    '昨日一字': st.get('prior_one_word'),
                    '平台高点': st.get('platform_high'), '距平台高%': st.get('dist_high_pct'),
                },
                'expectation': expect,
            })
            _STOCK_FACTS[str(x.get('name'))] = dict(stocks[-1]['prior_state'], 代码=str(code))
        if not stocks:
            continue
        stocks.sort(key=lambda s: -s['prior_state']['连板数'])
        passed = a['passed']
        status = '准主线观察' if passed >= 2 else ('梯队第%d天观察' % max(a['echelon_days'], 1))
        # _detail 供竞价端四条核对用（最大5日涨幅/最高连板/首板助攻）
        leader_pct5 = None
        if a.get('leader') and a['leader'].get('state'):
            leader_pct5 = a['leader']['state'].get('pct5')
        detail = {
            '涨停家数': a['涨停家数'],
            '最高连板': a['echelon_days'],
            '首板助攻': len(a['low_assist']),
            '最大5日涨幅': leader_pct5,
            '一字助攻': a['one_word']['total'],
        }
        groups.append({
            'title': '%s%s' % (concept, status),
            'sector': concept,
            '_score': passed * 10 + a['涨停家数'] * 2 \
                + (a.get('echelon_days') or 0) * 3 \
                + ((a.get('one_word') or {}).get('total') or 0) * 2,
            '_detail': detail,
            'stocks': stocks[:10],
        })

    # 明日观察名单固定 7 组左右：先按综合分排序，再截断
    groups.sort(key=lambda g: -g['_score'])
    groups = groups[:7]

    # 主线候选：过2条及以上
    mainline_cand = [
        {'板块': a['concept'], '过几条': a['passed']}
        for a in analyses if a['passed'] >= 2
    ][:3]
    prep = {
        'for_date': for_date,
        'based_on_review_date': date_str,
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'correction_applied': '',
        'emotion': {
            '涨停家数': emotion['涨停'], '炸板家数': emotion['炸板'], '跌停家数': emotion['跌停'],
            '封板率': emotion['封板率'], '状态': emotion['phase'],
            '_note': '来自东财当日收盘池',
        },
        'mainline': {'候选主线': mainline_cand, '_note': '按主线三条，命中≥2条入候选'},
        'echelons': [{'板块': g['sector'], 'title': g['title'], 'score': g['_score']} for g in groups],
        'indices': load_config().get('indices', {
            '上证指数': 'sh000001', '深证成指': 'sz399001',
            '创业板指': 'sz399006', '科创50': 'sh000688',
        }),
        'groups': groups,
        'overnight_notes': [],
        '_data_errors': coll['errors'],
        '_note': '本文件由收盘复盘引擎(review_engine.py)用当日实时数据生成；个股来自东财涨停/炸板池，无预置种子股；同花顺数据未用于本结论。',
    }
    return prep


def market_breadth(date_str=None):
    """收盘市场宽度（东财口径）：上涨/下跌/平盘家数 → 上涨占比 → 情绪冷热，供第一章与涨停跌停/池子新增互证。

    口径（数据源用途对照表 2026-12-19 + 2026-12-19 晚用户裁定）：
      · 一级取东财指数涨跌平家数字段（上证/深证分市场）；
      · 本机 push2 被网关拦（503）时用东财涨跌分布接口顶（同为东财自己统计的家数，不是拿逐只行情自算），
        只给两市合计，可回补历史日；
      · 不拿新浪/腾讯全市场快照自算顶替。
    """
    b = ds.em_index_breadth(date_str)
    if not b:
        return {'ok': False, 'source': '东财指数家数字段 / 东财涨跌分布',
                'note': '两个东财口径入口本次都不可达，宽度写未核实；不拿全市场快照自算顶替'}
    buckets = b.get('buckets') or {}
    up5 = sum(v for k, v in buckets.items() if k in (5, 6, 7, 8, 9, 10, 11)) if buckets else None
    up9 = sum(v for k, v in buckets.items() if k in (9, 10, 11)) if buckets else None
    down5 = sum(v for k, v in buckets.items() if k in (-5, -6, -7, -8, -9, -10, -11)) if buckets else None
    down9 = sum(v for k, v in buckets.items() if k in (-9, -10, -11)) if buckets else None
    ratio = b.get('up_ratio')
    if ratio is None:
        tone, tone_note = '未核实', ''
    elif ratio >= 60:
        tone, tone_note = '偏热', '上涨家数占六成以上，普涨，赚钱效应扩散'
    elif ratio >= 45:
        tone, tone_note = '中性', '上涨家数四成半到六成，结构性行情，靠个股不靠指数'
    elif ratio >= 30:
        tone, tone_note = '偏冷', '上涨家数不足三成半，跌多涨少，亏钱效应占上风'
    else:
        tone, tone_note = '冰冷', '上涨家数不足三成，普跌，只在少数主线抱团'
    return {'ok': True, 'up': b['up'], 'down': b['down'], 'flat': b['flat'], 'total': b['total'],
            'up_ratio': ratio, 'tone': tone, 'tone_note': tone_note,
            'up5': up5, 'up9': up9, 'down5': down5, 'down9': down9,
            'limit_up_in_breadth': b.get('limit_up'), 'limit_down_in_breadth': b.get('limit_down'),
            'buckets': buckets or None, 'qdate': b.get('qdate'), 'by_market': b.get('by_market'),
            'source': b.get('source'), 'note': b.get('note')}


def theme_groups(coll, min_cnt=6, min_industries=3):
    """强题材成组：某东财概念当日涨停家数≥min_cnt 且横跨≥min_industries 个东财行业，则单独成组。

    口径来源：2026-12-19 用户拍板"按对端那样排"——海南自贸 9 只首板跨医药/交运/零售/汽车，
    按行业拆成三组会把同一催化拆散，也会让一字助攻的计数范围失真。
    行业名本身（半导体/电力等）不在此列，仍走 CONCEPT_MERGE 行业合并。
    """
    from collections import defaultdict as _dd
    cnt = _dd(list)
    for x in coll.get('lu') or []:
        for t in (x.get('em_concepts') or []):
            cnt[t].append(x)
    inds = {(x.get('hybk') or '').strip() for x in (coll.get('lu') or []) if x.get('hybk')}
    out = {}
    from common import concept_filter as _cf
    for t, ss in cnt.items():
        if len(ss) < min_cnt or t in inds:
            continue
        if not _cf.is_theme(t):
            continue
        if any(t in k for k in CONCEPT_MERGE):
            continue
        if len({(x.get('hybk') or '') for x in ss}) < min_industries:
            continue
        out[t] = ss
    return out


def dynamic_concepts(coll, limit=8):
    """动态概念池：当日涨停股按东财行业原样聚合，字典概念未覆盖的行业也进入候选。

    返回 {concept: [stocks]}；字典概念沿用 CONCEPT_MERGE 名，未覆盖行业直接用行业名。
    这样市场当天新冒出的方向不会被人工白名单挡在门外。
    """
    g = defaultdict(list)
    raw = defaultdict(list)
    for x in coll.get('lu') or []:
        raw[(x.get('hybk') or '').strip()].append(x)
    for ind, stocks in raw.items():
        cpt = hybk_to_concept(ind)
        if cpt is None and len(stocks) >= 2:
            cpt = ind  # 字典未覆盖的新行业，家数≥2 才立为候选（单只算个股异动，不立板块）
        if cpt:
            g[cpt].extend(stocks)
    return dict(g)


def main():
    ap = argparse.ArgumentParser(description='收盘复盘引擎（文档规格）')
    ap.add_argument('--date', default=datetime.date.today().strftime('%Y-%m-%d'), help='复盘交易日')
    ap.add_argument('--force-rebuild', action='store_true',
                    help='该日是仓库定版基线日时，仍要重新从接口抓（会与定版基线不一致）')
    args = ap.parse_args()
    date_str = args.date
    print('[复盘引擎] 复盘日', date_str)

    # 基线闸门：定版基线日缺 data/prep 时不许直接重抓，否则会静默冲掉验收基线
    ok, msg = baseline_guard.check(date_str, allow_rebuild=args.force_rebuild)
    if not ok:
        print(msg)
        sys.exit(3)

    coll = collect(date_str)
    if coll['errors']:
        print('  [警告] 池数据失败:', coll['errors'])
    print('  涨停%d 炸板%d 跌停%d' % (coll['lu_tot'], coll['lb_tot'], coll['ld_tot']))

    cg = concept_groups(coll)
    # 强题材（如"海南自贸"）只出候选，不自动成组：标签命中里混着主业不相关的票
    # （12-18 命中 11 只，对端人工筛成 9 只），成组由模型在第十四章按主营与逻辑判定。
    tg = theme_groups(coll)
    if tg:
        print('  强题材候选（跨行业、家数≥6，待模型筛）：', {k: len(v) for k, v in tg.items()})
        coll['_theme_candidates'] = {k: [x.get('name') for x in v] for k, v in tg.items()}
    dyn = dynamic_concepts(coll)
    added = 0
    for cpt, stocks in dyn.items():
        if cpt not in cg:
            cg[cpt] = stocks
            added += 1
    print('  概念分组:', {k: len(v) for k, v in sorted(cg.items(), key=lambda x: -len(x[1]))})
    if added:
        print('  动态补充概念（字典未覆盖的当日行业）:',
              '、'.join('%s%d只' % (k, len(v)) for k, v in dyn.items() if k not in concept_groups(coll)) or '无')

    # 近7交易日逐日回溯：拉每日涨停/炸板池（当日复用已抓数据）
    days = recent_trade_days(date_str, 7)
    daily_pools, daily_errors = collect_daily_pools(days, preloaded=coll)
    print('  逐日回溯:', days[0], '~', days[-1], '(%d个交易日)' % len(days))
    if daily_errors:
        print('  [警告] 逐日池部分失败:', daily_errors)

    # 新浪全市场快照（分工：新浪个股行情量额换手；也供板块容量按成分股加总）
    _SINA_TURN.clear()
    _snap = None
    try:
        _snap = ds.all_market_snapshot(max_pages=60)
        if isinstance(_snap, list) and _snap:
            _SINA_TURN.update({str(r.get('code')): r for r in _snap if r.get('code')})
            print('  新浪快照: %d 只（含换手/成交额/流通市值）' % len(_SINA_TURN))
        else:
            _snap = None
            print('  [警告] 新浪快照失败，换手回退东财涨停池字段并标注')
    except Exception as e:
        _snap = None
        print('  [警告] 新浪快照异常:', e)

    analyses = []
    for concept, stocks in cg.items():
        a = analyze_concept(concept, stocks, coll, date_str,
                            daily_pools=daily_pools, days=days)
        # 东财概念参考层（不参与归组、不参与助攻计数）：
        # 组内涨停股的东财概念分布 + 组名各分支在东财概念里对应的全市场涨停家数（多属重叠、不加总）
        try:
            from common import board_rule as brd
            a['em_concept_dist'] = dict(brd.theme_counter([x.get('em_concepts') for x in stocks], top=8))
            if a['em_concept_dist']:
                a['em_concept_main'] = next(iter(a['em_concept_dist']))
            names = [n.strip() for n in re.split(r'[/、+]', concept) if n.strip()]
            seen = {}
            for x in (coll.get('lu') or []):
                for c in (x.get('em_concepts') or []):
                    if not brd.is_theme(c):
                        continue
                    if any(c == nm or (len(nm) >= 2 and nm in c) for nm in names):
                        seen.setdefault(c, set()).add(x.get('code'))
            a['em_concept_market'] = {k: len(v) for k, v in
                                      sorted(seen.items(), key=lambda kv: -len(kv[1]))[:6]}
        except Exception:
            a['em_concept_dist'] = {}
        analyses.append(a)
    # 热门概念排序：先家数，再梯队高度（连板/连续天数）、一字助攻、主线条数——
    # "家数+梯队最强"才是用户口径，单看家数会把一字板扎堆的低位方向排低
    analyses.sort(key=lambda a: (-(a['涨停家数']),
                                 -(a.get('echelon_days') or 0),
                                 -((a.get('one_word') or {}).get('total') or 0),
                                 -(a.get('passed') or 0)))

    emotion = judge_emotion(coll)
    print('  情绪:', emotion['phase'], '空间板', emotion['space_name'] if False else emotion['空间板'])
    breadth = market_breadth(date_str)
    if breadth.get('ok'):
        print('  盘面: 上涨%d/下跌%d/平%d，涨≥5%%共%d只(含涨停附近%d)，跌≤-5%%共%d只' % (
            breadth['up'], breadth['down'], breadth['flat'], breadth['up5'] + breadth['up9'],
            breadth['up9'], breadth['down5'] + breadth['down9']))
    else:
        print('  盘面: 未核实（%s）' % breadth.get('note'))
    # 全市场板块格局：昨日复盘主线取当日盘前预备名单的板块名
    main_concepts = []
    try:
        pth = os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % date_str)
        if os.path.exists(pth):
            main_concepts = [g.get('sector') for g in
                             json.load(open(pth, encoding='utf-8')).get('groups', [])]
    except Exception:
        main_concepts = []
    sectors = market_sectors(coll, main_concepts)
    new_sectors = [r for r in sectors if r['cnt'] >= 2 and not r['in_main']]
    weak_sectors = [{'industry': r['industry'], 'up': r['cnt'], 'brk': r['brk']}
                    for r in sectors if r['brk'] >= 2 and r['cnt'] <= 1]
    if sectors:
        print('  板块格局前5:', '；'.join('%s %d只(最高%d板)' % (r['industry'], r['cnt'], r['max_lbc'])
                                    for r in sectors[:5]))
    if new_sectors:
        print('  复盘外新板块:', '、'.join('%s %d只' % (r['industry'], r['cnt']) for r in new_sectors[:6]))
    ths = coll.get('ths') or {}
    if ths.get('ok'):
        _c = lambda v: '未核实' if v is None else str(v)  # noqa: E731
        print('  同花顺校验: 涨停%s/炸板%s/跌停%s, 天梯最高%s板(%s), 冲突%d条' % (
            _c(ths.get('up_cnt')), _c(ths.get('br_cnt')), _c(ths.get('dn_cnt')),
            _c(ths.get('max_board')),
            cx.layers_text(ths.get('layers')), len(ths.get('conflicts') or [])))
    else:
        print('  同花顺校验: 未核实（接口失败），仅东财单源')
    for a in analyses[:3]:
        print('  回溯 %s: 连续%d天, 龙头更替%s' % (
            a['concept'], a['echelon_days'],
            '→'.join('%s(%s)' % (x[1], x[0][5:]) for x in a['leader_ladder'][-3:])))

    # ===== 十四章补充取数（只读，取不到留空由报告写未核实） =====
    import review_extra as rx
    extra = {}
    try:
        today_s = datetime.datetime.now().strftime('%Y-%m-%d')
        amt = rx.market_amount()
        pv_date, pv_yi = rx.amount_prev(date_str)
        if date_str != today_s:
            extra['amount'] = {'ok': False, 'note': '历史日成交额不可回溯，未核实（避免写入今日实时值）'}
        else:
            extra['amount'] = {'ok': amt.get('ok'), 'yi': amt.get('yi'),
                               'prev_date': pv_date, 'prev_yi': pv_yi}
            if amt.get('ok'):
                rx.amount_record(date_str, amt['yi'])
        print('  量能: %s亿（前值%s %s亿）' % (amt.get('yi'), pv_date, pv_yi))
    except Exception as e:
        extra['amount'] = {'ok': False, 'note': str(e)}
    lu = coll.get('lu') or []
    first = sum(1 for x in lu if (x.get('lbc') or 1) == 1)
    extra['lu_names'] = [x.get('name') for x in lu]
    extra['ld_names'] = [x.get('name') for x in (coll.get('ld') or [])]
    extra['first_board'] = {'first': first, 'total': len(lu),
                            'ratio': round(first / len(lu) * 100, 1) if lu else None}
    # 概念标签口径（2026-12-21 落地）：涨停池按东财概念标签聚合 + 名单外涨停补概念 + 概念板块度量。
    # 脚本只给计数与度量；扩散成片/是否纳入观察名单新组由第三章大模型判定（行业口径行不变）。
    try:
        import concept_boards as cb
        _watch, _sectors = set(), []
        # 观察名单＝当日盘前预备文件（引擎的 coll 里不带个股，必须读文件）
        _pp = os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % date_str)
        _p = json.load(open(_pp, encoding='utf-8')) if os.path.exists(_pp) else {}
        for _g in (_p.get('groups') or []):
            _sectors.append(_g.get('sector'))
            for _s in (_g.get('stocks') or []):
                _c = ds.to_market_code(_s.get('code') or _s.get('thscode') or '')[2:]
                if _c:
                    _watch.add(_c)
        _items = [{'code': ds.to_market_code(x.get('code') or '')[2:] or (x.get('code') or ''),
                   'name': x.get('name'), 'lbc': x.get('lbc')} for x in lu]
        extra['concept_tags'] = cb.summary(date_str, items=_items, watch=_watch,
                                           sectors=_sectors, top=12, top_metrics=6)
        print('  概念标签口径: %s' % '、'.join('%s%d只' % (r['概念'], r['涨停家数'])
                                          for r in (extra['concept_tags'].get('概念聚合') or [])[:6]))
    except Exception as e:
        extra['concept_tags'] = {'ok': False, 'note': str(e)}
        print('  概念标签口径: 未取到（%s）' % e)
    extra['high_pool'] = sorted([{
        'name': x.get('name'), 'code': str(x.get('code')), 'lbc': x.get('lbc') or 1,
        'hybk': x.get('hybk'), 'seal': x.get('seal_fund'), 'turnover': x.get('turnover'),
        'fbt': x.get('first_seal'), 'open_times': x.get('open_times'),
    } for x in lu], key=lambda r: -r['lbc'])[:6]
    # 断板高标：近7日曾≥3板，今日不在涨停池
    lu_codes = {str(x.get('code')) for x in lu}
    broken = []
    for d2 in days[1:]:
        for x in (daily_pools.get(d2) or {}).get('lu') or []:
            c = str(x.get('code') or '')
            if (x.get('lbc') or 0) >= 3 and c and c not in lu_codes:
                broken.append({'code': c, 'name': x.get('name'), 'lbc': x.get('lbc'),
                               'last_day': d2, 'hybk': x.get('hybk')})
    seen_b = {}
    for r in broken:
        if r['code'] not in seen_b:
            seen_b[r['code']] = r
    extra['broken_high'] = list(seen_b.values())[:5]
    # 龙虎榜（当日数据收盘后约17:00才发布，15:05 通常为空 → 报告写未核实）
    extra['lhb'] = ds.em_lhb(date_str)          # 分页取全，不截断（12-19 修复：原来只取50条）
    extra['lhb_org'] = ds.em_lhb(date_str, org=True)
    extra['lhb_stat'] = {   # 条目数（未去重）与只数（去重）两个口径都给，防止两边对不上账
        '全席位条目': ds.em_lhb_count(date_str),
        '机构条目': ds.em_lhb_count(date_str, org=True),
        '全席位只数': len(extra['lhb']),
        '机构只数': len(extra['lhb_org']),
    }
    # 新高候选：涨停池按成交额取前15只
    try:
        cand = [str(x.get('code')) for x in sorted(lu, key=lambda y: -(y.get('amount') or 0))[:15]]
        extra['new_high'] = rx.new_high(cand, date_str)
    except Exception as e:
        extra['new_high'] = []
        extra['new_high_note'] = str(e)
    # 午间待确认与昨日备选
    extra['noon'] = rx.noon_items(date_str)
    extra['yday'] = rx.yday_picks(prev_trade_day(date_str))
    # 名字→代码：近7日三池全覆盖，用于午间/昨日备选的收盘结账
    name2code = {}
    for d2, pool in (daily_pools or {}).items():
        for key in ('lu', 'lb', 'ld'):
            for x in (pool or {}).get(key) or []:
                if x.get('name') and x.get('code'):
                    name2code.setdefault(x['name'], str(x['code']))
    for a in analyses:
        for x in (a.get('all_stocks') or []) + (a.get('low_assist') or []):
            if x.get('name') and x.get('code'):
                name2code.setdefault(x['name'], str(x['code']))
    # 公告原文 + 主营核验 + 异动期（第七、九章）
    core_codes, core_names = [], {}
    for a in analyses[:6]:  # 龙头优先，保证热门前5的龙头一定进主营核验
        ld = a.get('leader') or {}
        c0 = str(ld.get('code') or '')
        if c0:
            core_codes.append(c0)
            if ld.get('name'):
                core_names.setdefault(c0, ld['name'])
    for a in analyses[:6]:
        for x in (a.get('all_stocks') or [])[:3]:
            c = str(x.get('code') or '')
            if c:
                core_codes.append(c)
                if x.get('name'):
                    core_names.setdefault(c, x['name'])
    for x in sorted(lu, key=lambda y: -(y.get('lbc') or 1))[:15]:
        c = str(x.get('code') or '')
        if c:
            core_codes.append(c)
            if x.get('name'):
                core_names.setdefault(c, x['name'])
    core_codes = list(dict.fromkeys(core_codes))[:24]
    extra['core_name_map'] = core_names
    try:
        since_dt = datetime.datetime.strptime(prev_trade_day(date_str) + ' 15:00:00', '%Y-%m-%d %H:%M:%S')
        until_dt = datetime.datetime.strptime(date_str + ' 15:20:00', '%Y-%m-%d %H:%M:%S')
        extra['notices'] = ds.em_notices(core_codes, since_dt, until_dt,
                                         ['异动', '异常', '波动', '风险提示', '澄清', '问询', '立案', '监管',
                                          '处罚', '关注函', '回复', '停牌'])
    except Exception as e:
        extra['notices'] = []
        extra['notices_note'] = str(e)
    try:
        extra['main_biz'] = {c: ds.em_main_business(c) for c in core_codes[:10]}
    except Exception as e:
        extra['main_biz'] = {}
        extra['main_biz_note'] = str(e)
    try:
        extra['abnormal'] = {c: ds.abnormal_window(c, date_str) for c in core_codes[:12]}
    except Exception as e:
        extra['abnormal'] = {}
        extra['abnormal_note'] = str(e)
    extra['name2code'] = name2code
    if extra['noon'].get('names'):
        codes = [name2code[n] for n in extra['noon']['names'] if n in name2code]
        rev = {v: k for k, v in name2code.items()}
        extra['noon_outcome'] = rx.quote_pct(list(dict.fromkeys(codes))[:25], date_str, rev)
    if extra['yday'].get('names'):
        codes = [name2code[n] for n in extra['yday']['names'] if n in name2code]
        extra['yday_outcome'] = rx.quote_pct(list(dict.fromkeys(codes))[:10], date_str, rev)
    # ===== 分工补齐（2026-12-19）：分时反转核查 / 巨潮互证 / 板块容量 / 资金流5日10日 =====
    # ① 分时反转核查（只核反转候选：炸板过，或首封≠末封中间开过板）
    try:
        rev, seen_r = [], set()
        for x in (coll.get('lb') or []) + (coll.get('lu') or []):
            c = str(x.get('code') or '')
            if not c or c in seen_r:
                continue
            try:
                ot = int(x.get('open_times') or 0)
            except Exception:
                ot = 0
            fs, ls = x.get('first_seal'), x.get('last_seal')
            opened = bool(ot) or (fs and ls and str(ls) > str(fs))
            if not opened:
                continue
            seen_r.add(c)
            rev.append({'code': c, 'name': x.get('name'), 'hybk': x.get('hybk'),
                        'lbc': int(x.get('lbc') or 1), 'open_times': ot})
        extra['trends'] = rx.trend_batch(rev[:40], date_str)
        _ok = [x for x in extra['trends'] if (x.get('trend') or {}).get('source') != '未核实']
        print('  分时反转核查: %d 只（取到 %d，源=%s）' % (
            len(extra['trends']), len(_ok),
            (_ok[0]['trend']['source'] if _ok else '未核实')))
    except Exception as e:
        extra['trends'] = []
        print('  [警告] 分时反转核查失败:', e)

    # ② 巨潮公告互证（龙头助攻公告补充；窗口＝复盘日 00:00~15:30）
    try:
        import overnight as ov
        codes_c = []
        for a in analyses[:6]:
            ld = a.get('leader') or {}
            if ld.get('code'):
                codes_c.append({'code': str(ld['code']), 'name': ld.get('name'), 'sector': a['concept']})
            for x in (a.get('low_assist') or [])[:3]:
                if x.get('code'):
                    codes_c.append({'code': str(x['code']), 'name': x.get('name'), 'sector': a['concept']})
        ded, seen_c = [], set()
        for x in codes_c:
            if x['code'] not in seen_c:
                seen_c.add(x['code'])
                ded.append(x)
        since = datetime.datetime.strptime(date_str + ' 00:00:00', '%Y-%m-%d %H:%M:%S')
        until = datetime.datetime.strptime(date_str + ' 15:30:00', '%Y-%m-%d %H:%M:%S')
        extra['cninfo'] = ov.fetch_cninfo_announcements(ded[:12], since, until) if ded else []
        print('  巨潮互证: %d 条（查 %d 只）' % (len(extra['cninfo']), len(ded[:12])))
    except Exception as e:
        extra['cninfo'] = []
        print('  [警告] 巨潮互证失败:', e)

    # ③ 板块容量（成交额/流通市值/家数，成分股加总口径）
    try:
        _names = []
        for a in analyses[:5]:
            for nm in (list((a.get('em_concept_market') or {}).keys())[:2] or [a['concept']]):
                if nm and nm not in _names:
                    _names.append(nm)
        extra['board_cap'] = ds.board_capacity(_names[:10], snap=_snap)
        print('  板块容量: %d 个板块（成分股加总）' % len(extra['board_cap']))
    except Exception as e:
        extra['board_cap'] = {}
        print('  [警告] 板块容量失败:', e)

    # ④ 资金流 5日/10日（数据中心逐日回补累加）
    try:
        extra['flow510'] = {}
        for kind in ('industry', 'concept'):
            m = ds.em_board_fund_flow_multi(kind, days=10, end_date=date_str)
            extra['flow510'][kind] = m
        _d = next(iter((extra['flow510'].get('industry') or {}).values()), {})
        print('  资金流5/10日: 行业%d 概念%d（用 %s）' % (
            len(extra['flow510'].get('industry') or {}), len(extra['flow510'].get('concept') or {}),
            (_d.get('date_list') or ['未核实'])[-1]))
    except Exception as e:
        extra['flow510'] = {}
        print('  [警告] 资金流5/10日失败:', e)

    # 板块成交额（东财板块列表，可能 503 → 写未核实）
    try:
        boards = ds.em_boards('concept')
        amt_map = {r['name']: r.get('amount') for r in boards if r.get('amount')}
        extra['board_amount'] = {a['concept']: amt_map.get(a['concept']) for a in analyses}
    except Exception:
        extra['board_amount'] = {}

    # 保存分析结果供报告模块用
    out = {
        'date': date_str, 'emotion': emotion,
        'analyses': analyses,
        'totals': {'涨停': coll['lu_tot'], '炸板': coll['lb_tot'], '跌停': coll['ld_tot']},
        'sectors': sectors, 'new_sectors': new_sectors, 'weak_sectors': weak_sectors,
        'breadth': breadth, 'extra': extra,
        'main_concepts': main_concepts,
        'errors': coll['errors'],
        'ths': dict({k: v for k, v in (coll.get('ths') or {}).items() if k != 'by_code'},
                    top_seal=sorted(
                        [{'name': v.get('name'), 'seal': v.get('seal'), 'cnt': v.get('cnt')}
                         for v in ((coll.get('ths') or {}).get('by_code') or {}).values()
                         if v.get('seal')],
                        key=lambda x: -(x['seal'] or 0))[:5]),
        'recent_days': days,
        'daily_errors': daily_errors,
        '_note': '逐日回溯数据来自东财历史涨停/炸板池 + 新浪日K，全部实时抓取，无预置名单。',
    }
    os.makedirs(PREP_DIR, exist_ok=True)
    fp = os.path.join(PREP_DIR, 'review_analysis_%s.json' % date_str)
    json.dump(out, open(fp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('[完成]', fp)

    # 用实时分析结果生成下一交易日竞价预备文件（替代旧 review.py 的种子股版本）
    prep = build_prep(date_str, coll, analyses, emotion)
    pp = os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % prep['for_date'])
    # 同属同一复盘日的重跑：保留已由 08:30 隔夜简报写入的 overnight_notes，不被重跑清空
    if os.path.exists(pp):
        try:
            old = json.load(open(pp, encoding='utf-8'))
            if old.get('based_on_review_date') == prep['based_on_review_date'] and old.get('overnight_notes'):
                prep['overnight_notes'] = old['overnight_notes']
                print('  [保留] 已有 overnight_notes %d 条' % len(old['overnight_notes']))
        except Exception:
            pass
    json.dump(prep, open(pp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    # 个股事实（换手/平台高）在 build_prep 里才算出来，这里回填并重写分析结果，供报告第二章直接用
    try:
        out['extra']['stock_facts'] = dict(_STOCK_FACTS)
        json.dump(out, open(fp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        print('  个股事实回填: %d 只（换手/平台高）' % len(_STOCK_FACTS))
    except Exception as e:
        print('  [警告] 个股事实回填失败:', e)
    print('[预备文件]', pp)
    print('  次日', prep['for_date'], '入选板块(%d):' % len(prep['groups']),
          [g['sector'] for g in prep['groups']])


if __name__ == '__main__':
    main()
