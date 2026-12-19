#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同花顺金融数据（fuyao.aicubes.cn）薄封装。

设计原则（重要）：
1. 只读、无副作用。任何失败一律返回 None，由调用方回落到新浪/腾讯/东财，
   不允许因为第三方不可用把主链路拖死。
2. 没配 key 不报错。has_key() 返回 False，所有取数函数直接返回 None，
   开源仓库别人 clone 下来没有 key 也能正常跑（自动走免费源）。
3. 业务成功必须 code == 0。该服务 HTTP 状态码恒为 200，错误信息在 body 里
   （2003 = 缺 key / 1001 = 参数错 / 1003 = 时间跨度超限）。
4. 超时短、重试少。竞价窗口以秒计，宁可快速失败切回腾讯，也不在这里硬等。

密钥来源（按优先级）：环境变量 HITHINK_FINANCE_API_KEY → 工程根 .env 文件。
.env 已在 .gitignore 中，不会进仓库。

用法：
    import common.ths_source as ths
    if ths.has_key():
        snap = ths.auction_snapshot(['300508.SZ'], stage='live')   # {thscode: {...}} 或 None

自检：
    python3 common/ths_source.py check
交易日判定（定时任务用，只输出一行 TODAY_IS_TRADING=1/0/UNKNOWN）：
    python3 common/ths_source.py trading-day [YYYYMMDD]
"""
import json
import os
import time
import datetime
import urllib.parse
import urllib.request

API_BASE = 'https://fuyao.aicubes.cn/api/a-share'
ENV_NAME = 'HITHINK_FINANCE_API_KEY'
TIMEOUT = 8          # 单请求超时（秒），竞价场景要短
RETRIES = 2          # 失败重试次数（总尝试 = RETRIES + 1）
CHUNK = 100          # auction/snapshot 单次上限 100 只

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


# ---------------- 密钥 ----------------

def _from_dotenv():
    p = os.path.join(ROOT, '.env')
    if not os.path.isfile(p):
        return None
    try:
        for line in open(p, encoding='utf-8'):
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            if k.strip() == ENV_NAME:
                return v.strip().strip('"\'')
    except Exception:
        return None
    return None


def api_key():
    """返回当前可用的 key，没有则 None。优先环境变量，其次 .env。"""
    return (os.environ.get(ENV_NAME) or _from_dotenv() or None)


def has_key():
    return bool(api_key())


# ---------------- 基础调用 ----------------

def _call(path, **params):
    """GET 请求，成功返回 data 字典，任何失败返回 None。"""
    key = api_key()
    if not key:
        return None
    url = API_BASE + path
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        url += '?' + urllib.parse.urlencode(clean)
    last = None
    for i in range(RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={'X-api-key': key,
                                                       'User-Agent': 'jingjia-system/1.0'})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                body = json.loads(resp.read())
            if body.get('code') == 0:
                return body.get('data')
            last = 'body_code=%s msg=%s' % (body.get('code'), body.get('message'))
            # 参数类错误重试无意义，直接退出
            if body.get('code') in (1001, 1003, 2003, 3001, 3004):
                break
        except Exception as e:
            last = '%s: %s' % (type(e).__name__, e)
        if i < RETRIES:
            time.sleep(0.3 * (i + 1))
    if last:
        _LAST_ERROR['msg'] = last
    return None


_LAST_ERROR = {'msg': ''}


def last_error():
    """最近一次失败原因，供日志/自检展示；成功后不清空。"""
    return _LAST_ERROR.get('msg') or ''


# ---------------- 代码转换 ----------------

def to_ths_code(code):
    """'300508' / '300508.SZ' / 'sz300508' -> '300508.SZ'；无法判断返回 ''。"""
    if not code:
        return ''
    s = str(code).strip().upper()
    if '.' in s:
        base, suf = s.split('.', 1)
        suf = suf if suf in ('SH', 'SZ', 'BJ') else ''
        if suf:
            return base + '.' + suf
        s = base
    s = s.lower()
    m = None
    if s[:2] in ('sh', 'sz', 'bj'):
        pref, s = s[:2], s[2:]
        m = {'sh': '.SH', 'sz': '.SZ', 'bj': '.BJ'}[pref]
        s = ''.join(ch for ch in s if ch.isdigit())
        return s + m if s else ''
    s = ''.join(ch for ch in s if ch.isdigit())
    if len(s) != 6:
        return ''
    if s[0] in ('6', '5', '9'):
        return s + '.SH'
    if s[0] in ('0', '1', '2', '3'):
        return s + '.SZ'
    if s[0] in ('4', '8'):
        return s + '.BJ'
    return ''


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# ---------------- 竞价 ----------------

def auction_snapshot(codes, stage='live'):
    """集合竞价快照。

    codes: 代码列表（'300508' 或 '300508.SZ' 均可）
    stage: 'live' 实时阶段 / 'final' 终态（默认 live）
    返回 {thscode: {auction_price, auction_pct, auction_volume, auction_amount,
            auction_unmatched, auction_volume_ratio, auction_turnover_pct,
            pre_close_price, open_price, last_price, ...}}；失败返回 None
    """
    ths = [to_ths_code(c) for c in codes]
    ths = [c for c in ths if c]
    if not ths:
        return None
    out = {}
    got = False
    for batch in _chunks(ths, CHUNK):
        d = _call('/auction/snapshot', thscodes=','.join(batch), stage=stage)
        if d is None:
            continue
        got = True
        for x in (d.get('item') or []):
            if x.get('thscode'):
                x['_phase'] = d.get('auction_phase')
                x['_status'] = d.get('data_status')
                out[x['thscode']] = x
    return out if got else None


def auction_benchmark(date_str=None):
    """短线风向标竞价基准（带「高开/放量」等标签）。失败返回 None。"""
    d = _call('/auction/short-term-benchmark', date=date_str)
    return (d.get('item') if isinstance(d, dict) else None)


# ---------------- 交易日历 ----------------

def trading_days():
    """近一年交易日序列（固定窗口 [今日-1年, 今日]）。返回 ['YYYYMMDD', ...]；失败 None。"""
    d = _call('/calendar/trading-days')
    if not isinstance(d, dict):
        return None
    days = [x.get('date') for x in (d.get('item') or []) if x.get('date')]
    return days or None


def is_trading_day(date_str=None):
    """True/False/None(无法判定)。date_str 用 'YYYYMMDD'，默认今天（Asia/Shanghai）。
    注意接口窗口到今天为止，所以只能判定"今天及过去一年"，查未来日期会返回 False。"""
    days = trading_days()
    if not days:
        return None
    if not date_str:
        date_str = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d')
    return date_str in days


# ---------------- 行情 ----------------

def price_snapshot(codes):
    """行情快照（无中文名）。返回 {thscode: {...}}；失败 None。"""
    ths = [to_ths_code(c) for c in codes]
    ths = [c for c in ths if c]
    if not ths:
        return None
    out = {}
    got = False
    for batch in _chunks(ths, CHUNK):
        d = _call('/prices/snapshot', thscodes=','.join(batch))
        if d is None:
            continue
        got = True
        for x in (d.get('item') or []):
            out[x['thscode']] = x
    return out if got else None


def daily_kline(code, start_date, end_date, adjust='none'):
    """单只日 K（该接口一次只接受一个代码）。

    start_date/end_date: 'YYYY-MM-DD'
    adjust: 'none' 不复权 / 'forward' 前复权 / 'backward' 后复权
    返回升序 bar 列表 [{date, open, close, high, low, volume(股), turnover}, ...]；失败 None
    """
    ths = to_ths_code(code)
    if not ths:
        return None
    tz = datetime.timezone(datetime.timedelta(hours=8))
    s = int(datetime.datetime.strptime(start_date, '%Y-%m-%d').replace(tzinfo=tz).timestamp() * 1000)
    e = int(datetime.datetime.strptime(end_date, '%Y-%m-%d').replace(tzinfo=tz).timestamp() * 1000)
    d = _call('/prices/historical', thscode=ths, interval='1d', start=s, end=e, adjust=adjust)
    if d is None:
        return None
    bars = []
    for b in (d.get('item') or []):
        dt = datetime.datetime.fromtimestamp(b['date_ms'] / 1000, tz)
        bars.append({
            'date': dt.strftime('%Y-%m-%d'),
            'open': b.get('open_price'), 'high': b.get('high_price'),
            'low': b.get('low_price'), 'close': b.get('close_price'),
            'volume': b.get('volume'), 'turnover': b.get('turnover'),
        })
    bars.sort(key=lambda x: x['date'])
    return bars


def adjustment_factors(code):
    """除权除息明细（股息/送股/除权日）。失败 None。"""
    ths = to_ths_code(code)
    if not ths:
        return None
    d = _call('/corporate-actions/adjustment-factors', thscode=ths)
    return (d.get('item') if isinstance(d, dict) else None)


# ---------------- 特色数据 ----------------

_POOL = {
    'up': '/special-data/limit-up-pool',
    'down': '/special-data/limit-down-pool',
    'break': '/special-data/limit-break-pool',
}


def _is_st(x):
    """ST 判定。涨停池有 is_st 字段；跌停/炸板池没有，只能看名称前缀。"""
    if x.get('is_st') is True:
        return True
    name = (x.get('name') or '').upper().replace('*', '').strip()
    return name.startswith('ST')


def date_ms(date_str):
    """'YYYY-MM-DD'/'YYYYMMDD' → 该日 Asia/Shanghai 00:00:00 的毫秒时间戳（接口要 date_ms）。"""
    if not date_str:
        return None
    d = str(date_str).replace('-', '')
    try:
        dt = datetime.datetime.strptime(d, '%Y%m%d').replace(
            tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def limit_pool(kind='up', include_st=False, date_str=None, size=200):
    """涨跌停/炸板池。

    kind: 'up' 涨停 / 'down' 跌停 / 'break' 炸板
    include_st: 默认 False，剔除 ST（与东财池口径对齐，避免复盘家数对不上）。
                实测跌停池接口不返回 is_st 字段，故按名称前缀兜底判断。
    返回 list；失败 None
    """
    path = _POOL.get(kind)
    if not path:
        return None
    # 必须显式给 date_ms，否则接口回退到"服务端当前自然日"，回补历史日会拿到空池
    items, page = [], 1
    while True:
        d = _call(path, date_ms=date_ms(date_str), page=page, size=size)
        if d is None:
            return None if page == 1 else items
        items.extend(d.get('item') or [])
        pg = d.get('pagination') or {}
        if page >= int(pg.get('pages') or 1):
            break
        page += 1
    if not include_st:
        items = [x for x in items if not _is_st(x)]
    return items


def limit_up_ladder():
    """连板天梯（含 two_board 等分层、seal_nextday、sign_level）。失败 None。"""
    d = _call('/special-data/limit-up-ladder')
    return (d.get('item') if isinstance(d, dict) else None)


# ---------------- 自检 ----------------

def _check():
    print('key 来源: %s' % ('已配置' if has_key() else '未配置（将自动回落免费源）'))
    if not has_key():
        return 0
    now = datetime.datetime.now()
    d0 = (now - datetime.timedelta(days=10)).strftime('%Y-%m-%d')
    d1 = now.strftime('%Y-%m-%d')
    tests = [
        ('行情快照', lambda: price_snapshot(['600519.SH'])),
        ('竞价快照', lambda: auction_snapshot(['600519.SH'], stage='final')),
        ('竞价基准', lambda: auction_benchmark()),
        ('涨停池', lambda: limit_pool('up')),
        ('炸板池', lambda: limit_pool('break')),
        ('跌停池', lambda: limit_pool('down')),
        ('连板天梯', lambda: limit_up_ladder()),
        ('日K', lambda: daily_kline('600519.SH', d0, d1)),
        ('复权因子', lambda: adjustment_factors('600519.SH')),
    ]
    ok = 0
    for name, fn in tests:
        t0 = time.perf_counter()
        try:
            r = fn()
            n = len(r) if hasattr(r, '__len__') else 0
            ms = (time.perf_counter() - t0) * 1000
            flag = 'OK ' if r else '空 '
            print('  %s %-6s %5.0f ms  %d 条' % (flag, name, ms, n))
            ok += 1 if r else 0
        except Exception as e:
            print('  ERR %-6s %s: %s' % (name, type(e).__name__, e))
    print('\n%d/%d 项通过' % (ok, len(tests)))
    if _LAST_ERROR['msg']:
        print('最近错误:', _LAST_ERROR['msg'])
    return 0 if ok == len(tests) else 1


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'check':
        sys.exit(_check())
    if len(sys.argv) > 1 and sys.argv[1] in ('trading-day', 'trading_day'):
        # 给定时任务用的极简判定入口：只输出一行，毫秒级返回，失败不拖时间。
        d = sys.argv[2] if len(sys.argv) > 2 else None
        r = is_trading_day(d)
        print('TODAY_IS_TRADING=%s' % ('UNKNOWN' if r is None else ('1' if r else '0')))
        sys.exit(0)
    print(__doc__)
