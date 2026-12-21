# -*- coding: utf-8 -*-
"""
统一数据源模块 —— A股竞价系统
封装四类数据源，全部为正式口径（同花顺Financial-API仅并行实测，不进正式结论）：
  1. 新浪批量行情  hq.sinajs.cn        指数/个股开盘价、昨收、买一卖一、成交额
  2. 腾讯批量行情  qt.gtimg.cn         竞价指示价、匹配量（新浪回退）
  3. 腾讯历史K线   web.ifzq.gtimg.cn   5日涨幅、天量、连板历史
  4. 东方财富池    push2ex.eastmoney.com 涨停/炸板/跌停池（封板时间/连板数/行业）

设计原则：
  - 全部走 HTTP，带 GBK→UTF-8 转码与浏览器头
  - 每个接口带重试（退避），失败返回空结构并记录 error，绝不编造数据
  - 代码格式统一：内部用 thscode 风格 600519.SH / 000001.SZ；接口按需转换
"""
import os
import re
import json
import datetime
import time
import urllib.request
import urllib.parse

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
SINA_REFERER = "https://finance.sina.com.cn"

# ============ 代码工具 ============

# 指数代码白名单：这些代码带前缀时必须保留前缀（000001=上证指数，非平安银行）
_INDEX_CODES = {
    ('sh', '000001'), ('sz', '399001'), ('sz', '399006'),
    ('sz', '399005'), ('sh', '000300'), ('sh', '000688'),
    ('sh', '000016'), ('sh', '000905'), ('sz', '399300'),
}

def to_market_code(code):
    """'600519.SH' / '600519' / 'sz000001' -> 'sh600519'/'sz000001'/'bj8xxxxx'
    指数（sh000001/sz399001/sz399006等）保留其原始前缀。"""
    s = str(code).strip().lower()
    prefix = None
    m = re.match(r'^(sh|sz|bj)', s)
    if m:
        prefix = m.group(1)
    c = re.sub(r'\.(sh|sz|bj)$', '', s)
    c = re.sub(r'^(sh|sz|bj)', '', c)
    c = re.sub(r'\D', '', c)
    if not c:
        return ''
    # 指数：以明确前缀或已知指数代码识别，保留前缀
    if (prefix, c) in _INDEX_CODES:
        return prefix + c
    if prefix:
        return prefix + c
    if c.startswith(('60', '68', '9', '5')):
        return 'sh' + c
    if c.startswith(('00', '30', '20', '1')):
        return 'sz' + c
    if c.startswith(('8', '4')):
        return 'bj' + c
    return 'sh' + c

def to_thscode(code):
    """'600519' / 'sh600519' -> '600519.SH'"""
    mc = to_market_code(code)
    if not mc:
        return ''
    p, num = mc[:2], mc[2:]
    return '%s.%s' % (num, p.upper())

def is_index(code):
    c = re.sub(r'\D', '', str(code))
    return c in ('000001', '399001', '399006', '399005', '000300', '000688')

# ============ HTTP 基础 ============

_SINA_DEAD_UNTIL = 0.0
_SINA_DEAD_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'data', 'cache', 'sina_dead.json')


def _sina_alive():
    """新浪 hq 是否可用：进程内标记 + 磁盘标记（跨进程，避免每档采样都空等 18 秒）。"""
    if time.time() < _SINA_DEAD_UNTIL:
        return False
    try:
        d = json.load(open(_SINA_DEAD_FILE, encoding='utf-8'))
        if time.time() - float(d.get('ts') or 0) < float(d.get('ttl') or 900):
            return False
    except Exception:
        pass
    return True


def _mark_sina_dead(sec=900):
    global _SINA_DEAD_UNTIL
    _SINA_DEAD_UNTIL = time.time() + sec
    try:
        os.makedirs(os.path.dirname(_SINA_DEAD_FILE), exist_ok=True)
        json.dump({'ts': time.time(), 'ttl': sec}, open(_SINA_DEAD_FILE, 'w'))
    except Exception:
        pass


def _http_get(url, headers=None, encoding='utf-8', retries=3, timeout=15):
    hdr = {'User-Agent': UA}
    if headers:
        hdr.update(headers)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                return raw.decode('gb18030', errors='replace')
        except Exception as e:
            last = e
            time.sleep(0.4 * (i + 1))
    return {'_error': str(last)}

# ============ 1. 新浪批量行情 ============

def sina_quotes(codes, timeout=None, retries=None):
    """
    新浪批量行情。codes: 代码列表（支持指数与个股）。
    返回 {market_code: {...}}，字段：
      name, open, prev_close, price, high, low, bid1, ask1,
      volume, amount, date, time
    个股 volume=股, 指数 volume=手；amount=元。

    timeout/retries: 竞价窗口用（默认沿用 _http_get 的 15 秒 / 3 次）。
      新浪被限频时单次要挂 5 秒才返回 403，3 次重试就是 18 秒，
      竞价 09:24:30 档离硬截止只剩 30 秒，传 timeout=2.5, retries=1 可把最坏压到 3 秒内。
    """
    if isinstance(codes, str):
        codes = [codes]
    mcodes = [to_market_code(c) for c in codes]
    mcodes = [c for c in mcodes if c]
    # 熔断：本机新浪 hq 接口被 403 拦截（每次空等 5 秒），进程内一次失败后直接走腾讯兜底
    if not _sina_alive():
        _fb = _fallback()
        return _fb.tencent_quotes_as_sina(mcodes) if _fb else {}
    kw = {}
    if timeout is not None:
        kw['timeout'] = timeout
    if retries is not None:
        kw['retries'] = retries
    result = {}
    # 分批，避免 URL 过长
    for i in range(0, len(mcodes), 60):
        batch = mcodes[i:i + 60]
        url = 'https://hq.sinajs.cn/list=' + ','.join(batch)
        txt = _http_get(url, headers={'Referer': SINA_REFERER}, encoding='gb18030', **kw)
        if isinstance(txt, dict):
            result['_error'] = txt.get('_error')
            continue
        for line in txt.split('\n'):
            m = re.match(r'var hq_str_(\w+)="(.*)";', line.strip())
            if not m:
                continue
            mc, vals = m.group(1), m.group(2).split(',')
            if len(vals) < 6:
                continue
            try:
                result[mc] = {
                    'name': vals[0],
                    'open': float(vals[1]) if vals[1] else 0.0,
                    'prev_close': float(vals[2]) if vals[2] else 0.0,
                    'price': float(vals[3]) if vals[3] else 0.0,
                    'high': float(vals[4]) if vals[4] else 0.0,
                    'low': float(vals[5]) if vals[5] else 0.0,
                    'bid1': float(vals[6]) if len(vals) > 6 and vals[6] else 0.0,
                    'ask1': float(vals[7]) if len(vals) > 7 and vals[7] else 0.0,
                    'volume': float(vals[8]) if len(vals) > 8 and vals[8] else 0.0,
                    'amount': float(vals[9]) if len(vals) > 9 and vals[9] else 0.0,
                    'date': vals[30] if len(vals) > 30 else '',
                    'time': vals[31] if len(vals) > 31 else '',
                }
            except (ValueError, IndexError):
                continue
    # 兜底：新浪 hq.sinajs.cn 在本机网络被 403 拦截时，改用腾讯详细行情映射（字段口径一致）
    if not result or '_error' in result:
        _fb = _fallback()
        if _fb:
            fb = _fb.tencent_quotes_as_sina(mcodes)
            if fb:
                result.pop('_error', None)
                result.update(fb)
                _mark_sina_dead()
    return result


def _fallback():
    """延迟导入兜底数据源（避免循环导入）。"""
    try:
        from common import sina_fallback as fb
        return fb
    except ImportError:
        try:
            import sina_fallback as fb
            return fb
        except ImportError:
            return None


# ============ 2. 腾讯批量行情 ============

def tencent_quotes(codes):
    """
    腾讯批量行情（竞价指示价/匹配量，新浪回退）。
    返回 {market_code: {...}}，字段：
      name, code, price, prev_close, open, volume(手), time,
      change, change_pct, high, low, amount(万)
    """
    if isinstance(codes, str):
        codes = [codes]
    mcodes = [to_market_code(c) for c in codes]
    mcodes = [c for c in mcodes if c]
    result = {}
    for i in range(0, len(mcodes), 60):
        batch = mcodes[i:i + 60]
        url = 'https://qt.gtimg.cn/q=' + ','.join(batch)
        txt = _http_get(url, encoding='gb18030')
        if isinstance(txt, dict):
            result['_error'] = txt.get('_error')
            continue
        for line in txt.split('\n'):
            m = re.match(r'v_(\w+)="(.*)";?', line.strip())
            if not m:
                continue
            mc, vals = m.group(1), m.group(2).split('~')
            if len(vals) < 34:
                continue
            try:
                result[mc] = {
                    'name': vals[1],
                    'code': vals[2],
                    'price': float(vals[3]) if vals[3] else 0.0,
                    'prev_close': float(vals[4]) if vals[4] else 0.0,
                    'open': float(vals[5]) if vals[5] else 0.0,
                    'volume': float(vals[6]) if vals[6] else 0.0,
                    'time': vals[30] if len(vals) > 30 else '',
                    'change': float(vals[31]) if len(vals) > 31 and vals[31] else 0.0,
                    'change_pct': float(vals[32]) if len(vals) > 32 and vals[32] else 0.0,
                    'high': float(vals[33]) if len(vals) > 33 and vals[33] else 0.0,
                    'low': float(vals[34]) if len(vals) > 34 and vals[34] else 0.0,
                }
            except (ValueError, IndexError):
                continue
    return result

# ============ 3. 腾讯历史K线 ============

def tencent_kline(code, count=40):
    """
    腾讯日K线（不复权，取原始收盘算涨幅口径与样例一致）。
    返回 bar 列表：[{date, open, close, high, low, volume(手)}, ...] 升序。
    """
    mc = to_market_code(code)
    url = 'https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=%s,day,,,%d' % (mc, count)
    txt = _http_get(url, encoding='utf-8')
    if isinstance(txt, dict):
        return {'_error': txt.get('_error')}
    try:
        j = json.loads(txt)
        rows = j['data'][mc]['day']
        bars = []
        for r in rows:
            bars.append({
                'date': r[0], 'open': float(r[1]), 'close': float(r[2]),
                'high': float(r[3]), 'low': float(r[4]), 'volume': float(r[5])
            })
        return bars
    except Exception as e:
        return {'_error': str(e)}

_KLINE_CACHE = {}


def is_trade_day(date_str):
    """当日是否交易日（周末/节假日判 False）。

    做法：取上证指数最近几根日K，最后一根的 date 等于 date_str 才算交易日。
    为什么需要：定时任务 `* * 1-5` 只挡周末，挡不了春节/国庆等休市日；
    非交易日跑收盘复盘会拿不到三池、还可能把旧数据写进当日文件。
    """
    try:
        bars = sina_kline('sh000001', datalen=5, use_cache=False) or []
    except Exception:
        return None   # 取不到不下结论（返回 None 表示未核实，调用方自行决定）
    if not bars:
        return None
    last = str(bars[-1].get('date') or '')[:10]
    return last == str(date_str)[:10]


def sina_kline(code, datalen=40, use_cache=True):
    """
    新浪日K（规格文档指定源，不复权）。
    返回 bar 列表：[{date, open, close, high, low, volume(股)}, ...] 升序。
    已验证：华新精科 sh603370 12-15收盘36.58 / 5交易日前(12-8)收22.71 = +61.07%，与样例吻合。
    use_cache=True 时同一进程内相同(code,datalen)只拉一次，避免复盘重复请求；竞价实时行情走 sina_quotes 不受影响。
    """
    mc = to_market_code(code)
    ck = (mc, datalen)
    if use_cache and ck in _KLINE_CACHE:
        return _KLINE_CACHE[ck]
    url = ('https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/'
           'CN_MarketDataService.getKLineData?symbol=' + mc +
           '&scale=240&ma=no&datalen=' + str(datalen))
    try:
        req = urllib.request.Request(url, headers={
            'Referer': 'https://finance.sina.com.cn', 'User-Agent': 'Mozilla/5.0'})
        txt = urllib.request.urlopen(req, timeout=20).read().decode('utf-8', 'ignore')
        m = re.search(r'\((.*)\)', txt, re.S)
        if not m:
            return {'_error': '新浪K线返回格式异常'}
        rows = json.loads(m.group(1))
        bars = []
        for r in rows:
            bars.append({
                'date': r['day'], 'open': float(r['open']), 'close': float(r['close']),
                'high': float(r['high']), 'low': float(r['low']),
                'volume': float(r['volume']) / 100.0,  # 股 → 手，与腾讯K线量纲一致
            })
        if use_cache:
            _KLINE_CACHE[ck] = bars
        return bars
    except Exception as e:
        return {'_error': str(e)}


def calc_5day_pct(bars, asof_date=None):
    """5日涨幅 = 当日收盘 / 5个交易日前收盘 - 1（样例口径，已验证61.07%吻合）。"""
    if not isinstance(bars, list) or len(bars) < 6:
        return None
    if asof_date:
        idx = next((i for i, b in enumerate(bars) if b['date'] == asof_date), None)
        if idx is None or idx < 5:
            return None
    else:
        idx = len(bars) - 1
    cur = bars[idx]['close']
    prev = bars[idx - 5]['close']
    return round((cur / prev - 1) * 100, 2) if prev else None

def is_tianliang(bars, asof_date=None, ratio=1.5):
    """天量判定：当日量 >= 前5日均量 * ratio。"""
    if not isinstance(bars, list) or len(bars) < 6:
        return False, None
    idx = next((i for i, b in enumerate(bars) if b['date'] == asof_date), len(bars) - 1) if asof_date else len(bars) - 1
    if idx < 5:
        return False, None
    vol = bars[idx]['volume']
    avg5 = sum(b['volume'] for b in bars[idx - 5:idx]) / 5
    r = (vol / avg5) if avg5 else 0
    return (r >= ratio), round(r, 2)

# ============ 3.5 全市场快照（竞价端"复盘外"异动扫描） ============

_SINA_HS_A = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
              'Market_Center.getHQNodeData?page=%d&num=%d&sort=changepercent&asc=0&node=hs_a')

def _hs_a_page(p, pagesize):
    """抓一页新浪 hs_a 快照（含一次重试）。"""
    url = _SINA_HS_A % (p, pagesize)
    last = None
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={
                'Referer': SINA_REFERER, 'User-Agent': UA})
            txt = urllib.request.urlopen(req, timeout=15).read().decode('gb18030', 'ignore')
            return json.loads(txt) if txt.strip().startswith('[') else []
        except Exception as e:
            last = e
    raise last


def em_index_breadth(date_str=None):
    """东财口径市场宽度。

    一级：东财**指数涨跌平家数字段**（push2 ulist.np：上证 1.000001 / 深证 0.399001 的 f104/f105/f106）。
          本机 push2 被网关拦（503）时自动降级。
    二级：东财**涨跌分布接口**（push2ex getTopicZDFenBu，dpt=wz.ztzt），返回全市场 24 档家数
          （档 11=涨停、档 -11=跌停），可传 date=YYYYMMDD 回补历史日。此时只有两市合计，
          沪/深分市场家数记 None（指数家数字段取不到）。

    返回 dict：{'up','down','flat','total','up_ratio','buckets','limit_up','limit_down',
               'by_market','source','note'}；两者都取不到返回 None。
    """
    # ── 一级：指数家数字段（按指数，可给沪/深分市场）
    url = ('https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&invt=2&secids=1.000001,0.399001'
           '&fields=f12,f14,f104,f105,f106')
    by_market, up = {}, 0
    try:
        raw = _http_get(url, headers={'Referer': 'https://quote.eastmoney.com/'}, retries=1, timeout=8)
        if not isinstance(raw, dict):
            diff = ((json.loads(raw) or {}).get('data') or {}).get('diff') or []
            for d in diff:
                code_ = str(d.get('f12') or '')
                u_, d_, f_ = d.get('f104'), d.get('f105'), d.get('f106')
                if not u_ and not d_:
                    continue
                key = '上证' if code_ in ('000001', '1.000001') else ('深证' if code_ == '399001' else code_)
                by_market[key] = {'up': int(u_ or 0), 'down': int(d_ or 0), 'flat': int(f_ or 0),
                                  'name': d.get('f14')}
    except Exception:
        by_market = {}
    if by_market:
        up = sum(v['up'] for v in by_market.values())
        down = sum(v['down'] for v in by_market.values())
        flat = sum(v['flat'] for v in by_market.values())
        total = up + down + flat
        return {'up': up, 'down': down, 'flat': flat, 'total': total,
                'up_ratio': round(up / total * 100, 1) if total else None,
                'buckets': None, 'limit_up': None, 'limit_down': None,
                'by_market': by_market, 'source': 'eastmoney_index_f104f105f106',
                'note': '东财指数家数字段（上证/深证分市场）'}

    # ── 二级：涨跌分布（东财 push2ex，全市场合计，可回补历史日）
    q = 'https://push2ex.eastmoney.com/getTopicZDFenBu?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt'
    if date_str:
        q += '&date=%s' % date_str.replace('-', '')
    try:
        raw = _http_get(q, headers={'Referer': 'https://quote.eastmoney.com/'}, retries=2, timeout=10)
        if isinstance(raw, dict):
            return None
        d = (json.loads(raw) or {}).get('data') or {}
        fenbu = d.get('fenbu') or []
        buckets = {}
        for item in fenbu:
            for k, v in item.items():
                try:
                    buckets[int(k)] = int(v)
                except Exception:
                    continue
        if not buckets:
            return None
        up_ = sum(v for k, v in buckets.items() if k > 0)
        down_ = sum(v for k, v in buckets.items() if k < 0)
        flat_ = buckets.get(0, 0)
        total = up_ + down_ + flat_
        return {'up': up_, 'down': down_, 'flat': flat_, 'total': total,
                'up_ratio': round(up_ / total * 100, 1) if total else None,
                'buckets': buckets, 'limit_up': buckets.get(11), 'limit_down': buckets.get(-11),
                'qdate': d.get('qdate'), 'by_market': None,
                'source': 'eastmoney_zd_fenbu',
                'note': '东财涨跌分布接口（两市合计；沪/深分市场家数需指数家数字段，本机 push2 503 未取到）'}
    except Exception:
        return None


def index_amount(date_str=None):
    """沪深两市成交额（元）。腾讯指数快照 sh000001/sz399001 的成交额字段（东财指数成交额在 push2 上，本机 503）。

    **只对"当天"有效**：腾讯快照给的是"此刻"的累计成交额，不是历史某日全天额。
    2026-12-21 09:28 实测：回跑 12-18 的报告，这里返回了 12-21 早盘的 107 亿（上证 42＋深证 65），
    直接把"沪深两市成交约 13466 亿"写成了"约 107 亿"——历史日绝不能用实时快照顶替。
    所以：date_str 与今天不同 → 直接返回 None，让上层写"未核实"（本机东财 push2 历史额 503，取不到）。
    返回 {'sh','sz','total','source'} 或 None。
    """
    import datetime as _dt
    if date_str:
        _d = str(date_str)[:10]
        if _d != _dt.date.today().strftime('%Y-%m-%d'):
            return None
    out = {}
    try:
        raw = _http_get('https://qt.gtimg.cn/q=sh000001,sz399001', retries=2, timeout=10)
        txt = raw.decode('gbk', 'ignore') if isinstance(raw, bytes) else str(raw)
        for seg in txt.split(';'):
            if '=' not in seg:
                continue
            head, body = seg.split('=', 1)
            f = body.strip().strip('"').split('~')
            if len(f) < 38:
                continue
            try:
                amt = float(f[37]) * 1e4   # 字段37：成交额，单位万元
            except Exception:
                continue
            key = 'sh' if 'sh000001' in head else ('sz' if 'sz399001' in head else None)
            if key and amt > 0:
                out[key] = amt
    except Exception:
        return None
    if 'sh' not in out or 'sz' not in out:
        return None
    return {'sh': out['sh'], 'sz': out['sz'], 'total': out['sh'] + out['sz'],
            'source': '腾讯指数快照（qt.gtimg.cn，字段37成交额）'}


_EM_TRENDS_DEAD = False


def tx_minline(code, date_str=None):
    """腾讯分时（备用分时源，**支持回放最近 5 个交易日**）。

    `web.ifzq.gtimg.cn/appstock/app/minute/query?code=sz002045`      当日实时
    `web.ifzq.gtimg.cn/appstock/app/day/query?code=sz002045`         最近 5 个交易日（含 date 字段）
    每条格式：`HHMM 价 累计量(手) 累计额(元)`；均价用 累计额÷(累计量×100) 自算（成交量加权，与东财同口径）。
    返回 [{'time':'09:30','price','avg','tot_volume','tot_amount'}]，取不到返回 None。
    """
    mc = to_market_code(code)
    if not mc:
        return None
    mc = mc.lower()
    if date_str:
        url = 'https://web.ifzq.gtimg.cn/appstock/app/day/query?code=%s' % mc
    else:
        url = 'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=%s' % mc
    for _try in range(2):
        try:
            raw = _http_get(url, headers={'Referer': 'https://gu.qq.com/'}, retries=1, timeout=10)
            if isinstance(raw, dict):
                continue
            j = json.loads(raw) or {}
            node = (j.get('data') or {}).get(mc) or {}
            if date_str:
                want = date_str.replace('-', '')
                days = node.get('data') or []
                lines = []
                for d in days:
                    if str(d.get('date')) == want:
                        lines = d.get('data') or []
                        break
                if not lines:
                    return None
            else:
                lines = ((node.get('data') or {}).get('data')) or []
            out = []
            for ln in lines:
                f = str(ln).split()
                if len(f) < 4:
                    continue
                t, px, tv, ta = f[0], f[1], f[2], f[3]
                if px in ('', '-') or len(t) < 4:
                    continue
                try:
                    price = float(px); totv = float(tv); tota = float(ta)
                except Exception:
                    continue
                avg = round(tota / (totv * 100), 3) if totv else None
                out.append({'time': '%s:%s' % (t[0:2], t[2:4]), 'price': price, 'avg': avg,
                            'tot_volume': totv, 'tot_amount': tota})
            if out:
                return out
        except Exception:
            continue
    return None


def sina_minline(code):
    """新浪分时（逐分钟，**原生带均价 avg_p**）——东财分时不可达时的等价替代。

    `quotes.sina.cn/cn/api/openapi.php/CN_MinlineService.getMinlineData?symbol=sz002045`
    返回 [{time, price, avg, volume(该分钟量), tot_volume(累计量)}]，avg 为新浪官方均价线。
    只给最近交易日当天（date 参数被忽略，无法回补历史日）。失败返回 None。
    """
    mc = to_market_code(code)
    if not mc:
        return None
    url = ('https://quotes.sina.cn/cn/api/openapi.php/CN_MinlineService.getMinlineData?symbol=%s' % mc)
    for _try in range(2):
        try:
            raw = _http_get(url, headers={'Referer': 'https://finance.sina.com.cn/'}, retries=1, timeout=10)
            if isinstance(raw, dict):
                continue
            d = (json.loads(raw) or {}).get('result') or {}
            rows = d.get('data') or []
            out = []
            for x in rows:
                try:
                    out.append({'time': x.get('m'), 'price': float(x.get('p')),
                                'avg': float(x.get('avg_p')) if x.get('avg_p') not in (None, '') else None,
                                'volume': float(x.get('v') or 0),
                                'tot_volume': float(x.get('tot_v') or 0)})
                except Exception:
                    continue
            if out:
                return out
        except Exception:
            continue
    return None


def em_trends(code, date_str=None, ndays=1):
    """东财分时（分时走势），用于反转股振幅/上午低点/均价线承接核查。

    接口：东财 `api/qt/stock/trends2/get`（多节点轮询：push2his / push2 / push2delay / 1·7·82·90.push2）。
    返回 [{'time','price','avg','volume','amount'}]，其中 avg 为该时点成交均价（东财给的是均价线，
    没有均价字段时用累计成交额÷累计成交量自算）。失败返回 None。

    注：本机 push2/push2his 全部节点 503（网关层拦），调用方需自行降级到 30 分钟K 并标注"均价线为近似"。
    """
    global _EM_TRENDS_DEAD
    if _EM_TRENDS_DEAD:
        return None
    mc = to_market_code(code)
    if not mc:
        return None
    secid = ('1.' if mc.startswith('sh') else '0.') + mc[2:]
    f1 = 'f1,f2,f3,f4,f5,f6,f7,f8'
    f2 = 'f51,f52,f53,f54,f55,f56,f57,f58'   # 时间,开,收,高,低,成交量,成交额,均价
    for host in EM_TRENDS_NODES:
        url = ('https://%s/api/qt/stock/trends2/get?ut=fa5fd1943c7b386f172d6893dbfba10b'
               '&secid=%s&fields1=%s&fields2=%s&iscr=0&ndays=%d%s'
               % (host, secid, f1, f2, ndays, ('&end=%s' % date_str.replace('-', '')) if date_str else ''))
        try:
            raw = _http_get(url, headers={'Referer': 'https://quote.eastmoney.com/'}, retries=1, timeout=10)
            if isinstance(raw, dict):
                continue
            data = (json.loads(raw) or {}).get('data') or {}
            trends = data.get('trends') or []
            if not trends:
                continue
            out, cum_v, cum_a = [], 0.0, 0.0
            for line in trends:
                f = str(line).split(',')
                if len(f) < 7:
                    continue
                try:
                    price = float(f[2]); vol = float(f[5] or 0); amt = float(f[6] or 0)
                except Exception:
                    continue
                avg = None
                if len(f) >= 8 and f[7] not in ('', '-'):
                    try:
                        avg = float(f[7])
                    except Exception:
                        avg = None
                cum_v += vol
                cum_a += amt
                if avg is None and cum_v > 0:
                    # 东财成交量单位是手，成交额单位是元 → 手*100
                    avg = cum_a / (cum_v * 100) if cum_v else None
                out.append({'time': f[0], 'price': price, 'avg': avg,
                            'volume': vol, 'amount': amt})
            if out:
                return out
        except Exception:
            continue
    _EM_TRENDS_DEAD = True          # 全部节点不可达：本进程不再重试（调用方降级到30分钟K）
    return None


def all_market_snapshot(pagesize=100, max_pages=80, max_workers=16):
    """全市场 A 股实时快照（新浪行情中心 hs_a 分页接口，并发抓页；56 页 / 5581 只）。
    返回 [{symbol, code, name, open, prev_close, price, open_pct, change_pct}]。
    open 为今日开盘价（9:25 集合竞价结束后固定），prev_close 为昨收，
    用于竞价端扫描"复盘名单之外"的竞价异动（一字/高开），以及中午取个股换手（新浪 turnoverratio）。
    返回字段含 turnover（换手%）、nmc（流通市值万元）、amount、high、low。失败返回 {'_error': ...}。
    """
    from concurrent.futures import ThreadPoolExecutor

    results, errors = {}, []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_hs_a_page, p, pagesize): p for p in range(1, max_pages + 1)}
        for fut, p in futs.items():
            try:
                results[p] = fut.result()
            except Exception as e:
                errors.append(str(e))
    # 按页序拼装；遇到连续空页提前截断（并发时可能已越过，顺序处理再截断）
    out = []
    for p in range(1, max_pages + 1):
        rows = results.get(p)
        if not rows:
            if p in results:
                break  # 该页确认返回空，后续页无数据
            continue  # 该页请求失败，跳过继续看后面的页
        for r in rows:
            try:
                op = float(r.get('open') or 0)
                pc = float(r.get('settlement') or 0)
            except Exception:
                continue
            if op <= 0 or pc <= 0:
                continue
            out.append({
                'symbol': r.get('symbol'), 'code': str(r.get('code')),
                'name': r.get('name'), 'open': op, 'prev_close': pc,
                'price': float(r.get('trade') or 0),
                'open_pct': round((op / pc - 1) * 100, 2),
                'change_pct': r.get('changepercent'),
                'high': float(r.get('high') or 0) or None,
                'low': float(r.get('low') or 0) or None,
                'amount': float(r.get('amount') or 0) or None,          # 元
                'turnover': float(r.get('turnoverratio') or 0) or None,  # 换手%
                'nmc': float(r.get('nmc') or 0) or None,                 # 流通市值（万元）
            })
    if not out and errors:
        return {'_error': errors[0]}
    return out


# ============ 3.6 东财数据中心：全市场行业 + 个股概念（2026-12-19 新增） ============
# push2 的行情接口在本机被 503 挡死，但 datacenter-web 是通的：
#   RPT_F10_BASIC_ORGINFO   一行给 EM2016（东财三级行业）+ INDUSTRYCSRC1（证监会行业）
#   RPT_F10_CORETHEME_BOARDTYPE  给个股所属概念板块
# 全市场行业只需 5 个请求（pageSize=5000），比逐只反查快且覆盖 100%。

DC_BASE = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
_EM_IND_CACHE = {}
EM_IND_TTL = 86400


def _dc_get(report, columns, page_size=5000, filter_expr=None, pages=6, timeout=30):
    rows = []
    for page in range(1, pages + 1):
        url = ('%s?reportName=%s&columns=%s&pageSize=%d&pageNumber=%d'
               % (DC_BASE, report, columns, page_size, page))
        if filter_expr:
            url += '&filter=' + urllib.parse.quote(filter_expr)
        try:
            raw = _http_get(url, headers={'Referer': 'https://data.eastmoney.com/'},
                            retries=2, timeout=timeout)
            if isinstance(raw, dict):
                break
            d = json.loads(raw)
            res = (d or {}).get('result') or {}
            data = res.get('data') or []
            rows.extend(data)
            if not data or page >= (res.get('pages') or 1):
                break
        except Exception:
            break
    return rows


def em_industry_map(force=False):
    """全市场 {code6: {'industry': 东财一级, 'industry_path': 东财三级, 'csrc': 证监会行业}}。

    数据源 datacenter-web RPT_F10_BASIC_ORGINFO（5 页覆盖全市场），日缓存。
    与 push2 的 f100/f103 字段口径不同：这里给的是**行业分类**，不含概念。
    """
    now = time.time()
    if not force and _EM_IND_CACHE.get('ts') and now - _EM_IND_CACHE['ts'] < EM_IND_TTL:
        return _EM_IND_CACHE['map']
    cache_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              'data', 'cache', 'em_industry_map_%s.json' % time.strftime('%Y%m%d'))
    if not force and os.path.exists(cache_path):
        try:
            d = json.load(open(cache_path, encoding='utf-8'))
            if now - d.get('ts', 0) < EM_IND_TTL and d.get('map'):
                _EM_IND_CACHE.update({'ts': d['ts'], 'map': d['map']})
                return d['map']
        except Exception:
            pass
    rows = _dc_get('RPT_F10_BASIC_ORGINFO',
                   'SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,EM2016,INDUSTRYCSRC1')
    out = {}
    for r in rows:
        code = str(r.get('SECURITY_CODE') or '')
        if len(code) != 6:
            continue
        em = (r.get('EM2016') or '').strip()
        csrc = (r.get('INDUSTRYCSRC1') or '').strip()
        first = em.split('-')[0] if em else (csrc.split('-')[0] if csrc else '')
        if not first and not em and not csrc:
            continue
        out[code] = {'industry': first, 'industry_path': em, 'csrc': csrc,
                     'name': (r.get('SECURITY_NAME_ABBR') or '').strip()}
    if out:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            json.dump({'ts': now, 'map': out}, open(cache_path, 'w', encoding='utf-8'),
                      ensure_ascii=False)
        except Exception:
            pass
        _EM_IND_CACHE.update({'ts': now, 'map': out})
    return out


def em_stock_concepts(codes, batch=40):
    """批量取个股概念板块：{code6: ['华为概念', '半导体概念', ...]}。

    数据源 datacenter-web RPT_F10_CORETHEME_BOARDTYPE（含 BOARD_TYPE=行业 的行会剔除）。
    """
    codes = [re.sub(r'\D', '', str(c)) for c in codes]
    codes = [c for c in codes if len(c) == 6]
    if not codes:
        return {}
    out = {}
    for i in range(0, len(codes), batch):
        chunk = codes[i:i + batch]
        flt = '(SECURITY_CODE in (%s))' % ','.join('"%s"' % c for c in chunk)
        rows = _dc_get('RPT_F10_CORETHEME_BOARDTYPE',
                       'SECURITY_CODE,BOARD_NAME,BOARD_TYPE', page_size=1000,
                       filter_expr=flt, pages=3)
        for r in rows:
            if (r.get('BOARD_TYPE') or '') == '行业':
                continue
            code = str(r.get('SECURITY_CODE') or '')
            name = (r.get('BOARD_NAME') or '').strip()
            if len(code) == 6 and name:
                out.setdefault(code, [])
                if name not in out[code]:
                    out[code].append(name)
    return out


# ============ 4. 东方财富三大池 ============

EM_UT = "7eea3edcaed734bea9cbfc24409ed989"
EM_BASE = "https://push2ex.eastmoney.com/"

def _em_pool(endpoint, date_str, sort='fbt:asc', pagesize=500):
    """date_str: 'YYYYMMDD'。返回 (list, total)。失败返回 ([], None, error)。"""
    url = '%s%s?ut=%s&dpt=wz.ztzt&Pageindex=0&pagesize=%d&sort=%s&date=%s' % (
        EM_BASE, endpoint, EM_UT, pagesize, urllib.parse.quote(sort), date_str)
    txt = _http_get(url, encoding='utf-8')
    if isinstance(txt, dict):
        return [], None, txt.get('_error')
    try:
        j = json.loads(txt)
        d = j.get('data') or {}
        pool = d.get('pool') or []
        items = []
        for x in pool:
            items.append({
                'code': x.get('c'), 'name': x.get('n'),
                'price': (x.get('p') or 0) / 1000.0,
                'change_pct': x.get('zdp'),
                'amount': x.get('amount'),
                'ltsz': x.get('ltsz'),
                'turnover': x.get('hs'),
                'lbc': x.get('lbc'),                    # 连板数
                'first_seal': x.get('fbt'),              # 首次封板时间 HHMMSS
                'last_seal': x.get('lbt'),
                'seal_fund': x.get('fund'),              # 封单额
                'open_times': x.get('zbc'),              # 炸板次数
                'hybk': x.get('hybk'),                   # 行业板块
                'zt_tj': x.get('zttj'),                  # 涨停统计
            })
        # 去重：东财池偶尔会返回同一代码两条记录（实测 12-14 涨停池出现杭钢股份重复），
        # 不去重会让"竞价涨停家数"和报告正文凭空多一只。保留信息更全的那条。
        seen = {}
        unique = []
        for x in items:
            c = x.get('code')
            if c and c in seen:
                old = seen[c]
                score_new = ((x.get('lbc') or 0), -(x.get('first_seal') or 999999))
                score_old = ((old.get('lbc') or 0), -(old.get('first_seal') or 999999))
                if score_new > score_old:
                    unique[unique.index(old)] = x
                    seen[c] = x
                continue
            if c:
                seen[c] = x
            unique.append(x)
        total = d.get('tc')
        if len(unique) < len(items):
            total = len(unique) if total is None else min(total, len(unique))
        return unique, total, None
    except Exception as e:
        return [], None, str(e)
def em_limit_up(date_str):
    return _em_pool('getTopicZTPool', date_str)

def em_limit_break(date_str):
    return _em_pool('getTopicZBPool', date_str)

def em_limit_down(date_str):
    # 跌停池没有"首封时间(fbt)"字段，用 fbt 排序会返回空 pool（tc 有值但 pool=[]）；
    # 改用涨跌幅排序 zdp:asc 才能取到条目。
    return _em_pool('getTopicDTPool', date_str, sort='zdp:asc')

_DC_BOARD_REPORT = {'concept': 'RPT_CONCEPT_FUNDFLOW', 'industry': 'RPT_INDUSTRY_FUNDFLOW'}


def em_boards_dc(kind='concept', date_str=None):
    """东财板块榜·datacenter-web 通道（仍是东财口径，只是换域名，不是跨源顶替）。

    背景：2026-12-19 实测 push2 / 82.push2 / push2delay / 17.push2 / push2his 全 503（网关拦），
    而 datacenter-web 的 RPT_CONCEPT_FUNDFLOW / RPT_INDUSTRY_FUNDFLOW 正常，字段含
    BOARD_CODE(BKxxxx，与 push2 的 f12 一致)、BOARD_NAME、CHANGE_RATE（板块涨跌幅，%）。
    缺 f104/f105 涨跌家数与领涨股，故 up/down/leader 记 None，不猜。
    返回结构同 em_boards，追加 via='datacenter-web' 便于报告标注通道。
    """
    rep = _DC_BOARD_REPORT.get(kind)
    if not rep:
        return []
    if not date_str:
        try:
            u0 = ('https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=%s&columns=ALL'
                  '&pageSize=1&pageNumber=1&sortColumns=TRADE_DATE&sortTypes=-1' % rep)
            raw0 = _http_get(u0, headers={'Referer': 'https://data.eastmoney.com/'}, retries=2, timeout=12)
            d0 = json.loads(raw0) if not isinstance(raw0, dict) else {}
            rows0 = ((d0.get('result') or {}).get('data')) or []
            date_str = (rows0[0].get('TRADE_DATE') or '')[:10] if rows0 else None
        except Exception:
            date_str = None
    flt = ''
    if date_str:
        flt = '&filter=' + urllib.parse.quote("(TRADE_DATE='%s')" % date_str)
    url = ('https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=%s&columns=ALL'
           '&pageSize=500&pageNumber=1&sortColumns=CHANGE_RATE&sortTypes=-1%s' % (rep, flt))
    out = []
    try:
        raw = _http_get(url, headers={'Referer': 'https://data.eastmoney.com/'}, retries=2, timeout=15)
        d = json.loads(raw) if not isinstance(raw, dict) else {}
    except Exception:
        return []
    for x in ((d.get('result') or {}).get('data')) or []:
        out.append({'code': str(x.get('BOARD_CODE') or ''), 'name': (x.get('BOARD_NAME') or '').strip(),
                    'pct': x.get('CHANGE_RATE'), 'up': None, 'down': None,
                    'leader': None, 'leader_pct': None,
                    'amount': None, 'mcap': None,
                    'leader_inflow': (x.get('MAX_NETINFLOW_SEC') or '').strip(),
                    'date': (x.get('TRADE_DATE') or '')[:10],
                    'source': 'eastmoney', 'via': 'datacenter-web'})
    return out


def em_boards(kind='concept', max_pages=8, allow_fallback=True, date_str=None):
    """东财板块列表（kind='concept' 概念板块 m:90+t:3；'industry' 行业板块 m:90+t:2）。

    返回 [{'code','name','pct','up','down','leader','leader_pct'}…]，按涨幅降序。
    用于竞价/复盘"板块层"的大局观对照，失败返回 []。
    """
    fs = 'm:90+t:3' if kind == 'concept' else 'm:90+t:2'
    out, pn = [], 1
    while pn <= max_pages:
        url = ('https://push2.eastmoney.com/api/qt/clist/get?pn=%d&pz=100&po=1&np=1'
               '&fltt=2&invt=2&fid=f3&fs=%s&fields=f12,f14,f3,f104,f105,f128,f136,f6,f20' % (pn, fs))
        try:
            raw = _http_get(url, headers={'Referer': 'https://quote.eastmoney.com/'},
                            retries=2, timeout=12)
            if isinstance(raw, dict):
                break
            data = json.loads(raw)
        except Exception:
            break
        diff = ((data or {}).get('data') or {}).get('diff') or []
        if not diff:
            break
        for d in diff:
            out.append({'code': str(d.get('f12') or ''), 'name': (d.get('f14') or '').strip(),
                        'pct': d.get('f3'), 'up': d.get('f104'), 'down': d.get('f105'),
                        'leader': (d.get('f128') or '').strip(),
                        'leader_pct': d.get('f136'),
                        'amount': d.get('f6'), 'mcap': d.get('f20'),
                        'source': 'eastmoney'})
        total = ((data or {}).get('data') or {}).get('total') or 0
        if len(out) >= total:
            break
        pn += 1
    if not out:
        # 东财同门兜底（2026-12-19）：push2 全域 503，改走 datacenter-web 的板块资金流报表，
        # 板块代码/名称/涨跌幅仍是东财口径，不算跨源；涨跌家数与领涨股该通道没有，记 None。
        out = em_boards_dc(kind, date_str)
    if not out and allow_fallback:
        # 兜底：本机 push2.eastmoney.com 被网关拦（503），改用新浪概念/行业板块榜
        # 注：竞价板块扫描按 2026-12-19 对照表"无回退"，调用方传 allow_fallback=False
        _fb = _fallback()
        if _fb:
            out = _fb.board_list(kind)
            for r in out:
                r['source'] = 'sina'      # 兜底来源必须标出来，不许冒充东财
    return out


# push2 系节点（轮询）；push2his 是分时的历史口，单独列出
EM_PUSH2_NODES = ('push2.eastmoney.com', '1.push2.eastmoney.com', '7.push2.eastmoney.com',
                  '82.push2.eastmoney.com', '90.push2.eastmoney.com', 'push2delay.eastmoney.com')
EM_TRENDS_NODES = ('push2his.eastmoney.com',) + EM_PUSH2_NODES

# 东财板块资金流字段（push2 clist，与板块列表同一个接口，只是多要资金字段）
FF_FIELDS = {
    'code': 'f12', 'name': 'f14', 'pct': 'f3', 'amount': 'f6',
    'up': 'f104', 'down': 'f105', 'leader': 'f128', 'leader_pct': 'f136',
    # 今日：主力净额/占比、超大单/大单/中单/小单 四档（各含净额与净占比）
    'main_net': 'f62', 'main_pct': 'f184',
    'xl_net': 'f66', 'xl_pct': 'f69', 'lg_net': 'f72', 'lg_pct': 'f75',
    'md_net': 'f78', 'md_pct': 'f81', 'sm_net': 'f84', 'sm_pct': 'f87',
    # 5 日
    'main_net5': 'f164', 'main_pct5': 'f165',
    'xl_net5': 'f166', 'lg_net5': 'f168', 'md_net5': 'f170', 'sm_net5': 'f172',
    # 10 日
    'main_net10': 'f174', 'main_pct10': 'f175',
    'xl_net10': 'f176', 'lg_net10': 'f178', 'md_net10': 'f180', 'sm_net10': 'f182',
}


def em_board_members_dc(board_name, board_type=None):
    """按板块名反查成分股代码（东财数据中心 RPT_F10_CORETHEME_BOARDTYPE，不依赖 push2）。

    board_type='行业' 时只要行业行；None 时取该名下全部。返回 [code6]。
    """
    flt = '(BOARD_NAME="%s")' % str(board_name).replace('"', '')
    if board_type:
        flt += '(BOARD_TYPE="%s")' % board_type
    rows = _dc_get('RPT_F10_CORETHEME_BOARDTYPE', 'SECURITY_CODE,BOARD_NAME,BOARD_TYPE',
                   page_size=1000, filter_expr=flt, pages=4)
    out, seen = [], set()
    for r in rows:
        if board_type and (r.get('BOARD_TYPE') or '') != board_type:
            continue
        c = str(r.get('SECURITY_CODE') or '')
        if len(c) == 6 and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def board_capacity(boards, snap=None):
    """板块容量（成交额/流通市值/家数/涨跌家数），口径＝成分股市值加总。

    成分表：东财数据中心（em_board_members_dc）；行情：新浪 hs_a 全市场快照（nmc 万元、amount 元）。
    返回 {板块名: {'members','amount_yi','nmc_yi','up','down','flat','source'}}。
    push2 板块列表在本机 503，所以容量改为"成分股加总"，明确写口径，不冒充接口给的板块合计。
    """
    if snap is None:
        snap = all_market_snapshot(max_pages=60)
    if isinstance(snap, dict) or not snap:
        return {}
    by_code = {str(r.get('code')): r for r in snap if r.get('code')}
    out = {}
    for name in boards:
        try:
            codes = em_board_members_dc(name)
        except Exception:
            codes = []
        if not codes:
            out[name] = {'members': 0, 'note': '成分表未取到'}
            continue
        amt = nmc = 0.0
        up = down = flat = 0
        for c in codes:
            r = by_code.get(c)
            if not r:
                continue
            amt += float(r.get('amount') or 0)
            nmc += float(r.get('nmc') or 0)
            ch = r.get('change_pct')
            try:
                ch = float(ch)
            except Exception:
                ch = None
            if ch is None:
                continue
            if ch > 0:
                up += 1
            elif ch < 0:
                down += 1
            else:
                flat += 1
        out[name] = {'members': len(codes), 'amount_yi': round(amt / 1e8, 2),
                     'nmc_yi': round(nmc / 1e4, 2), 'up': up, 'down': down, 'flat': flat,
                     'source': '成分股加总（东财成分表＋新浪行情）'}
    return out


def em_board_fund_flow_multi(kind='concept', days=10, end_date=None):
    """板块资金流 5日/10日累计（东财数据中心逐日回补后累加）。

    数据中心报表只有"当日"档（RPT_*_FUNDFLOW 每行一个交易日），所以 5日/10日由脚本自算：
    取最近 days 个交易日（从 end_date 往前按自然日回退、跳过无数据日）的 NET_INFLOW 累加。
    净占比：数据中心未提供各日成交额，无法累加 → 5日/10日净占比写 None（调用方标未核实）。
    返回 {板块名: {'net5','net10','days_used5','days_used10','date_list'}}，失败返回 {}。
    """
    end_date = end_date or datetime.date.today().isoformat()
    per_day = []
    d = datetime.date.fromisoformat(end_date)
    guard = 0
    while len(per_day) < days and guard < days * 3:
        ds_str = d.isoformat()
        rows = em_board_fund_flow_dc(kind, ds_str, page_size=500, pages=2)
        if rows:
            per_day.append((ds_str, {r['name']: r.get('main_net') for r in rows if r.get('name')}))
        d = d - datetime.timedelta(days=1)
        guard += 1
    if not per_day:
        return {}
    # 跳过的日数记下来（周末/节日），只对真实有数据的日累加
    names = set()
    for _d, m in per_day:
        names |= set(m.keys())
    out = {}
    for n in names:
        n5 = n10 = 0.0
        c5 = c10 = 0
        for i, (_d, m) in enumerate(per_day):
            v = m.get(n)
            if v is None:
                continue
            if i < 5:
                n5 += float(v); c5 += 1
            if i < 10:
                n10 += float(v); c10 += 1
        out[n] = {'net5': round(n5 / 1e8, 2) if c5 else None,
                  'net10': round(n10 / 1e8, 2) if c10 else None,
                  'days_used5': c5, 'days_used10': c10,
                  'date_list': [x[0] for x in per_day]}
    return out


def em_board_fund_flow_dc(kind='concept', date_str=None, page_size=500, pages=2):
    """板块资金流·东财数据中心（datacenter-web 报表），可回补历史日。

    报表：行业板块 RPT_INDUSTRY_FUNDFLOW / 概念板块 RPT_CONCEPT_FUNDFLOW（同为东财板块列表体系，
    与竞价板块扫描同一个板块库）。字段：涨跌幅、主力净额/净占比、超大单/大单/中单/小单四档、领涨股。
    限制：只有"今日"档，**没有 5日/10日**，也没有成交额与涨跌家数——这些留空由调用方写未核实。
    date_str 为 'YYYY-MM-DD'（收盘后可回补），None 取最新。
    """
    rn = 'RPT_CONCEPT_FUNDFLOW' if kind == 'concept' else 'RPT_INDUSTRY_FUNDFLOW'
    base = ('https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=%s&columns=ALL'
            '&pageSize=%d&pageNumber=%d&sortColumns=NET_INFLOW&sortTypes=-1' % (rn, page_size, 1))
    if date_str:
        base = base.replace('&sortColumns=', "&filter=(TRADE_DATE%%3D'%s')&sortColumns=" % date_str)
    out, seen = [], set()
    for pn in range(1, pages + 1):
        url = base.replace('pageNumber=%d' % 1, 'pageNumber=%d' % pn)
        try:
            raw = _http_get(url, headers={'Referer': 'https://data.eastmoney.com/'}, retries=2, timeout=20)
            if isinstance(raw, dict):
                return out
            data = json.loads(raw)
            rows = ((data or {}).get('result') or {}).get('data') or []
        except Exception:
            return out
        if not rows:
            break
        for r in rows:
            code = r.get('BOARD_CODE')
            if not code or code in seen:
                continue
            seen.add(code)
            out.append({
                'code': code, 'name': r.get('BOARD_NAME'), 'kind': kind,
                'date': (r.get('TRADE_DATE') or '')[:10],
                'pct': r.get('CHANGE_RATE'),
                'main_net': r.get('NET_INFLOW'), 'main_pct': r.get('NET_INFLOW_RATIO'),
                'xl_net': r.get('SUPERDEAL_NET'), 'xl_pct': r.get('SUPERDEAL_NET_RATIO'),
                'lg_net': r.get('BIGDEAL_NET'), 'lg_pct': r.get('BIGDEAL_NET_RATIO'),
                'md_net': r.get('MIDDEAL_NET'), 'md_pct': r.get('MIDDEAL_NET_RATIO'),
                'sm_net': r.get('SMALLDEAL_NET'), 'sm_pct': r.get('SMALLDEAL_NET_RATIO'),
                'leader': r.get('MAX_NETINFLOW_SEC'),
                'amount': None, 'up': None, 'down': None, 'leader_pct': None,
                'main_net5': None, 'main_pct5': None, 'main_net10': None, 'main_pct10': None,
                'source': 'eastmoney-datacenter',
            })
    return out


def em_board_fund_flow(kind='concept', max_pages=6, verbose=False, date_str=None):
    """东财**板块列表接口**取板块资金流（行业板块 m:90+t:2 / 概念板块 m:90+t:3）。

    每块给：今日/5日/10日 主力净额与净占比、超大单/大单/中单/小单四档、涨跌幅、成交额、
    涨跌家数、领涨股。纯标准库、不装外部包。

    口径：主力＝东财自己的定义（超大单＋大单净额），不是交易所官方数据，各家口径不完全一致；
    只用来互证板块真假，不改买点与仓位。收盘后取；节点断连就换节点重试；全失败返回 []。
    """
    # 节点 0：东财数据中心报表（本机 push2 被网关拦时的**东财同源**替代，仍属东财板块列表体系，可回补历史日）
    dc = em_board_fund_flow_dc(kind, date_str=date_str)
    if dc:
        if verbose:
            print('[板块资金流] %s 走东财数据中心报表，%d 个板块（5日/10日/成交额/涨跌家数报表未提供→留空）'
                  % (kind, len(dc)))
        return dc
    fs = 'm:90+t:3' if kind == 'concept' else 'm:90+t:2'
    fields = ','.join(FF_FIELDS.values())
    out, pn, err = [], 1, None
    node_i = 0
    while pn <= max_pages:
        got = None
        for attempt in range(len(EM_PUSH2_NODES)):
            host = EM_PUSH2_NODES[(node_i + attempt) % len(EM_PUSH2_NODES)]
            url = ('https://%s/api/qt/clist/get?pn=%d&pz=100&po=1&np=1&fltt=2&invt=2'
                   '&fid=f3&fs=%s&fields=%s' % (host, pn, fs, fields))
            try:
                raw = _http_get(url, headers={'Referer': 'https://quote.eastmoney.com/'},
                                retries=1, timeout=10)
                if isinstance(raw, dict):
                    err = raw.get('_error')
                    continue
                data = json.loads(raw)
                diff = ((data or {}).get('data') or {}).get('diff') or []
                if diff:
                    got = (diff, ((data or {}).get('data') or {}).get('total') or 0)
                    node_i = (node_i + attempt) % len(EM_PUSH2_NODES)   # 记住可用节点
                    break
            except Exception as e:
                err = str(e)
        if not got:
            break
        diff, total = got
        for d in diff:
            row = {}
            for k, f in FF_FIELDS.items():
                v = d.get(f)
                row[k] = (v.strip() if isinstance(v, str) else v)
            row['kind'] = kind
            out.append(row)
        if len(out) >= total:
            break
        pn += 1
    if verbose and not out:
        print('[板块资金流] 东财板块列表不可达：%s' % err)
    return out


def em_stock_boards(code):
    """个股所属板块（东财 slist）：[{'code','name','pct'}]，失败返回 []。"""
    mc = to_market_code(code)
    if not mc:
        return []
    secid = ('1.' if mc.startswith('sh') else '0.') + mc[2:]
    url = ('https://push2.eastmoney.com/api/qt/slist/get?spt=3&fltt=2&invt=2'
           '&fields=f12,f13,f14,f3&secid=%s&pn=1&pz=60' % secid)
    try:
        raw = _http_get(url, headers={'Referer': 'https://quote.eastmoney.com/'},
                        retries=2, timeout=10)
        if isinstance(raw, dict):
            return []
        data = json.loads(raw)
        diff = ((data or {}).get('data') or {}).get('diff') or {}
        vals = diff.values() if isinstance(diff, dict) else diff
        res = [{'code': str(d.get('f12') or ''), 'name': (d.get('f14') or '').strip(),
                'pct': d.get('f3')} for d in vals]
        if res:
            return res
    except Exception:
        pass
    _fb = _fallback()
    return _fb.stock_boards(code) if _fb else []


def em_board_members(bk_code, pagesize=300):
    """某板块的成分股代码列表，失败返回 []。"""
    url = ('https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=%d&po=1&np=1&fltt=2&invt=2'
           '&fid=f3&fs=b:%s&fields=f12,f14' % (pagesize, bk_code))
    try:
        raw = _http_get(url, headers={'Referer': 'https://quote.eastmoney.com/'},
                        retries=2, timeout=12)
        if isinstance(raw, dict):
            return []
        data = json.loads(raw)
        return [str(d.get('f12') or '') for d in
                (((data or {}).get('data') or {}).get('diff') or [])]
    except Exception:
        return []


def em_industries(codes):
    """批量取东财行业与概念标签：{code: {'industry': '半导体', 'concepts': '甲,乙'}}。

    用于给"复盘外竞价异动"补行业（新浪/腾讯行情接口不带行业字段）。
    失败返回 {}，不阻塞主流程。
    """
    cache_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              'data', 'cache', 'industry_map.json')
    try:
        cache = json.load(open(cache_path, encoding='utf-8'))
    except Exception:
        cache = {}
    out = {}
    secids = []
    for c in codes:
        mc = to_market_code(c)
        if not mc:
            continue
        secids.append(('1.' if mc.startswith('sh') else '0.') + mc[2:])
    if not secids:
        return out
    url = ('https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&invt=2'
           '&fields=f12,f14,f100,f103&secids=' + ','.join(secids))
    try:
        raw = _http_get(url, headers={'Referer': 'https://quote.eastmoney.com/'},
                        retries=3, timeout=15)
        if isinstance(raw, dict):
            raise RuntimeError(raw.get('_error') or 'http failed')
        data = json.loads(raw)
        diff = ((data or {}).get('data') or {}).get('diff') or []
        for d in diff:
            code = str(d.get('f12') or '')
            out[code] = {'industry': (d.get('f100') or '').strip(),
                         'concepts': (d.get('f103') or '').strip()}
    except Exception:
        out = {}
    # 兜底1：push2 被拦时用东财数据中心（行业全覆盖）
    if not out:
        try:
            em = em_industry_map()
            for c in codes:
                k = re.sub(r'\D', '', str(c))
                if k in em:
                    out[k] = {'industry': em[k].get('industry') or '',
                              'concepts': em[k].get('csrc') or em[k].get('industry_path') or ''}
        except Exception:
            out = {}
    # 兜底2：仍取不到时用新浪概念成分股反查补概念标签（industry 留空）
    if not out:
        _fb = _fallback()
        if _fb:
            out = dict(_fb.industries(codes) or {})
    # 接口抖动时用本地缓存兜底（行业基本不变），取到的结果同时回写缓存
    merged = dict(cache)
    merged.update({k: v for k, v in out.items() if v.get('industry')})
    for c in codes:
        k = re.sub(r'\D', '', str(c))
        if k in merged and k not in out:
            out[k] = merged[k]
    if out and len(merged) > len(cache):
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            json.dump(merged, open(cache_path, 'w', encoding='utf-8'),
                      ensure_ascii=False, indent=1)
        except Exception:
            pass
    return out


# ============ 自测 ============

if __name__ == '__main__':
    print('=== 新浪行情 ===')
    q = sina_quotes(['600519.SH', '000001.SH', '000001.SZ'])
    for k, v in q.items():
        if isinstance(v, dict):
            print(' ', k, v['name'], '开', v['open'], '昨收', v['prev_close'], '现', v['price'], v['date'], v['time'])
    print('=== 腾讯K线+5日涨幅 ===')
    bars = tencent_kline('603370.SH', 30)
    if isinstance(bars, list):
        print(' K线数', len(bars), '5日涨幅', calc_5day_pct(bars, '2026-12-15'))
        print(' 天量', is_tianliang(bars, '2026-12-15'))
    print('=== 东财涨停池 ===')
    items, total, err = em_limit_up('20261216')
    print(' 涨停数', total, '取回', len(items), '错误', err)



def em_lhb_count(date_str, org=False):
    """龙虎榜原始条目数（东财 result.count，未去重）。

    为什么要单独取：报告口径有"条"和"只"两种——对端说"全席位 83 条"，那是明细条目数；
    同一只股票可因多个上榜原因出现多条，我们去重后是"只数"。两个数都给，避免对不上账。
    """
    name = 'RPT_ORGANIZATION_TRADE_DETAILS' if org else 'RPT_DAILYBILLBOARD_DETAILSNEW'
    url = ('https://datacenter-web.eastmoney.com/api/data/v1/get?pageSize=1&pageNumber=1'
           '&reportName=%s&columns=ALL&source=WEB&client=WEB&filter=%s'
           % (name, urllib.parse.quote("(TRADE_DATE='%s')" % date_str)))
    try:
        raw = _http_get(url, headers={'Referer': 'https://data.eastmoney.com/'},
                        retries=2, timeout=12)
        if isinstance(raw, dict):
            return None
        return ((json.loads(raw).get('result') or {}) or {}).get('count')
    except Exception:
        return None


def em_lhb(date_str, page_size=500, org=False, max_pages=6):
    """龙虎榜（东财数据中心，分页取全）。

    org=False → 全席位明细（RPT_DAILYBILLBOARD_DETAILSNEW），返回每只股票的龙虎榜净买额；
    org=True  → 机构专用统计（RPT_ORGANIZATION_TRADE_DETAILS），只含机构席位。

    2026-12-19 修复：原来 page_size=60 且只取第 1 页、调用方再截断成 50/30，
    导致 12-18 全席位只有 50 条（对端同日 83 条）。现改为分页取全，不截断。
    返回 [{'code','name','net','buy','sell','chg','explain'}]，按净买额降序；失败返回 []。
    """
    name = 'RPT_ORGANIZATION_TRADE_DETAILS' if org else 'RPT_DAILYBILLBOARD_DETAILSNEW'
    flt = urllib.parse.quote("(TRADE_DATE='%s')" % date_str)
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        url = ('https://datacenter-web.eastmoney.com/api/data/v1/get?pageSize=%d&pageNumber=%d'
               '&reportName=%s&columns=ALL&source=WEB&client=WEB'
               '&sortColumns=TRADE_DATE&sortTypes=-1&filter=%s'
               % (page_size, page, name, flt))
        try:
            raw = _http_get(url, headers={'Referer': 'https://data.eastmoney.com/'},
                            retries=3, timeout=15)
            if isinstance(raw, dict):
                break
            js = json.loads(raw)
            rows = ((js.get('result') or {}) or {}).get('data') or []
        except Exception:
            break
        if not rows:
            break
        for r in rows:
            code = str(r.get('SECURITY_CODE') or '').zfill(6)
            if not code or code in seen:
                continue
            seen.add(code)
            net = r.get('NET_BUY_AMT') if org else r.get('BILLBOARD_NET_AMT')
            out.append({
                'code': code, 'name': (r.get('SECURITY_NAME_ABBR') or '').strip(),
                'net': net,
                'buy': r.get('SUM_BUY_AMT') if not org else r.get('BUY_AMT'),
                'sell': r.get('SUM_SELL_AMT') if not org else r.get('SELL_AMT'),
                'chg': r.get('CHANGE_RATE'),
                'explain': (r.get('EXPLANATION') or '').strip(),
            })
        if len(rows) < page_size:
            break
    out.sort(key=lambda x: -(x.get('net') or 0))
    return out


def em_notices(codes, since_dt, until_dt, keywords):
    """东财个股公告（原文标题 + 栏目 + 链接），窗口内、命中关键词才收。codes 为 6 位代码。"""
    out, seen = [], set()
    for i in range(0, len(codes), 10):
        chunk = codes[i:i + 10]
        url = ('https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=50&page_index=1'
               '&ann_type=A&client_source=web&stock_list=' + ','.join(chunk))
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0',
                                                       'Referer': 'https://data.eastmoney.com/'})
            j = json.loads(urllib.request.urlopen(req, timeout=15).read().decode('utf-8', 'ignore'))
        except Exception:
            continue
        for x in (j.get('data') or {}).get('list') or []:
            disp = (x.get('display_time') or '')[:19]
            try:
                dt = datetime.datetime.strptime(disp, '%Y-%m-%d %H:%M:%S')
            except Exception:
                continue
            if dt < since_dt or dt > until_dt:
                continue
            title = x.get('title') or ''
            cols = ' '.join(c.get('column_name', '') for c in (x.get('columns') or []))
            if keywords and not any(k in (title + ' ' + cols) for k in keywords):
                continue
            code = (x.get('codes') or [{}])[0].get('stock_code') or ''
            key = (code, x.get('art_code'))
            if key in seen:
                continue
            seen.add(key)
            out.append({'code': code, 'title': title, 'column': cols.strip(), 'time': disp,
                        'link': 'https://data.eastmoney.com/notices/detail/%s/%s.html' % (code, x.get('art_code'))})
    out.sort(key=lambda x: x['time'], reverse=True)
    return out


def em_main_business(code):
    """东财 F10 核心题材：经营范围 + 主营业务要点，供「催化 vs 主营兑现」核验。"""
    c6 = code.replace('.SH', '').replace('.SZ', '')
    if len(c6) != 6:
        return {'_error': '代码格式不支持: %s' % code}
    suffix = 'SH' if (code.endswith('.SH') or c6[0] == '6' or c6[:3] in ('688', '689')) else 'SZ'
    url = ('https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax?code=%s.%s'
           % (c6, suffix))
    j, err = None, ''
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0',
                                                       'Referer': 'https://emweb.securities.eastmoney.com/'})
            j = json.loads(urllib.request.urlopen(req, timeout=15).read().decode('utf-8', 'ignore'))
            break
        except Exception as e:
            err = str(e)
            time.sleep(0.6)
    if j is None:
        return {'_error': err or '取数失败'}
    boards = [x.get('BOARD_NAME') for x in (j.get('ssbk') or [])][:6]
    scope, main = '', []
    for x in (j.get('hxtc') or []):
        if x.get('KEY_CLASSIF') == '经营范围' and not scope:
            scope = x.get('MAINPOINT_CONTENT') or ''
        elif x.get('KEY_CLASSIF') == '主营业务':
            main.append({'kw': x.get('KEYWORD'), 'text': (x.get('MAINPOINT_CONTENT') or '')[:160]})
    return {'boards': boards, 'scope': scope[:300], 'main': main[:6]}


def abnormal_window(code, date_str, bars=None):
    """异动期起止日：近端连续3个交易日累计涨幅是否达阈值（主板20%/创业科创30%），自算并标口径。"""
    bars = bars if isinstance(bars, list) else sina_kline(code, 30)
    if not isinstance(bars, list) or len(bars) < 8:
        return {'ok': False, 'note': '日K不足，异动期未核实'}
    i = next((k for k, x in enumerate(bars) if x['date'] == date_str), None)
    if i is None or i < 3:
        return {'ok': False, 'note': '当日不在日K内，异动期未核实'}
    thr = 30.0 if code[:3] in ('300', '301', '688', '689') else 20.0
    hit = None
    for end in range(i, max(i - 8, 2), -1):
        base = bars[end - 3]['close']
        if not base:
            continue
        cum = (bars[end]['close'] / base - 1) * 100
        if cum >= thr:
            hit = {'start': bars[end - 3]['date'], 'end': bars[end]['date'],
                   'cum_pct': round(cum, 2), 'threshold': thr}
            break
    return {'ok': True, 'hit': bool(hit), 'window': hit,
            'note': '按日K连续3个交易日累计涨幅自算，阈值主板20%%/创业板与科创板30%%'}
