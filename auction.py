# -*- coding: utf-8 -*-
"""
竞价执行模块 —— 当日 09:19~09:26 运行（分时采样）
用法：
  python3 auction.py sample --stage 0920   # 09:20:00 采第一档
  python3 auction.py sample --stage 0924   # 09:24:00 采第二档
  python3 auction.py sample --stage 092430 # 09:24:30 采第三档
  python3 auction.py collect               # 09:25:15 抓指数/开盘价/三池等终态（起跑定版）
  python3 auction.py report                # 汇总生成竞价结论报告

采样文件：data/prep/auction_samples_<日期>.json
数据源优先级：同花顺竞价快照（语义明确、字段最全）→ 腾讯（交叉校验 + 快速兜底）
→ 新浪（仅补缺，强制 2.5 秒超时、1 次重试，防止被限频时白等 18 秒）。
每只股票都记录来源与校验结果；取不到或不一致写"未核实"，不编造。

时间约束：集合竞价可操作窗口只有 09:20~09:25 共 5 分钟，
本模块每个档位的取数预算为 6 秒（超预算即接受已有数据并标记，绝不硬等）。
"""
from common import prior as _prior
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import os
import subprocess
import re
import sys
import json
import time
import argparse
import datetime
import threading
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import datasource as ds
from common import ths_source as ths
from common import volref

HERE = os.path.dirname(os.path.abspath(__file__))
PREP_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))
REPORT_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'reports'))

def to_shares(v, src):
    """竞价匹配量统一归一为「股」。

    实测（2026-12-19，000586 汇源通信 12-18）：
      同花顺 auction_volume = 62288 → 手（×100＝622.88万股，×12.38＝77112544 与 auction_amount 完全对齐）
      腾讯  qt.gtimg volume = 477116 → 手（×100＝47711634 股，与新浪/同花顺日K一致）
      新浪  quotes.sina.cn volume = 47711634 → 股
    三源塞进同一字段时若不归一，会差 100 倍，抢筹量能判断直接被误导。
    """
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if src in ('同花顺', '腾讯(兜底)', '腾讯'):
        return int(round(f * 100))
    return int(round(f))


def shares_src(src):
    """该来源的原始量单位（用于报告标注，不改取值）。"""
    return '手' if src in ('同花顺', '腾讯(兜底)', '腾讯') else '股'


# 竞价涨停的首封时间阈值（HHMMSS 整数）。东财对集合竞价封死的票统一记 092500，
# 09:25:01~09:29:59 之间基本不会出现第二档值，所以这个阈值等价于"fbt 是否落在竞价档"。
SEAL_CUTOFF = 92515

STAGE_TIME = {'0920': '09:20:00', '0924': '09:24:00', '092430': '09:24:30'}
STAGE_DEADLINE = {'0920': '09:20:30', '0924': '09:24:30', '092430': '09:25:00'}
STAGE_BUDGET = 6.0        # 每档取数预算（秒），5 分钟窗口内三档共用
SINA_TIMEOUT = 2.5        # 新浪兜底的硬超时
SINA_RETRIES = 1


def today_str():
    return datetime.date.today().strftime('%Y-%m-%d')


def prep_path(date_str):
    # 预备文件以 for_date = 今日 命名
    return os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % date_str)


def sample_path(date_str):
    return os.path.join(PREP_DIR, 'auction_samples_%s.json' % date_str)


def load_prep(date_str):
    fp = prep_path(date_str)
    if not os.path.exists(fp):
        raise FileNotFoundError('预备文件不存在：%s（请先运行收盘复盘 bash run.sh review <复盘日>）' % fp)
    return json.load(open(fp, encoding='utf-8'))


def all_codes(prep):
    codes, names = [], {}
    for g in prep['groups']:
        for s in g['stocks']:
            ths = s.get('thscode') or ds.to_thscode(s['code'])
            codes.append(ths)
            names[ths] = s['name']
    return list(dict.fromkeys(codes)), names


def in_auction_window(dt=None):
    """是否处于集合竞价窗口（09:15~09:25:59）。窗外采样的指示价不是竞价轨迹，按规则作废。"""
    dt = dt or datetime.datetime.now()
    return dt.hour == 9 and 15 <= dt.minute <= 25


def do_sample(date_str, stage):
    """采一档竞价指示价+匹配量。

    时间预算优先：同一档位内按 同花顺 → 腾讯 → 新浪 的顺序取数；同花顺有价即以同花顺为准，
    每个环节都受秒级预算约束，超预算立即接受已有结果并标记，
    因为 09:20~09:25 只有 5 分钟，等不起。
    """
    prep = load_prep(date_str)
    codes, names = all_codes(prep)
    now = datetime.datetime.now()
    if not in_auction_window(now):
        print('[警告] 当前 %s 不在集合竞价窗口(09:15~09:25)，本档采样只作留档、'
              '按规则不会被用于竞价上跳判定' % now.strftime('%H:%M:%S'))

    t_start = time.perf_counter()
    ths_map = {}
    ths_ms = None
    if ths.has_key():
        raw = ths.auction_snapshot(codes, stage='live')
        ths_ms = (time.perf_counter() - t_start) * 1000
        if raw:
            ths_map = raw
        else:
            print('  [同花顺] 取数失败：%s' % (ths.last_error() or '未知'))

    def _ths_of(code):
        return ths_map.get(ths.to_ths_code(code)) or {}

    # 数据源分工（2026-12-19 用户定版）：竞价采样与开盘价＝同花顺主源、新浪回退；
    # 腾讯只用于百日新高候选的价格预筛，**不参与竞价价格**，这里不再取用。
    tencent = {}
    ten_ms = 0
    pending = [c for c in codes if not _ths_of(c).get('auction_price')]
    spent = time.perf_counter() - t_start
    sina = {}
    sina_used = False
    if pending and spent < STAGE_BUDGET:
        sina = ds.sina_quotes(pending, timeout=SINA_TIMEOUT, retries=SINA_RETRIES)
        sina_used = True

    snap = {
        'stage': stage,
        'scheduled_time': STAGE_TIME.get(stage, ''),
        'deadline': STAGE_DEADLINE.get(stage, ''),
        'actual_time': now.strftime('%Y-%m-%d %H:%M:%S'),
        'data': {},
    }
    counts = {'同花顺': 0, '腾讯(兜底)': 0, '新浪(补缺)': 0, '未核实': 0, '同花顺(差异提示)': 0}
    conflict_names = []
    for code in codes:
        mc = ds.to_market_code(code)
        h = _ths_of(code)
        t = tencent.get(mc) if isinstance(tencent, dict) else None
        s = sina.get(mc) if isinstance(sina, dict) else None

        h_price = h.get('auction_price') or 0
        h_prev = h.get('pre_close_price') or 0
        t_price = (t or {}).get('price') or 0
        t_prev = (t or {}).get('prev_close') or 0
        s_price = (s or {}).get('price') or 0
        s_prev = (s or {}).get('prev_close') or 0

        src, price, prev, matched, matched_raw = '未核实', None, None, None, None
        extra = {}
        cross = None

        if h_price and h_prev:
            price, prev, src = h_price, h_prev, '同花顺'
            matched_raw = h.get('auction_volume')      # 同花顺竞价量为「手」，最后统一归一为股
            extra = {
                'unmatched_volume': h.get('auction_unmatched'),
                'volume_ratio': h.get('auction_volume_ratio'),
                'turnover_pct': h.get('auction_turnover_pct'),
                'yesterday_ratio_pct': h.get('auction_yesterday_ratio_pct'),
            }
            # 与腾讯交叉校验：只做旁证记录，不改取值——竞价环节价格一律以同花顺为准
            # 只在竞价窗口内校验——收盘后腾讯的 price 是收盘价，跟竞价价本来就不是一个东西
            if t_price and in_auction_window(now) and t_price != t_prev:
                diff = abs(price - t_price) / price * 100
                cross = {'source': '腾讯', 'price': t_price, 'diff_pct': round(diff, 2)}
                if diff > 2.0:
                    cross['conflict'] = True
                    counts['同花顺(差异提示)'] = counts.get('同花顺(差异提示)', 0) + 1
                    conflict_names.append(names[code])
        elif t_price and t_prev:
            price, prev, src = t_price, t_prev, '腾讯(兜底)'
            matched_raw = t.get('volume')
            if s_price:
                cross = {'source': '新浪', 'price': s_price,
                         'diff_pct': round(abs(price - s_price) / price * 100, 2)}
        elif s_price and s_prev:
            price, prev, src = s_price, s_prev, '新浪(补缺)'
            matched_raw = s.get('volume')

        # 匹配量统一归一为「股」，另存原始值与原始单位，避免手/股混用导致 100 倍误差
        matched = to_shares(matched_raw, src)
        if src == '同花顺':
            extra['matched_amount'] = h.get('auction_amount')      # 元，接口口径
            extra['unmatched_volume'] = to_shares(h.get('auction_unmatched'), '同花顺')

        ind_pct = h.get('auction_pct') if src == '同花顺' and h.get('auction_pct') is not None \
            else (round((price / prev - 1) * 100, 2) if price and prev else None)

        counts[src] = counts.get(src, 0) + 1
        snap['data'][code] = {
            'name': names[code], 'source': src,
            'indicative_price': price, 'indicative_pct': ind_pct,
            'matched_volume': matched, 'matched_volume_unit': '股',
            'matched_volume_raw': matched_raw,
            'matched_volume_raw_unit': shares_src(src) if src != '未核实' else None,
            'prev_close': prev,
            'cross_check': cross, **extra,
        }

    snap['elapsed_sec'] = round(time.perf_counter() - t_start, 2)
    snap['source_counts'] = counts
    snap['modules'] = {
        'ths_ms': round(ths_ms) if ths_ms is not None else None,
        'tencent_ms': round(ten_ms) if ten_ms else None,
        'sina_called': sina_used,
        'sina_codes': len(pending) if sina_used else 0,
        'budget_sec': STAGE_BUDGET,
        'over_budget': snap['elapsed_sec'] > STAGE_BUDGET,
    }

    sp = sample_path(date_str)
    if os.path.exists(sp):
        allsnap = json.load(open(sp, encoding='utf-8'))
    else:
        allsnap = {'date': date_str, 'stages': {}}
    allsnap['stages'][stage] = snap
    json.dump(allsnap, open(sp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)

    print('[%s档] 采样完成：%d/%d 只有效，耗时 %.2fs（预算 %.0fs），时间 %s' % (
        stage, len(codes) - counts['未核实'], len(codes),
        snap['elapsed_sec'], STAGE_BUDGET, snap['actual_time']))
    print('        来源分布：%s' % {k: v for k, v in counts.items() if v})
    if conflict_names:
        print('        [旁证] %d 只同花顺与腾讯价差超 2%%（%s），按同花顺口径取价，仅记录不降级' % (
            len(conflict_names), '、'.join(conflict_names[:5])))


def one_word_assist(ths, stock_name, group, lu_items, sina_open, limit_pct):
    """
    一字助攻判定（文档口径）：
      - 同板块、身位低于龙头的小弟，竞价顶一字涨停即算
      - 首板/2板/3板都算；龙头自身不算；同高度梯队/卡位不算
      - 一字打开后回封质量打折另注
    返回 (是否一字, 板级描述) 或 None
    """
    mc = ds.to_market_code(ths)
    o = sina_open.get(mc, {})
    op = o.get('open') or 0
    prev = o.get('prev_close') or 0
    if not op or not prev:
        return None
    limit_price = round(prev * (1 + limit_pct / 100.0), 2)
    is_one_word = abs(op - limit_price) < 0.02 and op >= prev  # 开盘即涨停价
    if not is_one_word:
        return None
    # 身位：用预备文件里的连板数判断，≤龙头-1
    prior_lbc = 0
    for g_src in [group]:
        for s in g_src.get('stocks', []):
            if s.get('name') == stock_name:
                prior_lbc = _prior.lianban(s.get('prior_state'))
    board_desc = ('%d板' % (prior_lbc + 1)) if prior_lbc > 0 else '首板'
    return True, board_desc


def do_collect(date_str):
    """09:25:15 抓终态：三池、指数、新浪快照、同花顺开盘价并发抓取（起跑定版 2026-12-19）。

    起跑定版 09:25:15。2026-12-19 修：原先三池排在"逐只同花顺日K开盘价"之后串行执行，
    30~60 只观察股（每只一次行情请求，限频还要补一轮）要 12 秒以上，三池实测 09:25:37 才落袋，
    fbt ≤ 09:25:15 的竞价涨停判定因此会漏掉后封的票。现在三池最先同步取，随后指数/新浪/开盘价并发。
    """
    t0 = time.perf_counter()
    _t_run = datetime.datetime.now()          # collect 真实起跑钟点（报告要拿它和落袋钟点对照）
    prep = load_prep(date_str)
    codes, names = all_codes(prep)
    ymd = date_str.replace('-', '')
    timeline = {'起跑时刻': _t_run.strftime('%H:%M:%S'),
                '读预备_ms': round((time.perf_counter() - t0) * 1000)}
    # === 并发取数（2026-12-19 修：三池不再排在逐只开盘价之后）===
    # 三池（涨停/炸板/跌停）优先级最高：09:25:15 起跑，必须最先落袋（约 0.7 秒），
    # 否则首封判定（fbt ≤ 92515）会被逐只日K拖到 09:25:30 之后。

    def _grab_idx():
        return ds.sina_quotes(list(prep['indices'].values()), timeout=SINA_TIMEOUT, retries=SINA_RETRIES)

    def _grab_sina_all():
        return ds.sina_quotes(codes, timeout=SINA_TIMEOUT, retries=SINA_RETRIES)

    def _grab_pools():
        lu_, lu_t, e1_ = ds.em_limit_up(ymd)
        lb_, lb_t, e2_ = ds.em_limit_break(ymd)
        ld_, ld_t, e3_ = ds.em_limit_down(ymd)
        timeline['三池完成_ms'] = round((time.perf_counter() - t0) * 1000)
        timeline['三池完成时刻'] = datetime.datetime.now().strftime('%H:%M:%S')
        return (lu_ or [], lu_t, lb_ or [], lb_t, ld_ or [], ld_t,
                [x for x in (e1_, e2_, e3_) if x])

    def _grab_klines(codelist):
        res, lock = {}, threading.Lock()

        def one(c):
            try:
                k = ths.daily_kline(ths.to_ths_code(c), date_str, date_str)
            except Exception:
                k = None
            if k and (k[0] or {}).get('open'):
                with lock:
                    res[c] = float(k[0]['open'])

        with ThreadPoolExecutor(max_workers=5) as ex2:   # 同花顺逐只日K，5 线程并发
            list(ex2.map(one, codelist))
        return res

    # ① 三池先同步取（实测三个请求合计 0.3~1.2 秒）：落袋后才做后面的活，
    #    这样 09:25:15 起跑、09:25:16 前就有三池，绝不会被个股行情拖到 09:25:25 之后。
    lu, lu_total, lb, lb_total, ld, ld_total, _pool_errs = _grab_pools()

    # ② 指数与新浪快照并发（它们慢，但不影响三池已落袋）
    _ex = ThreadPoolExecutor(max_workers=2)
    _f_idx = _ex.submit(_grab_idx)
    _f_sina = _ex.submit(_grab_sina_all)

    # ③ 开盘价：同花顺批量快照一次取完（0.4~0.5 秒，实测与逐只日K完全一致 41/41），
    #    缺的才逐只日K补（并发）。原先"全量逐只日K"要 12 秒以上，是三池被推迟的主因。
    ths_opens = {}
    if ths.has_key():
        _batch = ths.price_snapshot(codes) or {}
        for _c in codes:
            _v = _batch.get(ths.to_ths_code(_c)) or {}
            if _v.get('open_price'):
                ths_opens[_c] = float(_v['open_price'])
        timeline['开盘价批量完成_ms'] = round((time.perf_counter() - t0) * 1000)
        _still0 = [c for c in codes if c not in ths_opens]
        if _still0:
            ths_opens.update(_grab_klines(_still0))
        still = [c for c in codes if c not in ths_opens]
        if still:
            time.sleep(1.0)
            ths_opens.update(_grab_klines(still))
        timeline['开盘价完成_ms'] = round((time.perf_counter() - t0) * 1000)

    idx_q = _f_idx.result()
    sina = _f_sina.result()
    _ex.shutdown(wait=True)

    idx_out = {}
    for name, code in prep['indices'].items():
        q = idx_q.get(ds.to_market_code(code)) if isinstance(idx_q, dict) else None
        # 注意：限频时新浪会返回 open=0 的空壳，不能拿 0 去算涨跌幅（会得到 -100%）。
        if q and isinstance(q, dict) and q.get('prev_close') and q.get('open'):
            idx_out[name] = {
                'open': q['open'], 'prev_close': q['prev_close'],
                'open_pct': round((q['open'] / q['prev_close'] - 1) * 100, 2),
            }
        else:
            idx_out[name] = {'open': None, 'open_pct': None, '_note': '未核实'}
    # 指数只认新浪（2026-12-19 用户定版）；新浪限频/空壳就写未核实，不拿别源顶替，避免算出 -100%
    for n, v in idx_out.items():
        if v.get('open') is None:
            v['_src'] = '未核实（新浪缺数，指数不跨源顶替）'

    # 同花顺终态快照：补前收（新浪 403/限频时不能没有基准）并给开盘价兜底
    h_prev_map, h_open_fb, h_vol_map = {}, {}, {}
    if ths.has_key():
        final_snap = ths.auction_snapshot(codes, stage='final') or {}
        for code_ in codes:
            v = final_snap.get(ths.to_ths_code(code_)) or {}
            pc = v.get('pre_close_price')
            if pc:
                h_prev_map[code_] = float(pc)
            op_fb = v.get('auction_price') or v.get('open_price')
            if op_fb:
                h_open_fb[code_] = float(op_fb)
            _mv = to_shares(v.get('auction_volume'), '同花顺')
            if _mv:
                h_vol_map[code_] = _mv      # 09:25 终态竞价匹配量，已归一为「股」
    provisional = False
    if h_open_fb:
        for code_ in codes:
            if code_ not in ths_opens and code_ in h_open_fb:
                ths_opens[code_] = h_open_fb[code_]
                provisional = True

    # 腾讯不参与开盘价（同花顺主源、新浪回退）；缺数就写未核实
    tencent = {}

    open_out = {}
    open_check = {'checked': 0, 'match': 0, 'mismatch': [],
                  'source': '同花顺 auction/snapshot final（未定版）' if provisional else '同花顺 daily_kline open',
                  'provisional': provisional}
    for code_ in codes:
        mc = ds.to_market_code(code_)
        q = sina.get(mc) if isinstance(sina, dict) else None
        t = tencent.get(mc) if isinstance(tencent, dict) else None
        s_open = (q or {}).get('open') or 0
        s_prev = (q or {}).get('prev_close') or 0
        t_open = (t or {}).get('open') or 0
        t_prev = (t or {}).get('prev_close') or 0
        h_open = ths_opens.get(code_) or 0

        if h_open:
            op, prev, src = h_open, (s_prev or t_prev or h_prev_map.get(code_) or 0), '同花顺'
            extra = {'price': (q or {}).get('price') or (t or {}).get('price'),
                     'amount': (q or {}).get('amount'), 'time': (q or {}).get('time')}
        elif s_open and s_prev:
            op, prev, src = s_open, s_prev, '新浪(兜底)'
            extra = {'price': (q or {}).get('price'), 'amount': (q or {}).get('amount'),
                     'time': (q or {}).get('time')}
        elif t_open and t_prev:
            op, prev, src = t_open, t_prev, '腾讯(兜底)'
            extra = {'price': (t or {}).get('price'), 'amount': None,
                     'time': (t or {}).get('time')}
        else:
            open_out[code_] = {'name': names[code_], 'open': None, 'open_pct': None, '_note': '未核实'}
            continue

        open_out[code_] = {
            'name': names[code_], 'open': op, 'prev_close': prev,
            'open_pct': round((op / prev - 1) * 100, 2) if prev else None,
            '_src': src, **extra,
        }
        # 以同花顺为基准，用新浪/腾讯做旁证（只记录差异，不改取值）
        if h_open and (s_open or t_open):
            w_val, w_src = (s_open, '新浪') if s_open else (t_open, '腾讯')
            open_check['checked'] += 1
            open_check.setdefault('by_src', {})
            open_check['by_src'][w_src] = open_check['by_src'].get(w_src, 0) + 1
            if abs(w_val - h_open) < 0.005:
                open_check['match'] += 1
            elif len(open_check['mismatch']) < 10:
                open_check['mismatch'].append({
                    'name': names[code_], 'ths': h_open, 'src': w_src, 'price': w_val})

    _annotate_opens(open_out, date_str, h_vol_map)

    # 对照表（2026-12-19）：开盘价主源同花顺、新浪逐只回退，**大面积回退要标注**
    _fb = (open_check.get('by_src') or {}).get('新浪', 0)
    _tt = max(open_check.get('checked') or 0, 1)
    open_check['fallback'] = _fb
    open_check['fallback_pct'] = round(_fb / _tt * 100, 1)
    open_check['large_fallback'] = bool(_fb >= 10 or (_fb / _tt) >= 0.2)
    if open_check['large_fallback']:
        open_check['note'] = ('开盘价大面积回退新浪：%d/%d（%.1f%%），本次开盘价以新浪为准，'
                              '与同花顺口径可能不一致，已在报告中标注' % (_fb, _tt, open_check['fallback_pct']))

    # 三大池：已在函数开头并发取回（见 _grab_pools），这里不再重复请求
    timeline['总耗时_ms'] = round((time.perf_counter() - t0) * 1000)
    # 竞价涨停：首次封板<=09:25:15（fbt 是 HHMMSS 整数，东财竞价封死统一记 092500）
    auction_lu = [x for x in lu if (x.get('first_seal') or 999999) <= SEAL_CUTOFF]
    seal_split = _seal_split(open_out, auction_lu)
    auction_ld = [x for x in ld if x.get('code')]  # 跌停池，结合开盘价判一字在报告里做
    coll = {
        'date': date_str,
        'captured_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'indices': idx_out,
        'opens': open_out,
        'open_check': open_check,
        'auction_limit_up': auction_lu,
        'auction_limit_up_total': len(auction_lu),
        'auction_seal_split': {
            'counts': {k: len(v) for k, v in seal_split.items()},
            'one_word': seal_split['一字'],
            'broken': seal_split['虚封'],
            'unknown': seal_split['未核实'],
            '_rule': '一字=开盘价(09:25撮合价)==涨停价；fbt≤092515 只算触板，撮合价低于涨停价记虚封',
        },
        'limit_up_total': lu_total,
        'limit_break_total': lb_total,
        'limit_down_total': ld_total,
        'limit_down': auction_ld,
        'timeline': timeline,
        '_errors': _pool_errs,
    }
    # 两处扫描（复盘外异动、概念板块层）改异步补写（2026-12-19 用户批准）：
    # 核心三池/指数/开盘价先落盘，扫描交后台子进程写回同一文件，报告读不到就写"未核实"，
    # 绝不让扫描再拖住 09:25:15 起跑后的落袋与推送。
    coll['scan_status'] = 'pending'
    cp = os.path.join(PREP_DIR, 'collect_%s.json' % date_str)
    _write_json_atomic(cp, coll)
    print('[终态抓取] %s（三池/指数/开盘价已落盘）' % coll['captured_at'])
    print('  指数:', {k: v['open_pct'] for k, v in idx_out.items()})
    print('  竞价涨停 %d 只 / 全日涨停 %s / 炸板 %s / 跌停 %s' % (
        len(auction_lu), lu_total, lb_total, ld_total))
    _spawn_scan(date_str)
    if open_check['checked']:
        print('  开盘价核对(同花顺为基准): 核对 %d 只，与新浪/腾讯一致 %d 只%s' % (
            open_check['checked'], open_check['match'],
            '，不一致 %d 只' % len(open_check['mismatch']) if open_check['mismatch'] else ''))
    if coll['_errors']:
        print('  [警告]', coll['_errors'])
    return coll


def _write_json_atomic(path, obj):
    """先写 .tmp 再 os.replace：读侧不会读到半截 JSON。"""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _sandbox_args():
    """把测试参数原样传给子进程，避免后台扫描写进正式 data/prep。"""
    av = list(sys.argv[1:])
    keep = []
    for i, a in enumerate(av):
        if a in ('--dry-run', '--test'):
            keep.append(a)
        elif a == '--test-tag' and i + 1 < len(av):
            keep += ['--test-tag', av[i + 1]]
    return keep


def _spawn_scan(date_str):
    """起一个脱离的后台进程做两处扫描，主进程立刻返回，不阻塞落袋与推送。"""
    log = os.path.join(PREP_DIR, 'scan_%s.log' % date_str)
    cmd = [sys.executable, os.path.abspath(__file__), 'scan', '--date', date_str] + _sandbox_args()
    try:
        with open(log, 'a', encoding='utf-8') as fh:
            subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT,
                             start_new_session=True, cwd=os.path.dirname(os.path.abspath(__file__)))
        print('  复盘外/板块扫描已转后台补写（不影响上面已落盘的三池与开盘价）')
    except Exception as e:
        print('  [警告] 后台扫描启动失败: %s（报告将标未核实）' % e)


def do_scan(date_str):
    """后台补写两处扫描：复盘外竞价异动 + 概念板块层。只补字段，不动已落盘的核心取数。"""
    cp = os.path.join(PREP_DIR, 'collect_%s.json' % date_str)
    if not os.path.exists(cp):
        print('[扫描] 缺少 %s，无法补写' % cp)
        return
    coll = json.load(open(cp, encoding='utf-8'))
    prep = load_prep(date_str)
    t0 = time.perf_counter()
    try:
        coll['offlist'] = scan_offlist(prep, coll)
    except Exception as e:
        coll['offlist'] = {'scanned': 0, 'items': [], 'note': '复盘外扫描失败: %s' % e}
    try:
        coll['boards'] = scan_boards(prep, coll, coll.get('auction_limit_up'))
    except Exception as e:
        coll['boards'] = {'ok': False, 'note': '板块扫描失败: %s' % e}
    # 重读一次再合并，防止主进程在扫描期间又落过盘（理论上不会，但读-改-写要保守）
    try:
        latest = json.load(open(cp, encoding='utf-8'))
        latest['offlist'] = coll['offlist']
        latest['boards'] = coll['boards']
        coll = latest
    except Exception:
        pass
    coll['scan_status'] = 'done'
    coll['scan_ms'] = round((time.perf_counter() - t0) * 1000)
    coll['scan_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    _write_json_atomic(cp, coll)
    off = coll.get('offlist') or {}
    print('[扫描补写] %s 完成，用时 %s ms' % (coll['scan_at'], coll['scan_ms']))
    print('  复盘外竞价异动: 全市场扫描 %s 只，筛出 %d 只' % (
        off.get('scanned'), len(off.get('items') or [])))
    for d in (off.get('new_dirs') or []):
        print('  新方向候选 %s %d只（最高%s %.2f%%）' % (
            d['industry'], d['cnt'], d['leader'], d['max_pct']))
    bd = coll.get('boards') or {}
    if bd.get('ok'):
        print('  概念板块榜: %s' % '；'.join(
            '%s 涨停%d只(最高%d板)%s' % (x['name'], x['lu_cnt'], x['max_lbc'],
                                      '·观察单外' if x.get('new_direction') else '')
            for x in (bd.get('top') or [])[:4]))
    else:
        print('  板块扫描未成: %s' % (bd.get('note') or '未核实'))


def _annotate_opens(open_out, date_str, vol_map=None):
    """给开盘价补涨停价 / 一字标记 / 竞价昨量比例（2026-12-20 用户定版，见 common/volref.py）。

    09:25 撮合价就是开盘价，09:25—09:30 价格不再变化，所以这里直接用开盘价比涨停价；
    fbt 落在竞价档只说明"触过板"，撮合价低于涨停价的由 `_seal_split` 单列"竞价虚封"。
    `prev_vol_ratio` = 竞价匹配量(股) ÷ 前一交易日全天量(股)，倍数，与"量比"并列不互套阈值。
    """
    vol_map = vol_map or {}
    for code_, v in open_out.items():
        if not isinstance(v, dict) or v.get('open') is None:
            continue
        prev = v.get('prev_close')
        lp = _limit_pct_for(code_, v.get('name'))
        lim = volref.limit_price(prev, lp)
        v['limit_pct'] = lp
        v['limit_price'] = lim
        v['open_is_limit'] = volref.one_word(v.get('open'), lim)
        if v['open_is_limit'] is False:
            v['virtual_gap_pct'] = volref.virtual_gap_pct(v.get('open'), lim, prev)
        mv = vol_map.get(code_)
        if mv:
            v['matched_volume'] = mv
            pv, pvd = volref.prev_day_volume_shares(code_, before=date_str)
            if pv:
                v['prev_volume'] = pv
                v['prev_volume_date'] = pvd
                _r = volref.prev_vol_ratio(mv, pv)
                v['prev_vol_ratio'] = _r
                v['prev_vol_band'] = volref.ratio_band(_r)


def _seal_split(open_out, auction_lu):
    """把 fbt 口径的"竞价涨停"用 09:25 撮合价再切一刀：一字 / 虚封 / 未核实。

    池子里的 price 是涨停价（东财 p/1000），个股行情缺开盘价时用它兜底，不跨源估算。
    """
    split = {'一字': [], '虚封': [], '未核实': []}
    for x in auction_lu:
        c = str(x.get('code') or '')
        # open_out 的键是 thscode（600xxx.SH），池子给的是 6 位代码，两种都试一遍
        op = open_out.get(c) or open_out.get(ds.to_thscode(c)) or {}
        lim = op.get('limit_price') or x.get('price')
        kind = volref.classify_seal(op.get('open'), lim, op.get('matched_volume'))
        rec = {'name': x.get('name'), 'code': c, 'lbc': x.get('lbc'),
               'open': op.get('open'), 'open_pct': op.get('open_pct'),
               'limit_price': lim, 'first_seal': x.get('first_seal'),
               'matched_volume': op.get('matched_volume')}
        if kind == '虚封':
            rec['gap_pct'] = volref.virtual_gap_pct(op.get('open'), lim, op.get('prev_close'))
            rec['note'] = ('竞价触板 %.2f → 09:25 撮合 %.2f，差 %s 个点，按撮合价口径不算一字'
                           % (lim, op.get('open'), rec.get('gap_pct')))
            split['虚封'].append(rec)
        elif kind == '一字':
            rec['prev_vol_ratio'] = op.get('prev_vol_ratio')
            rec['prev_vol_band'] = op.get('prev_vol_band')
            split['一字'].append(rec)
        else:
            rec['note'] = '缺开盘价或涨停价，未核实'
            split['未核实'].append(rec)
    return split


def _limit_pct_for(code, name):
    """按板块/ST 推涨停幅度：ST 5%，创业/科创 20%，北交 30%，其余 10%。"""
    if name and 'ST' in str(name).upper():
        return 5
    if str(code).startswith(('300', '301', '688', '689')):
        return 20
    if str(code).startswith(('8', '4', '920')):
        return 30
    return 10


def _yesterday_pool(date_str):
    """昨日东财涨停/炸板池（知识判断用）：code → {name, lbc, state, hybk}"""
    ymd = date_str.replace('-', '')
    out = {}
    lu, _, _ = ds.em_limit_up(ymd)
    for x in lu:
        out[str(x.get('code'))] = {'name': x.get('name'), 'lbc': int(x.get('lbc') or 1),
                                   'state': '涨停', 'hybk': x.get('hybk')}
    lb, _, _ = ds.em_limit_break(ymd)
    for x in lb:
        c = str(x.get('code'))
        if c not in out:
            out[c] = {'name': x.get('name'), 'lbc': 0, 'state': '炸板', 'hybk': x.get('hybk')}
    return out


def scan_offlist(prep, coll, top_n=12):
    """复盘名单之外·竞价异动扫描（按学到的知识规则判定，不写死任何个股）。

    规则（数据全部当日现抓）：
      - 全市场实时快照现抓；剔除 prep（昨日复盘名单）已列的个股
      - 竞价强度入选：开盘即涨停（一字）或 开盘涨幅≥5%
      - 知识标注：竞价一字（抢筹）/ 断板后高开·弱转强候选 / 昨日连板→今日高开 / 竞价高开
      - 所属板块：命中昨日复盘主线概念→标注概念名；否则记"复盘外新方向"
      - 新方向聚合：同行业≥2只且含竞价一字或≥5%高开→列为"复盘外新方向候选"（只观察、不给买点）
      - 噪声过滤：ST/*ST、首日新股(N开头)、北交所(920开头)一律剔除
    """
    in_prep = set()
    for g in prep.get('groups', []):
        for s in g.get('stocks', []):
            in_prep.add(s.get('thscode') or ds.to_thscode(s.get('code')))
    concepts = [g.get('sector') for g in prep.get('groups', [])]
    try:
        from review_engine import hybk_to_concept
    except Exception:
        hybk_to_concept = lambda h: None

    snap = ds.all_market_snapshot()
    if isinstance(snap, dict):
        return {'scanned': 0, 'items': [], 'note': '全市场快照抓取失败: %s' % snap.get('_error')}
    # 09:25:15 刚撮合完时，快照里可能还有大量个股 open=0（尚未回填开盘价），
    # 这会把真正的竞价强票误杀在"高开≥5%"门槛外；缺口过大就等 3 秒重抓一次。
    blank = sum(1 for r in snap if not (r.get('open') or 0))
    if snap and blank > len(snap) * 0.05:
        time.sleep(3)
        snap2 = ds.all_market_snapshot()
        if isinstance(snap2, list) and len(snap2) >= len(snap) * 0.8:
            snap = snap2

    ystate = _yesterday_pool(prep.get('based_on_review_date') or '')
    # 今日涨停池的 hybk（行业）可补全被扫到的当日涨停股行业
    today_lu, _, _ = ds.em_limit_up(coll.get('date', '').replace('-', ''))
    today_hybk = {str(x.get('code')): x.get('hybk') for x in today_lu}
    items = []
    seen = set()
    for r in snap:
        code = r['code']
        if code in seen:
            continue
        seen.add(code)
        ths = ds.to_thscode(code)
        if ths in in_prep:
            continue
        nm = (r['name'] or '').upper()
        if 'ST' in nm or nm.startswith('N') or code.startswith('920') or nm.startswith('C'):
            continue  # ST / 首日新股 / 北交所：不参与竞价方向判断
        lp = _limit_pct_for(code, r['name'])
        limit_price = round(r['prev_close'] * (1 + lp / 100.0), 2)
        is_yideng = abs(r['open'] - limit_price) < 0.02
        if not is_yideng and r['open_pct'] < 5:
            continue
        y = ystate.get(code)
        if is_yideng:
            label, rank = '竞价一字（涨停开盘·抢筹）', 3
        elif y and y['state'] == '炸板':
            label, rank = '断板后高开·弱转强候选', 2
        elif y and y['state'] == '涨停':
            label, rank = '昨日%d板→今日高开' % y['lbc'], 2
        else:
            label, rank = '竞价高开', 1
        hybk = today_hybk.get(code) or (y.get('hybk') if y else None)
        cpt = hybk_to_concept(hybk) if hybk else None
        in_main = bool(cpt and cpt in concepts)
        if y and y['state'] == '涨停':
            y_text = '昨日%d板' % y['lbc']
        elif y and y['state'] == '炸板':
            y_text = '昨日炸板'
        else:
            y_text = ''
        items.append({
            'name': r['name'], 'code': code, 'ths': ths,
            'open': r['open'], 'prev_close': r['prev_close'],
            'open_pct': r['open_pct'], 'is_yideng': is_yideng,
            'label': label, 'y_text': y_text,
            'concept': cpt if in_main else '',
            'industry': (hybk or ''),
            'new_direction': (not in_main),
            '_rank': (rank, r['open_pct']),
        })
    # 行业/概念补全：行情快照不带行业字段，缺的统一向东财批量查（含概念标签）
    for it in items:
        it['_blob'] = it.get('industry') or ''
    for attempt in range(2):
        lack = [it['code'] for it in items if not it.get('industry')]
        if not lack:
            break
        info = ds.em_industries(lack) or {}
        for it in items:
            v = info.get(it['code']) or {}
            if v.get('industry'):
                it['industry'] = v['industry']
                it['_blob'] = '%s,%s' % (v['industry'], v.get('concepts') or '')
            elif it.get('_blob') == '':
                it['_blob'] = v.get('concepts') or ''
        if attempt == 0 and len(info) < len(lack):
            time.sleep(1)
    # 主线判定兜底：行业没映射到概念名时，用复盘板块名拆词去匹配行业+概念标签
    sector_tokens = []
    for c in concepts:
        for t in re.split(r'[/、]', c or ''):
            if t:
                sector_tokens.append((t, c))
    for it in items:
        if it.get('concept'):
            continue
        blob = it.get('_blob') or (it.get('industry') or '')
        for t, sec in sector_tokens:
            if t and t in blob:
                it['concept'] = sec
                it['new_direction'] = False
                break
    items.sort(key=lambda x: (-x['_rank'][0], -x['_rank'][1]))
    # 新方向聚合（用完整入选集合，不限于展示条数）
    THEME_MERGE = {'生物制品': '医药生物', '化学制药': '医药生物', '医疗服务': '医药生物',
                   '中药': '医药生物', '医疗器械': '医药生物'}
    dirs = {}
    for it in items:
        key = THEME_MERGE.get(it.get('industry') or '', it.get('industry') or '')
        if not key:
            continue
        d = dirs.setdefault(key, {'industry': key, 'names': [], 'cnt': 0, 'raw_industries': [],
                                  'yideng': 0, 'max_pct': 0.0, 'leader': '',
                                  'in_main': bool(it.get('concept'))})
        d['cnt'] += 1
        d['names'].append(it['name'])
        raw = it.get('industry') or ''
        if raw and raw != key and raw not in d['raw_industries']:
            d['raw_industries'].append(raw)
        d['yideng'] += 1 if it.get('is_yideng') else 0
        pct = it.get('open_pct') or 0
        if pct > d['max_pct']:
            d['max_pct'], d['leader'] = pct, it['name']
        d['in_main'] = d['in_main'] or bool(it.get('concept'))
    new_dirs = [d for d in dirs.values()
                if d['cnt'] >= 2 and (d['yideng'] >= 1 or d['max_pct'] >= 5.0)]
    new_dirs.sort(key=lambda d: (-d['yideng'], -d['max_pct'], -d['cnt']))
    for d in new_dirs:
        d['max_pct'] = round(d['max_pct'], 2)
    items = items[:top_n]
    for it in items:
        it.pop('_rank', None)
        it.pop('_blob', None)
    return {'scanned': len(snap), 'items': items, 'new_dirs': new_dirs,
            'note': '全市场实时快照剔除昨日复盘名单与ST/新股/北交所，筛选竞价一字或开盘涨幅≥5%；'
                    '同行业≥2只且含一字/≥5%高开的聚合为复盘外新方向候选'}


def scan_boards(prep, coll, lu_items=None, top_pct=10):
    """东财概念板块层扫描（竞价口径）：板块涨幅榜 + 涨停家数榜，与观察单板块比对。

    涨停家数用"涨停股 → 所属板块"反查累计（比逐板块抓成分股省 1~2 个数量级），
    板块涨幅取东财板块列表。观察单外且上榜的标"新方向"；涨停≥2只且有≥2板的标"梯队齐·进备选"。
    只做描述与线索，不给买点。
    """
    # 对照表（2026-12-19）：竞价板块扫描主源＝东财概念板块榜，**无回退**，失败写未核实
    boards = ds.em_boards('concept', allow_fallback=False, date_str=coll.get('date'))
    if not boards:
        return {'ok': False, 'source': 'none', 'note': '东财概念板块列表抓取失败（板块扫描只认东财，不拿别源顶替）'}
    _src = (boards[0].get('source') or 'eastmoney')
    _via = boards[0].get('via') or 'push2'
    _src_txt = {'eastmoney': '东财概念板块', 'sina': '新浪板块（东财不可达兜底，非东财口径）'}.get(_src, _src)
    by_code = {b['code']: b for b in boards}
    concept_codes = set(by_code)  # 只认东财"概念板块"清单里的板块，行业/地区/属性分组一律不算
    concept_names = {b['name'] for b in boards}  # 板块清单与个股所属板块可能来自不同源（东财/新浪），名称也认
    junk = ('昨日', '连板', '打板', '破净', '次新', '预增', '预亏', '预警', '亏损', '摘帽',
            '融资', '融券', '转融', '股通', 'MSCI', '标普', '富时', '重仓', '举牌',
            '减持', '增持', '回购', '股权', '质押', '定增', '转债', '基金', '社保', 'QFII',
            '沪深300', '上证', '深证', '深成', '中证', '同花顺', 'ST板块',
            '多板', '热股', '标准普尔', '涨停', '活跃', '风口', '新高', '新低', '破',
            '题材', '人气', '超跌', '反弹', '强势', '弱势', '换手')

    def _clean(nm):
        return bool(nm) and not nm.endswith('板块') and not any(k in nm for k in junk)

    lu_items = lu_items if lu_items is not None else (coll.get('auction_limit_up') or [])
    cnt, max_lbc, names = {}, {}, {}
    for x in lu_items:
        code = re.sub(r'\D', '', str(x.get('code')))
        lbc = int(x.get('lbc') or 1)
        for bk in ds.em_stock_boards(code) or []:
            bk_code, nm = bk.get('code') or '', bk.get('name') or ''
            if (bk_code not in concept_codes and nm not in concept_names) or not _clean(nm):
                continue
            cnt[nm] = cnt.get(nm, 0) + 1
            max_lbc[nm] = max(max_lbc.get(nm, 0), lbc)
            names.setdefault(nm, []).append(x.get('name'))

    # 观察单板块比对：板块名与复盘板块名互相包含即视为同一方向
    tokens = []
    for g in prep.get('groups', []):
        sec = g.get('sector') or ''
        tokens.append(sec)
        for t in re.split(r'[/、]', sec):
            if len(t) >= 2:
                tokens.append(t)

    def _in_watch(nm):
        return any((t and (t in nm or nm in t)) for t in tokens)

    # 榜单A：涨停家数榜
    name_to_code = {b['name']: b['code'] for b in boards}
    rank_cnt = []
    for nm, c in sorted(cnt.items(), key=lambda kv: (-kv[1], -(by_code.get(name_to_code.get(kv[0]), {}).get('pct') or -99))):
        b = by_code.get(name_to_code.get(nm)) or {}
        rank_cnt.append({'name': nm, 'code': b.get('code'), 'pct': b.get('pct'),
                         'lu_cnt': c, 'max_lbc': max_lbc.get(nm, 0),
                         'stocks': names.get(nm, [])[:5],
                         'in_watch': _in_watch(nm), 'new_direction': not _in_watch(nm),
                         'pool_ready': c >= 2 and max_lbc.get(nm, 0) >= 2})
    # 榜单B：板块涨幅榜（剔属性类，取前列）
    rank_pct = []
    for b in [x for x in boards if _clean(x['name']) and x.get('pct') is not None][:top_pct]:
        nm = b['name']
        rank_pct.append({'name': nm, 'code': b['code'], 'pct': b['pct'],
                         'lu_cnt': cnt.get(nm, 0), 'max_lbc': max_lbc.get(nm, 0),
                         'leader': b.get('leader'), 'in_watch': _in_watch(nm),
                         'new_direction': not _in_watch(nm),
                         'pool_ready': cnt.get(nm, 0) >= 2 and max_lbc.get(nm, 0) >= 2})
    return {
        'ok': True,
        'lu_checked': len(lu_items),
        'by_lu': rank_cnt[:8], 'by_pct': rank_pct[:8],
        'new': [r['name'] for r in rank_cnt if r['new_direction']][:6]
               + [r['name'] for r in rank_pct if r['new_direction'] and r['lu_cnt'] == 0][:4],
        'pool': [{'name': r['name'], 'lu_cnt': r['lu_cnt'], 'max_lbc': r['max_lbc'],
                  'stocks': r.get('stocks'), 'in_watch': r['in_watch']}
                 for r in rank_cnt if r['pool_ready']][:5],
        'source': _src,
        'via': _via,
        'note': '%s%s：涨幅榜取板块列表前列；涨停家数榜用涨停股所属板块反查累计%s'
                % (_src_txt,
                   '（datacenter-web 通道：push2 被网关拦 503，改走东财同源报表，板块代码 BK 与涨跌幅同口径；'
                   '该通道无涨跌家数与领涨股，故留空）' if _via == 'datacenter-web' else '',
                   '' if _src == 'eastmoney' else '（兜底源，板块名与家数不可与东财混用）'),
    }


def calc_jump(samples, ths, open_pct):
    """末段上跳点数 = 开盘涨幅 - 最后一档(092430)指示价涨幅。

    仅当最后一档采样真实发生在竞价窗口(<=09:25)时才有效；
    盘中采样(actual_time 晚于 09:25)作废，返回未核实，绝不编造竞价轨迹。
    """
    st = samples.get('stages', {}).get('092430', {})
    d = st.get('data', {}).get(ths, {})
    actual = st.get('actual_time', '')
    in_window = False
    try:
        t = actual.split(' ')[1]
        hh, mm = int(t.split(':')[0]), int(t.split(':')[1])
        in_window = (hh == 9 and mm <= 25)
    except Exception:
        in_window = False
    last_pct = d.get('indicative_pct')
    if not in_window or last_pct is None or open_pct is None:
        return None, '未核实'
    return round(open_pct - last_pct, 2), d.get('source', '新浪')


def do_backfill(date_str):
    """历史回填终态层（用于补历史基础数据，不能替代实时采集）。

    可取：个股/指数开盘价（新浪日K当日 bar，开盘价 9:25 固定）、当日涨停/炸板/跌停池（东财历史）。
    不可取：9:20/9:24/9:24:30 三档竞价指示价轨迹（实时瞬时数据，事后无法获取），
            因此末段上跳点数恒为未核实，报告相应结论会标注。
    """
    prep = load_prep(date_str)
    codes, names = all_codes(prep)

    def bar_of(code, datalen=80):
        bars = ds.sina_kline(code, datalen=datalen)
        if not isinstance(bars, list):
            return None, None, (bars or {}).get('_error') or '日K获取失败'
        idx = next((i for i, b in enumerate(bars) if b.get('date') == date_str), None)
        if idx is None:
            return None, None, '日K缺少当日bar（非交易日或数据未收录）'
        if idx == 0:
            return None, None, '日K缺少前一交易日bar'
        return bars[idx], bars[idx - 1], None

    idx_out, errs = {}, []
    for name, code in prep['indices'].items():
        cur, prev, err = bar_of(code)
        if cur and prev and prev.get('close'):
            idx_out[name] = {
                'open': cur['open'], 'prev_close': prev['close'],
                'open_pct': round((cur['open'] / prev['close'] - 1) * 100, 2),
                '_src': '新浪日K',
            }
        else:
            idx_out[name] = {'open': None, 'open_pct': None, '_note': '未核实'}
            if err:
                errs.append('%s: %s' % (name, err))

    open_out = {}
    for ths in codes:
        cur, prev, err = bar_of(ths)
        if cur and prev and prev.get('close'):
            open_out[ths] = {
                'name': names[ths], 'open': cur['open'], 'prev_close': prev['close'],
                'open_pct': round((cur['open'] / prev['close'] - 1) * 100, 2),
                'price': cur['close'], 'amount': None, 'time': '日K',
                '_src': '新浪日K',
            }
        else:
            open_out[ths] = {'name': names[ths], 'open': None, 'open_pct': None, '_note': '未核实'}

    ymd = date_str.replace('-', '')
    lu, lu_total, e1 = ds.em_limit_up(ymd)
    lb, lb_total, e2 = ds.em_limit_break(ymd)
    ld, ld_total, e3 = ds.em_limit_down(ymd)
    auction_lu = [x for x in lu if (x.get('first_seal') or 999999) <= SEAL_CUTOFF]
    # 回填没有实时竞价匹配量，昨量比例一律未核实；一字/虚封照 09:25 撮合价（日K开盘价）判
    _annotate_opens(open_out, date_str, {})
    seal_split = _seal_split(open_out, auction_lu)
    coll = {
        'date': date_str,
        'captured_at': '%s 收盘后回填' % date_str,
        'indices': idx_out,
        'opens': open_out,
        'auction_limit_up': auction_lu,
        'auction_limit_up_total': len(auction_lu),
        'auction_seal_split': {
            'counts': {k: len(v) for k, v in seal_split.items()},
            'one_word': seal_split['一字'],
            'broken': seal_split['虚封'],
            'unknown': seal_split['未核实'],
            '_rule': '一字=开盘价(09:25撮合价)==涨停价；fbt≤092515 只算触板，撮合价低于涨停价记虚封',
        },
        'limit_up_total': lu_total,
        'limit_break_total': lb_total,
        'limit_down_total': ld_total,
        'limit_down': [x for x in ld if x.get('code')],
        'offlist': {'scanned': 0, 'items': [], 'note': '历史回填未做全市场竞价异动扫描（需实时快照）'},
        '_errors': [x for x in (e1, e2, e3) if x],
        '_backfill': True,
        '_note': '历史回填：开盘价/指数取新浪日K当日bar，涨停池取东财历史池；'
                 '三档竞价指示价轨迹无法回溯，末段上跳恒为未核实。',
    }
    # 概念板块层扫描（与观察单比对，标注新方向/板块级备选）
    try:
        coll['boards'] = scan_boards(prep, coll, coll.get('auction_limit_up'))
    except Exception as e:
        coll['boards'] = {'ok': False, 'note': '板块扫描失败: %s' % e}
    cp = os.path.join(PREP_DIR, 'collect_%s.json' % date_str)
    json.dump(coll, open(cp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    # 竞价备选候选草稿：收盘复盘第十二章要结账"当日竞价备选"，原来没脚本产出过这份记录，
    # 12-18 才靠对端数据包补。这里采集完立刻出 draft，模型定稿后写 auction_picks_<date>.json。
    try:
        from common import auction_picks as _ap
        _pd = _ap.build(date_str, coll)
        if _pd.get('ok'):
            json.dump(_pd, open(os.path.join(PREP_DIR, 'auction_picks_%s.draft.json' % date_str),
                                'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            print('[备选候选] %d 个板块候选，其中可看 %d、观察 %d、被规则挡下 %d' % (
                len(_pd.get('picks') or []) + len(_pd.get('blocked') or []),
                sum(1 for x in _pd['picks'] if x['tier'] == 'candidate'),
                sum(1 for x in _pd['picks'] if x['tier'] == 'watch'),
                len(_pd.get('blocked') or [])))
    except Exception as _e:
        print('[备选候选] 生成失败（不影响采集）: %s' % _e)
    ok_open = sum(1 for v in open_out.values() if v.get('open'))
    print('[回填] %s 指数 %s' % (date_str, {k: v['open_pct'] for k, v in idx_out.items()}))
    print('  个股开盘价 %d/%d 核实；涨停 %s / 炸板 %s / 跌停 %s；竞价封板 %d' % (
        ok_open, len(codes), lu_total, lb_total, ld_total, len(auction_lu)))
    if errs or coll['_errors']:
        print('  [警告]', errs[:3], coll['_errors'])
    return coll


def main():
    ap = argparse.ArgumentParser(description='竞价执行：三档采样 / 终态抓取 / 历史回填 / 报告')
    ap.add_argument('action', choices=['sample', 'collect', 'scan', 'backfill', 'report'])
    ap.add_argument('--stage', choices=['0920', '0924', '092430'], help='sample 档位')
    ap.add_argument('--date', default=today_str(), help='竞价日期 YYYY-MM-DD')
    args = ap.parse_args()
    if args.action == 'sample':
        if not args.stage:
            ap.error('sample 需要 --stage')
        do_sample(args.date, args.stage)
    elif args.action == 'collect':
        do_collect(args.date)
    elif args.action == 'scan':
        do_scan(args.date)
    elif args.action == 'backfill':
        do_backfill(args.date)
    else:
        print('请用 report.py 生成报告')


if __name__ == '__main__':
    main()
