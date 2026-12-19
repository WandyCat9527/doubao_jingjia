# -*- coding: utf-8 -*-
"""收盘复盘补充取数（十四章口径）：量能、龙虎榜、新高、午间待确认、昨日备选。

只提供"取到什么写什么"，取不到返回空/None，由报告层统一写「未核实」，绝不补 0。
全部为只读抓取，不落盘覆盖任何历史报告。
"""
import datetime
import glob
import json
import os
from common import sandbox
import re

from common import datasource as ds

HERE = os.path.dirname(os.path.abspath(__file__))
HIST_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'history'))
REPORT_DIR = os.path.join(HERE, 'data', 'reports')

IDX = {'上证指数': 'sh000001', '深证成指': 'sz399001'}


def _hist_path():
    os.makedirs(HIST_DIR, exist_ok=True)
    return os.path.join(HIST_DIR, 'market_amount.jsonl')


def market_amount():
    """沪深两市成交额（元→亿元）。主源腾讯指数快照字段37（东财指数成交额在 push2，本机 503），
    失败回落新浪指数行情。历史值来自 data/history/market_amount.jsonl。"""
    _ia = ds.index_amount()
    if _ia and _ia.get('total'):
        return {'ok': True, 'yi': round(_ia['total'] / 1e8, 1),
                'sh_yi': round(_ia['sh'] / 1e8, 1), 'sz_yi': round(_ia['sz'] / 1e8, 1),
                'source': _ia['source']}
    q = ds.sina_quotes(list(IDX.values()))
    total = 0.0
    got = False
    for code in IDX.values():
        v = q.get(ds.to_market_code(code)) if isinstance(q, dict) else None
        if isinstance(v, dict) and v.get('amount'):
            total += v['amount']
            got = True
    if not got:
        return {'ok': False}
    return {'ok': True, 'yi': round(total / 1e8, 1)}


def amount_prev(date_str):
    """读历史文件，返回 (前一交易日, 成交额亿)。没有记录返回 (None, None)。"""
    p = _hist_path()
    if not os.path.exists(p):
        return None, None
    last = None
    try:
        for line in open(p, encoding='utf-8'):
            r = json.loads(line)
            if r.get('date') == date_str:
                continue
            if r.get('date') and r['date'] < date_str and r.get('yi'):
                last = r
    except Exception:
        return None, None
    return (last['date'], last['yi']) if last else (None, None)


def amount_record(date_str, yi):
    """把当日成交额存入历史文件（同日去重，只保留一条）。"""
    if not yi:
        return
    p = _hist_path()
    rows = []
    if os.path.exists(p):
        try:
            rows = [json.loads(x) for x in open(p, encoding='utf-8') if x.strip()]
        except Exception:
            rows = []
    rows = [r for r in rows if r.get('date') != date_str]
    rows.append({'date': date_str, 'yi': yi})
    rows.sort(key=lambda r: r['date'])
    with open(p, 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')


def new_high(codes, date_str, max_n=20):
    """趋势新高候选：用新浪日K（260根≈52周）判断当日收盘是否创52周新高。

    候选样本，不是全市场家数；取不到该只就跳过，不推断。
    """
    out = []
    for code in codes[:max_n]:
        bars = ds.sina_kline(code, 260)
        if not isinstance(bars, list) or len(bars) < 60:
            continue
        i = next((k for k, x in enumerate(bars) if x['date'] == date_str), None)
        if i is None:
            continue
        win = bars[max(0, i - 249):i + 1]
        hi = max(x['high'] for x in win)
        cur = bars[i]['close']
        if hi <= 0:
            continue
        out.append({'code': code, 'close': cur, 'high52': hi,
                    'is_new': cur >= hi * 0.999, 'bars': len(win)})
    return out


def _read_report(path):
    try:
        return open(path, encoding='utf-8').read()
    except Exception:
        return ''


def noon_items(date_str):
    """解析当日中午复盘 md，取出「三、形态」候选与「七、重点关注排序」个股名。"""
    dt = datetime.datetime.strptime(date_str, '%Y-%m-%d')
    p = os.path.join(REPORT_DIR, '%d月%d日中午复盘.md' % (dt.month, dt.day))
    txt = _read_report(p)
    if not txt:
        return {'ok': False, 'path': p}
    names, sec = set(), ''
    for line in txt.splitlines():
        t = line.strip()
        if t.startswith('三、形态'):
            sec = 'form'
            continue
        if re.match(r'^[四五六七]、', t):
            sec = 'focus' if t.startswith('七、') else ''
            continue
        if sec in ('form', 'focus'):
            names.update(re.findall(r'\*\*(.+?)\*\*', t))
    dt_noon = txt.splitlines()[0] if txt else ''
    return {'ok': True, 'names': sorted(names), 'first': dt_noon, 'path': p}


def yday_picks(date_str):
    """解析上一交易日竞价结论报告的「三、竞价备选排序」，取备选个股名。"""
    from review_engine import prev_trade_day
    prev = prev_trade_day(date_str)
    exact = sorted(glob.glob(os.path.join(REPORT_DIR, '%s竞价结论*.md' % prev)))
    if exact:
        path = exact[-1]
    else:
        cands = sorted(glob.glob(os.path.join(REPORT_DIR, '*竞价结论*.md')))
        prevs = [p for p in cands
                 if os.path.getmtime(p) < datetime.datetime.strptime(date_str, '%Y-%m-%d').timestamp()]
        if not prevs:
            return {'ok': False}
        path = prevs[-1]
    txt = _read_report(path)
    if '竞价备选排序' not in txt:
        return {'ok': False, 'path': path}
    sec = txt.split('竞价备选排序', 1)[1]
    sec = re.split(r'\n## ', sec)[0]
    picks = [m.group(2) for m in re.finditer(r'第([1-3])备选[：:]\s*\*\*(.+?)\*\*', sec)]
    if not picks:
        picks = [m.group(2) for m in re.finditer(
            r'备选\s*[1-3１-３]\s*[：:]\s*\*\*(.+?)\*\*', sec)]
    none_flag = ('无符合条件的备选' in sec) or ('不足3个不凑数' in sec)
    if not picks:
        picks = []
    return {'ok': True, 'names': picks, 'none': none_flag, 'path': path}


def quote_pct(codes, date_str=None, names=None):
    """涨跌幅。当日用新浪实时（收盘后即收盘口径）；历史日用日K该日收盘对前收。"""
    out = {}
    today = datetime.datetime.now().strftime('%Y-%m-%d')
    if date_str and date_str != today:
        for c in codes:
            bars = ds.sina_kline(ds.to_market_code(c), 20)
            if not isinstance(bars, list):
                continue
            i = next((k for k, x in enumerate(bars) if x['date'] == date_str), None)
            if i is None or i < 1:
                continue
            prev = bars[i - 1]['close']
            out[c] = {'name': (names or {}).get(c, c),
                      'pct': round((bars[i]['close'] / prev - 1) * 100, 2) if prev else None,
                      'price': bars[i]['close']}
        return out
    q = ds.sina_quotes(codes)
    if isinstance(q, dict):
        for c in codes:
            v = q.get(ds.to_market_code(c))
            if isinstance(v, dict):
                pr, pc = v.get('price'), v.get('prev_close')
                p = v.get('change_pct')
                if p is None and pr and pc:
                    p = round((pr / pc - 1) * 100, 2)
                out[c] = {'name': v.get('name'), 'pct': p, 'price': pr}
    return out


def trend_facts(code, date_str=None):
    """收盘分时反转核查（东财分时→腾讯分时→新浪分时，全天口径）。

    给出：振幅%、全天最高/最低与低点时间、均价、收盘价站上均价的时间占比。
    收盘复盘不需要 11:30 截断，全部时点都算。取不到返回 {'source': '未核实', ...}。
    """
    from common import datasource as ds
    bars = ds.em_trends(code, date_str)
    src = '东财分时'
    if not bars:
        bars = ds.tx_minline(code, date_str)
        src = '腾讯分时（东财不可达，备用主路径）'
    if not bars:
        bars = ds.sina_minline(code)
        src = '新浪分时（东财/腾讯均不可达；官方均价）'
    if not bars:
        return {'source': '未核实', 'note': '三个分时源均未取到'}
    prices = [b['price'] for b in bars if b.get('price')]
    if not prices:
        return {'source': '未核实', 'note': '分时无有效价格'}
    hi, lo = max(prices), min(prices)
    lo_t = next((b['time'] for b in bars if b.get('price') == lo), '')
    avgs = [b['avg'] for b in bars if b.get('avg')]
    above = sum(1 for b in bars if b.get('avg') and b.get('price') and b['price'] >= b['avg'])
    tot = sum(1 for b in bars if b.get('avg'))
    return {'source': src,
            '振幅%': round((hi / lo - 1) * 100, 2) if lo else None,
            '最高': hi, '最低': lo, '低点时间': str(lo_t)[:5],
            '均价': round(sum(avgs) / len(avgs), 2) if avgs else None,
            '收盘价在均价上方占比%': round(above / tot * 100, 1) if tot else None,
            '点数': len(bars)}


def trend_batch(rows, date_str, workers=8):
    """并发跑分时反转核查。rows=[{'code','name'}]，返回 [{...,'trend': {...}}]。"""
    import concurrent.futures
    out = []
    if not rows:
        return out
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(trend_facts, r['code'], date_str): r for r in rows}
        for f, r in futs.items():
            try:
                t = f.result()
            except Exception as e:
                t = {'source': '未核实', 'note': str(e)}
            out.append(dict(r, trend=t))
    return out
