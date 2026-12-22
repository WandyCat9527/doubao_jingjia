# -*- coding: utf-8 -*-
"""百日新高池（2026-12-19 接线版）：破前 100 日高点进池，回撤 >10% 踢出。

口径（自定，非开盘啦）：
  进池：当日最高价 > 该日之前 100 个交易日的最高价，且当前回撤（新高价→最新收盘）≤ 10%
  踢出：收盘价相对进池新高价回撤 > 10%
  初始池：--init 时回溯最近 20 个交易日建池；日常只核当日

数据源（本机实测可用）：
  全市场快照  腾讯排行 proxy.finance.qq.com（5583 只，带 60 日涨幅用于筛候选）
  日K          新浪 quotes.sina.cn（140 根，失败回退腾讯 web.ifzq.gtimg.cn）
  行业/概念    新浪行业分类反查 + 新浪概念成分股反查（东财 push2 全镜像 503，不用）

用法：
  python3 new_high_pool.py --init --date 2026-12-18     # 首次建池（回溯20日）
  python3 new_high_pool.py --date 2026-12-21            # 日常更新（只核当日新增/踢出）
  python3 new_high_pool.py --date 2026-12-18 --no-email # 不发行情邮件
  python3 new_high_pool.py --rebuild                    # 用已缓存K线重建（不请求网络）

产物：
  data/new_high_pool.json                    池子主文件（跨日维护）
  data/prep/new_high_pool_<date>.json        当日快照（给复盘/竞价当判据包读）
  data/prep/new_high_pool_<date>.md          当日池子正文（报告第八章引用）
"""
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import argparse
import datetime
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import datasource as ds
from common import concept_filter as cf
from common import sina_fallback as sf

DATA = sandbox.redirect(os.path.join(HERE, 'data'))
PREP = os.path.join(DATA, 'prep')
CACHE = os.path.join(DATA, 'cache')
KLINE_DIR = os.path.join(CACHE, 'kline140')
POOL_FILE = os.path.join(DATA, 'new_high_pool.json')
LOOKBACK_BARS = 100
DRAWDOWN_MAX = 10.0

HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}


# ---------------- 1. 全市场快照（腾讯排行，分页） ----------------
def tencent_page(offset, count=200, retries=3):
    import urllib.request
    u = ('https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList'
         '?_appver=11.17.0&board_code=aStock&sort_type=price&direct=down'
         '&offset=%d&count=%d' % (offset, count))
    for i in range(retries):
        try:
            req = urllib.request.Request(u, headers=HEADERS)
            d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode('utf-8', 'ignore'))
            return d['data']['rank_list'], d['data'].get('total', 0)
        except Exception:
            time.sleep(1 + i)
    return [], 0


def tencent_snapshot(workers=10):
    first, total = tencent_page(0)
    if not first:
        return []
    rows = {r['code']: r for r in first}
    total = total or 5600
    with ThreadPoolExecutor(workers) as ex:
        for lst, _ in ex.map(tencent_page, list(range(200, total + 200, 200))):
            for r in lst:
                rows[r['code']] = r
    return list(rows.values())


# ---------------- 2. 日K（磁盘缓存，可重建） ----------------
def bars_cached(mcode, target=None):
    """mcode 形如 sh600519。返回 [{date, open, high, low, close, volume}] 升序。

    2026-12-22 修：缓存不能只看 ts 新鲜（1.2 天）——昨日盘后落的缓存到次日 15:33 才 24 小时，
    ts 仍算新鲜，但最后一根K线停在昨天，拿来核今天会全判 no_bar_on_date（漏筛）。
    现要求：ts 新鲜 **且** 缓存最后一根K线日期 ≥ target（目标日）才复用，否则重取。
    """
    os.makedirs(KLINE_DIR, exist_ok=True)
    fp = os.path.join(KLINE_DIR, '%s.json' % mcode)
    if os.path.exists(fp):
        try:
            d = json.load(open(fp, encoding='utf-8'))
            bars = d.get('bars') or []
            fresh = bool(d.get('ts')) and time.time() - d['ts'] < 86400 * 1.2
            covers = (not target) or (bars and str(bars[-1].get('date') or '') >= str(target))
            if fresh and bars and covers:
                return bars
        except Exception:
            pass
    # 对照表（2026-12-19）：百日新高判定日K主源＝新浪，**无回退**；取数失败当天漏筛，不拿别源顶替
    bars = ds.sina_kline(mcode, datalen=140, use_cache=False)
    if not isinstance(bars, list) or len(bars) < 30:
        return []
    try:
        json.dump({'ts': time.time(), 'bars': bars}, open(fp, 'w', encoding='utf-8'))
    except Exception:
        pass
    return bars


def load_bars_only(mcode):
    fp = os.path.join(KLINE_DIR, '%s.json' % mcode)
    if not os.path.exists(fp):
        return []
    try:
        return json.load(open(fp, encoding='utf-8')).get('bars') or []
    except Exception:
        return []


# ---------------- 3. 破百日新高判定 ----------------
def check_candidate(row, target, bars, lookback=1):
    """返回 (hit, reason)。hit 形如 dict，或 None（附不达标原因）。"""
    if not bars:
        return None, 'no_kline'
    kl = [k for k in bars if k['date'] <= target]
    if len(kl) < LOOKBACK_BARS + 5:
        return None, 'listed_short'
    if kl[-1]['date'] != target:
        return None, 'no_bar_on_date'
    hit = None
    for i in range(max(LOOKBACK_BARS, len(kl) - lookback), len(kl)):
        prior_high = max(float(k['high']) for k in kl[i - LOOKBACK_BARS:i])
        if float(kl[i]['high']) > prior_high:
            hit = {'date': kl[i]['date'], 'price': float(kl[i]['high']), 'prior_high': prior_high}
    if not hit:
        return None, 'not_break'
    close = float(kl[-1]['close'])
    prev = float(kl[-2]['close'])
    dd = (hit['price'] - close) / hit['price'] * 100 if hit['price'] else 0
    if dd > DRAWDOWN_MAX:
        return None, 'drawdown_gt_10'
    code = row['code'][2:]
    return {
        'code': code, 'symbol': row['code'], 'name': row['name'],
        'entry_date': hit['date'], 'new_high_date': hit['date'],
        'new_high_price': round(hit['price'], 3),
        'prior_100d_high': round(hit['prior_high'], 3),
        'close': close,
        'change_pct': round((close / prev - 1) * 100, 2) if prev else None,
        'drawdown_pct': round(dd, 2),
        'bars_used': len(kl),
    }, 'ok'


def attach_tags(stocks):
    """补行业与概念。

    主源：东财数据中心（RPT_F10_BASIC_ORGINFO 行业 / RPT_F10_CORETHEME_BOARDTYPE 概念），
          本机实测可用，行业覆盖全市场 23640 条、概念 0.3s/3 只。
    兜底：新浪行业分类（49+84）与概念成分股反查。
    都取不到的写"未核实"，不猜。
    """
    em_ind, em_con = {}, {}
    try:
        em_ind = ds.em_industry_map()
    except Exception:
        em_ind = {}
    try:
        em_con = ds.em_stock_concepts([s['code'] for s in stocks])
    except Exception:
        em_con = {}
    # 对照表（2026-12-19）：池子个股行业/概念主源＝东财，**无回退**，取不到写未核实（不拿新浪顶）
    sina_ind, sina_con = {}, {}
    src = {'industry': 0, 'concepts': 0}
    for s in stocks:
        c = s['code']
        e = em_ind.get(c) or {}
        s['industry'] = e.get('industry') or sina_ind.get(c) or '未核实'
        s['industry_path'] = e.get('industry_path') or ''
        s['industry_csrc'] = e.get('csrc') or ''
        if e.get('industry') or sina_ind.get(c):
            src['industry'] += 1
        cons = em_con.get(c) or [r['name'] for r in (sina_con.get(c) or [])]
        # 全量事实 + 题材清洗两套并存（2026-12-19）：截断会漏题材，全量含通道/指数噪声，
        # 故 concepts=全量留档，concepts_theme=清洗后用于主线匹配与组归属
        s['concepts'] = cf.join_full(cons)
        s['concepts_theme'] = cf.join_theme(cons)
        if cons:
            src['concepts'] += 1
    stocks[0]['_tag_source'] = src if stocks else {}
    return stocks


# ---------------- 4. 池子维护 ----------------
def update_pool(date_str, init=False, workers=20, rebuild=False, verbose=True):
    t0 = time.time()
    target = date_str
    if rebuild:
        snap, snap_by = [], {}
    else:
        snap = tencent_snapshot()
        if verbose:
            print('[1] 腾讯快照 %d 只 %.0fs' % (len(snap), time.time() - t0), flush=True)
        snap_by = {r['code'][2:]: r for r in snap}
        if not target:
            kl = ds.sina_kline('sh600519', datalen=140)
            target = kl[-1]['date'] if isinstance(kl, list) else datetime.date.today().strftime('%Y-%m-%d')

    old = {}
    prev_meta = {}
    if os.path.exists(POOL_FILE) and not init:
        try:
            _prev = json.load(open(POOL_FILE, encoding='utf-8'))
            old = {s['code']: s for s in _prev['stocks']}
            prev_meta = {'added_today': _prev.get('added_today') or [],
                         'kicked_today': _prev.get('kicked_today') or [],
                         'filter_stats': _prev.get('filter_stats') or {},
                         'updated_date': _prev.get('updated_date')}
        except Exception:
            old = {}

    # 候选 = 60日涨幅≥-2% 的预筛结果 ∪ 池内全部成员（池内股不许被预筛漏掉，否则漏踢漏更新高）
    if not rebuild:
        cand, seen = [], set()
        for r in snap:
            v = r.get('zdf_d60')
            try:
                ok = float(v) >= -2
            except Exception:
                ok = True
            if ok:
                cand.append(r)
                seen.add(r['code'][2:])
        forced = [code for code, s in old.items() if code not in seen]
        for code in forced:
            o = old[code]
            cand.append({'code': o.get('symbol') or ds.to_market_code(code),
                         'name': o.get('name') or code})
        if verbose:
            print('[2] 候选 %d 只（预筛 %d + 池内强制 %d）%.0fs'
                  % (len(cand), len(cand) - len(forced), len(forced), time.time() - t0), flush=True)
    else:
        cand = [{'code': s['symbol'], 'name': s['name']} for s in old.values()]

    lookback = 20 if (init or not old) else 1
    reasons = {}
    if rebuild:
        # 重建只刷新行业/概念标签与收盘价，不改池子成员（这是"修标签"，不是"重判"）
        stocks = attach_tags(list(old.values()))
        stocks.sort(key=lambda s: (s['industry'], -(s.get('change_pct') or 0)))
        data = {'updated_date': target or prev_meta.get('updated_date'),
                'total': len(stocks),
                'added_today': prev_meta.get('added_today') or [],
                'kicked_today': prev_meta.get('kicked_today') or [],
                'rule': '破前100日高点进池、回撤>10%踢出、初始池回溯20日；腾讯快照筛候选、新浪日K核实',
                'filter_stats': prev_meta.get('filter_stats') or {},
                'stocks': stocks}
        _dump(POOL_FILE, data)
        save_history(data, [], [])
        if verbose:
            print('[重建] 只刷新标签：池子 %d 只（成员不变）' % len(stocks), flush=True)
        return data, []

    def work(r):
        code = r['code'][2:]
        b = bars_cached(r['code'], target) if not rebuild else load_bars_only(r['code'])
        hit, why = check_candidate(r, target, b, lookback)
        bar = None
        if b:
            kl = [k for k in b if k['date'] <= target]
            if kl and kl[-1]['date'] == target:
                bar = kl[-1]
        return code, hit, why, bar

    fresh = []
    today_bar = {}   # code -> 当日 bar（池内股回撤判定要用当日最高价，不能只吃旧新高）
    with ThreadPoolExecutor(workers) as ex:
        for i, (code, hit, why, bar) in enumerate(ex.map(work, cand), 1):
            reasons[why] = reasons.get(why, 0) + 1
            if bar:
                today_bar[code] = bar
            if hit:
                fresh.append(hit)
            if verbose and i % 400 == 0:
                print('    已核 %d/%d，命中 %d，%.0fs' % (i, len(cand), len(fresh), time.time() - t0), flush=True)
    if verbose:
        print('[3] 破百日新高且回撤≤%.0f%%: %d 只  过滤明细 %s  %.0fs'
              % (DRAWDOWN_MAX, len(fresh), reasons, time.time() - t0), flush=True)

    pool, kicked, suspended = {}, [], []
    for code, s in old.items():
        r = snap_by.get(code) if not rebuild else None
        s['is_new'] = False
        if not r:
            # 停牌/无报价：保留在池，沿用上次收盘，不按 0 算回撤、不踢出
            s['status'] = '停牌/无报价（未核实）'
            s['stale'] = True
            suspended.append(s)
            pool[code] = s
            continue
        s['status'] = '正常'
        s['stale'] = False
        try:
            s['close'] = float(r['zxj'])
            s['change_pct'] = float(r['zdf']) if r.get('zdf') else None
        except Exception:
            pass
        # 当日盘中若创出比记录更高的价，新高价先上移（用最高价口径），再据此算回撤
        _tb = today_bar.get(code)
        try:
            if _tb and float(_tb['high']) > float(s.get('new_high_price') or 0):
                s['new_high_price'] = round(float(_tb['high']), 3)
                s['new_high_date'] = _tb['date']
        except Exception:
            pass
        if s.get('new_high_price') and s.get('close'):
            s['drawdown_pct'] = round((s['new_high_price'] - s['close']) / s['new_high_price'] * 100, 2)
        if (s.get('drawdown_pct') or 0) > DRAWDOWN_MAX:
            kicked.append(s)
        else:
            pool[code] = s

    added, reentered = [], []
    for s in fresh:
        if s['code'] in pool:
            keep_entry = pool[s['code']].get('entry_date')
            pool[s['code']].update(s)
            pool[s['code']]['entry_date'] = keep_entry or s['entry_date']
            pool[s['code']]['status'] = '正常'
            pool[s['code']]['stale'] = False
        else:
            # 不在池 = 新进池，或曾被踢出后再次破新高（允许回池，entry_date 用新的进池日）
            s.setdefault('status', '正常')
            s['reentered'] = s['code'] in {k['code'] for k in kicked}
            pool[s['code']] = s
            added.append(s)
            if s['reentered']:
                reentered.append(s)

    stocks = attach_tags(list(pool.values()))
    stocks.sort(key=lambda s: (s['industry'], -(s.get('change_pct') or 0)))

    # "今日新增"按 entry_date==当日 汇总（同一交易日重跑不会把当天名单刷空），
    # 同日重跑时再并上上一份记录的 added/kicked，保证当天事实不丢。
    _add_codes = [s['code'] for s in stocks if s.get('entry_date') == target]
    _kick_codes = [k['code'] for k in kicked]
    if prev_meta.get('updated_date') == target:
        _add_codes = sorted(set(_add_codes) | set(prev_meta.get('added_today') or []))
        _kick_codes = sorted(set(_kick_codes) | set(prev_meta.get('kicked_today') or []))

    data = {
        'updated_date': target,
        'total': len(stocks),
        'added_today': _add_codes,
        'kicked_today': _kick_codes,
        'suspended_today': [s['code'] for s in suspended],
        'reentered_today': [s['code'] for s in reentered],
        'rule': ('进池：当日最高价>前100交易日最高价（盘中破位即算）；踢出：收盘相对新高价回撤>10%；'
                 '初始池回溯20日，每日增量维护（新高价上移、entry_date不动、停牌保留、踢出后再次破位可回池）'),
        'candidate_rule': '腾讯快照筛候选（60日涨幅≥-2%，仅性能预筛，不改判定）+ 池内成员每日强制全核',
        'filter_stats': reasons,
        'stocks': stocks,
    }
    os.makedirs(DATA, exist_ok=True)
    _dump(POOL_FILE, data)
    save_history(data, kicked, suspended)
    if verbose:
        print('[4] 池子 %s：共 %d 只，今日新增 %d，踢出 %d  %.0fs'
              % (POOL_FILE, len(stocks), len(data['added_today']), len(data['kicked_today']), time.time() - t0), flush=True)
    return data, kicked


# ---------------- 5. 正文与判据包 ----------------


THEME_RELEASE = '2026-12-21'


def theme_dist(stocks, top=12, as_of=None):
    """题材分布：用清洗后的 concepts_theme（common/concept_filter 统一口径），一只股可多属。

    2026-12-21 修：原来取 concepts 全量标签再过 board_rule.is_theme，那份黑名单不含
    趋势股/小盘股/百日新高/HS300_/回购计划，报告里"已剔指数成分/交易机制类标签"与事实不符。
    口径切换按日期闸门：as_of 早于 THEME_RELEASE 时回退老口径，保 12-18 定版报告逐字节不变。
    """
    if as_of and str(as_of) < THEME_RELEASE:
        from common import board_rule as brd
        return brd.theme_counter([(s.get('concepts') or '').split(',') for s in stocks], top=top)
    cnt = {}
    for s in stocks:
        tags = [t for t in (s.get('concepts_theme') or '').split(',') if t and t != '未核实']
        for t in dict.fromkeys(tags):
            cnt[t] = cnt.get(t, 0) + 1
    items = sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))
    return items[:top] if top else items


def save_history(data, kicked, suspended):
    """每日全量存档：data/history/pool/YYYY-MM-DD.json + index.json（可回看任意一天的完整池子）。"""
    hist = os.path.join(DATA, 'history', 'pool')
    os.makedirs(hist, exist_ok=True)
    target = data['updated_date']
    _dump(os.path.join(hist, '%s.json' % target), data)
    idx_fp = os.path.join(hist, 'index.json')
    try:
        idx = json.load(open(idx_fp, encoding='utf-8'))
    except Exception:
        idx = []
    row = {'date': target, 'total': data.get('total'),
           'added': len(data.get('added_today') or []),
           'kicked': len(kicked or []), 'suspended': len(suspended or [])}
    idx = [x for x in idx if x.get('date') != target] + [row]
    idx.sort(key=lambda x: x.get('date') or '')
    _dump(idx_fp, idx)
    return os.path.join(hist, '%s.json' % target)


def by_industry(stocks):
    groups = {}
    for s in stocks:
        groups.setdefault(s.get('industry') or '未核实', []).append(s)
    # 未核实放最后，其他按家数降序
    items = [(g, v) for g, v in groups.items() if g != '未核实']
    items.sort(key=lambda kv: -len(kv[1]))
    if groups.get('未核实'):
        items.append(('未核实', groups['未核实']))
    return items


def render_md(data, kicked=None):
    stocks = data['stocks']
    fmt = lambda v, unit='': ('%.2f%s' % (v, unit)) if isinstance(v, (int, float)) else '未核实'
    pct = lambda v: ('%+.2f%%' % v) if isinstance(v, (int, float)) else '未核实'
    L = ['## 百日新高池（%s）' % data['updated_date'], '',
         '口径：破前 100 日高点进池、回撤 >10%% 踢出（自定口径，非开盘啦）。'
         '共 **%d** 只，今日新增 **%d** 只，今日踢出 **%d** 只。'
         % (len(stocks), len(data.get('added_today') or []), len(data.get('kicked_today') or [])), '']
    fs = data.get('filter_stats') or {}
    if fs:
        miss = {k: v for k, v in fs.items() if k != 'ok'}
        L.append('筛取口径：候选 %d 只 → 命中 %d 只；未命中原因 %s（上市不足 = K 线不足 105 根，不硬算）。'
                 % (sum(fs.values()), len(stocks),
                    '、'.join('%s %d' % (k, v) for k, v in sorted(miss.items(), key=lambda x: -x[1])) or '无'))
        L.append('')
    groups = by_industry(stocks)
    # 行业分布 + 概念分布（两个字段分开统计，不混用）
    L.append('**行业分布**（东财 EM2016 一级）：%s。' % '、'.join('%s%d只' % (g, len(v)) for g, v in groups[:12]))
    L.append('')
    top_con = theme_dist(stocks, as_of=data.get('updated_date'))
    if top_con:
        L.append('**题材分布**（东财概念板块，剔除指数成分/交易机制类标签，一只股可多属，只列前12）：%s。'
                 % '、'.join('%s%d只' % (k, v) for k, v in top_con))
        L.append('')
    if kicked:
        L.append('今日踢出（收盘相对新高价回撤 >10%%）：%s。'
                 % '、'.join('%s%s（回撤%.1f%%）' % (s['name'], s['code'], s.get('drawdown_pct') or 0)
                            for s in kicked))
        L.append('')
    if data.get('suspended_today'):
        sus = [s for s in stocks if s.get('status', '').startswith('停牌')]
        L.append('停牌/无报价（保留在池、未核实）：%s。'
                 % '、'.join('%s%s' % (s['name'], s['code']) for s in sus))
        L.append('')
    for g, arr in groups:
        L.append('**【%s】%d 只**' % (g, len(arr)))
        L.append('')
        for s in arr:
            tag = ''
            if s.get('entry_date') == data['updated_date']:
                tag += ' **今日新增**'
            if s.get('reentered'):
                tag += ' **回池**'
            if (s.get('status') or '').startswith('停牌'):
                tag += ' **停牌/未核实**'
            L.append('- %s %s｜行业 %s｜概念 %s｜收盘 %s｜涨跌 %s｜新高 %s(%s)｜回撤 %s｜进池 %s%s'
                     % (s['name'], s['code'], s.get('industry') or '未核实',
                        s.get('concepts') or '未核实', fmt(s.get('close')), pct(s.get('change_pct')),
                        fmt(s.get('new_high_price')), s.get('new_high_date'),
                        fmt(s.get('drawdown_pct'), '%'), s.get('entry_date'), tag))
        L.append('')
    L.append('*池子只作趋势核心观察，不构成买入信号；新高股在退潮期最容易成为最后一棒。*')
    return '\n'.join(L)


def render_email_html(data, kicked=None):
    """池子邮件 HTML 表格版：一表列全部池子股，行业列同行业 rowspan 合并。

    字段：代码 名称 行业 概念 收盘价 涨跌幅 新高价 回撤 进池日期（照用户文档定版）。
    """
    import html as _html
    stocks = data['stocks']
    groups = by_industry(stocks)
    esc = lambda v: _html.escape(str(v if v not in (None, '') else '未核实'))
    num = lambda v: ('%.2f' % v) if isinstance(v, (int, float)) else '未核实'
    pctv = lambda v: ('%+.2f%%' % v) if isinstance(v, (int, float)) else '未核实'
    th = ('border:1px solid #bbb;padding:5px 3px;background:#eef1f5;font-weight:600;'
          'text-align:center;word-break:break-all;font-size:12px')
    td = 'border:1px solid #ccc;padding:3px;vertical-align:top;word-break:break-all'
    tdc = td + ';text-align:center'
    widths = [9, 13, 10, 26, 8, 8, 8, 8, 10]
    head = ''.join('<th style="%s;width:%d%%">%s</th>' % (th, w, h) for h, w in
                   zip(['行业', '代码', '名称', '概念', '收盘价', '涨跌幅', '新高价', '回撤', '进池日期'], widths))
    rows = []
    for g, arr in groups:
        for i, s in enumerate(arr):
            cells = []
            if i == 0:
                cells.append('<td rowspan="%d" style="%s;background:#f7f9fb"><b>%s</b><br>%d只</td>'
                             % (len(arr), td, esc(g), len(arr)))
            name = esc(s.get('name'))
            if s.get('entry_date') == data['updated_date']:
                name += '<br><b style="color:#c0392b">今日新增</b>'
            if s.get('status', '').startswith('停牌'):
                name += '<br><span style="color:#888">停牌/未核实</span>'
            if s.get('reentered'):
                name += '<br><b>回池</b>'
            cells += ['<td style="%s">%s</td>' % (tdc, esc(s.get('code'))),
                      '<td style="%s"><b>%s</b></td>' % (td, name),
                      '<td style="%s">%s</td>' % (td, esc(s.get('concepts'))),
                      '<td style="%s">%s</td>' % (tdc, num(s.get('close'))),
                      '<td style="%s">%s</td>' % (tdc, pctv(s.get('change_pct'))),
                      '<td style="%s">%s</td>' % (tdc, num(s.get('new_high_price'))),
                      '<td style="%s">%s</td>' % (tdc, num(s.get('drawdown_pct')) + '%'),
                      '<td style="%s">%s</td>' % (tdc, esc(s.get('entry_date')))]
            rows.append('<tr>' + ''.join(cells) + '</tr>')
    kicked = kicked or []
    kick_line = ('<p style="color:#c0392b">今日踢出（回撤&gt;10%%）：%s</p>'
                 % '、'.join('%s%s' % (esc(s['name']), esc(s['code'])) for s in kicked)) if kicked else ''
    return ('<div style="font-family:sans-serif;font-size:13px;line-height:1.6;color:#222">'
            '<p><b>百日新高池 %s</b>：共 <b>%d</b> 只，今日新增 <b>%d</b> 只，今日踢出 <b>%d</b> 只。</p>'
            '<p>口径：当日最高价破前100交易日最高价进池、收盘相对新高价回撤&gt;10%%踢出；自定口径，非开盘啦。'
            '行业＝东财EM2016，概念＝东财概念板块，两个字段分开标注。</p>%s'
            '<table style="border-collapse:collapse;width:100%%;table-layout:fixed;font-size:11px">'
            '<thead><tr>%s</tr></thead><tbody>%s</tbody></table>'
            '<p style="color:#888">池子只作趋势核心观察，不构成投资建议。</p></div>'
            % (esc(data['updated_date']), len(stocks), len(data.get('added_today') or []),
               len(data.get('kicked_today') or []), kick_line, head, ''.join(rows)))


def save_snapshot(data, kicked, md_text):
    os.makedirs(PREP, exist_ok=True)
    d = data['updated_date']
    fp_json = os.path.join(PREP, 'new_high_pool_%s.json' % d)
    fp_md = os.path.join(PREP, 'new_high_pool_%s.md' % d)
    slim = {
        'updated_date': d, 'total': data['total'],
        'added_today': data['added_today'], 'kicked_today': data['kicked_today'],
        'rule': data['rule'], 'filter_stats': data.get('filter_stats'),
        'industry_dist': {g: len(v) for g, v in by_industry(data['stocks'])},
        'stocks': [{k: s.get(k) for k in ('code', 'name', 'industry', 'concepts', 'close',
                                          'change_pct', 'new_high_date', 'new_high_price',
                                          'drawdown_pct', 'entry_date')} for s in data['stocks']],
        'kicked': [{k: s.get(k) for k in ('code', 'name', 'industry', 'close', 'new_high_price',
                                          'drawdown_pct')} for s in (kicked or [])],
    }
    json.dump(slim, open(fp_json, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    open(fp_md, 'w', encoding='utf-8').write(md_text)
    return fp_json, fp_md


def _dump(path, obj, indent=1):
    """原子落盘：先写 .tmp 再 os.replace，避免跑一半被杀把主池子写成半截 JSON。"""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _guard_date(target):
    """非交易日/未来日期不跑：避免把空数据写进主池子和历史存档。"""
    import datetime as _dt
    t = _dt.date(*map(int, target.split('-')))
    if t > _dt.date.today():
        print('[拒绝] %s 是未来日期（今天 %s），不跑。' % (target, _dt.date.today()))
        return False
    if t.weekday() >= 5:
        print('[拒绝] %s 是周末（%s），不跑。' % (target, '周六日'[t.weekday() - 5]))
        return False
    return True


def main():
    ap = argparse.ArgumentParser(description='百日新高池：破100日新高进池、回撤>10%踢出')
    ap.add_argument('--date', help='目标交易日（默认取最新K线日）')
    ap.add_argument('--init', action='store_true', help='首次建池：回溯最近20个交易日')
    ap.add_argument('--rebuild', action='store_true', help='用已缓存K线重建，不请求网络')
    ap.add_argument('--workers', type=int, default=20)
    ap.add_argument('--no-email', action='store_true')
    ap.add_argument('--limit', type=int, help='只核前 N 只候选（调试用）')
    args = ap.parse_args()
    if args.date and not args.rebuild and not _guard_date(args.date):
        return

    data, kicked = update_pool(args.date, init=args.init, workers=args.workers,
                               rebuild=args.rebuild)
    md = render_md(data, kicked)
    fp_json, fp_md = save_snapshot(data, kicked, md)
    print('[判据包]', fp_json)
    print('[正文]', fp_md)
    print(md[:1200])

    if not args.no_email and os.environ.get('JINGJIA_NO_EMAIL') != '1':
        try:
            from common import mailer
            # 池子邮件按用户定版：HTML 表格版（一表、行业列合并、列全部池子股），其余报告仍文字版
            html_body = render_email_html(data, kicked)
            mailer.send_text('百日新高池 %s' % data['updated_date'], md, html_body=html_body)
        except Exception as e:
            print('[邮件] 跳过:', e)


if __name__ == '__main__':
    main()
