# -*- coding: utf-8 -*-
"""
日内反转候选（形态录入通道·纯脚本取数）

口径（2026-12-19 定版，抄自用户提供的正式复盘样本口径，硬条件全部可算）：
  1) 当日振幅 >= 8%；
  2) 收盘价 >= 当日最高价 * 0.99（收在高位，不是冲高回落——冲高回落归风险股）；
  3) 最低价 <= 昨收 * 0.96（确实深水过，至少跌破前收 4 个点）；
  4) 当日成交额 >= 5 亿（过滤小票噪声）；
  5) 非 ST、非退市整理、有昨收（排除新股首日）。

职责边界（重要，不许越界）：
  - 本模块只**取数与筛候选**，不给"是否录入观察名单"的结论；
  - 是否录进第十四章、归到哪个板块的哪一类，由大模型按主线/梯队判；
  - 反转票**不进四类分组的助攻计数、不影响仓位档**，只作为外围观察/次日竞价备选参考。

用法：
  python3 -m common.reversal 2026-12-18           # 落 data/prep/reversal_candidates_<date>.json
  from common.reversal import reversal_candidates
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import datasource as ds   # noqa: E402

AMPL_MIN = 8.0        # 振幅下限 %
CLOSE_NEAR_HIGH = 0.99
DIP_VS_PREV = 0.96    # 最低价 <= 昨收*0.96
AMOUNT_MIN = 5e8      # 成交额下限（元）
BATCH = 60
WORKERS = 12


def _universe():
    """全 A 列表：优先东财行业映射缓存（含行业），失败回退全市场快照缓存。"""
    try:
        m = ds.em_industry_map()
        if m:
            return [(code, v.get('name') or '', v.get('industry_path') or v.get('industry') or '')
                    for code, v in m.items()]
    except Exception:
        pass
    return []


def _tx_batch(codes):
    """腾讯批量拉当前快照（含高/低/昨收/成交额）。"""
    out = {}
    mcodes = [ds.to_market_code(c) for c in codes]
    mcodes = [c for c in mcodes if c]
    if not mcodes:
        return out
    url = 'https://qt.gtimg.cn/q=' + ','.join(mcodes)
    txt = ds._http_get(url, encoding='gb18030')
    if isinstance(txt, dict):
        return out
    import re as _re
    for line in txt.split('\n'):
        m = _re.match(r'v_(\w+)="(.*)";?', line.strip())
        if not m:
            continue
        vals = m.group(2).split('~')
        if len(vals) < 38:
            continue
        try:
            out[vals[2]] = {
                'name': vals[1], 'code': vals[2],
                'price': float(vals[3] or 0), 'prev_close': float(vals[4] or 0),
                'open': float(vals[5] or 0),
                'high': float(vals[33] or 0), 'low': float(vals[34] or 0),
                'amount': float(vals[37] or 0) * 1e4,   # 字段37：成交额（万元）
                'change_pct': float(vals[32] or 0),
            }
        except (ValueError, IndexError):
            continue
    return out


def _minute_shape(code, date_str=None):
    """候选取分时：低点时间、均价、收盘价在均价上方占比（复用收盘复盘同一函数，口径一致）。"""
    try:
        from review_extra import trend_facts
        r = trend_facts(code, date_str)
        return r or {}
    except Exception:
        return {}


def reversal_candidates(date_str=None, with_minute=True, top=None):
    """返回符合日内反转硬条件的候选（不含判定，只有事实字段）。"""
    uni = _universe()
    codes = [c for c, n, _ in uni if n and not n.startswith(('ST', '*ST', '退'))]
    if not codes:
        return {'ok': False, 'error': 'universe 为空', 'rows': []}

    snaps = {}
    batches = [codes[i:i + BATCH] for i in range(0, len(codes), BATCH)]
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for part in ex.map(_tx_batch, batches):
            snaps.update(part)

    ind = {c: (path or '') for c, _n, path in uni}
    rows = []
    for code, q in snaps.items():
        prev, high, low, close = q['prev_close'], q['high'], q['low'], q['price']
        if not (prev > 0 and high > 0 and low > 0 and close > 0):
            continue
        if q['name'].startswith(('ST', '*ST', '退')):
            continue
        amp = (high - low) / prev * 100
        if amp < AMPL_MIN:
            continue
        if close < high * CLOSE_NEAR_HIGH:
            continue
        if low > prev * DIP_VS_PREV:
            continue
        if q['amount'] < AMOUNT_MIN:
            continue
        rows.append({
            'code': code, 'name': q['name'],
            '涨幅%': round((close / prev - 1) * 100, 2),
            '振幅%': round(amp, 2),
            '最低距昨收%': round((low / prev - 1) * 100, 2),
            '收盘距最高%': round((close / high - 1) * 100, 2),
            '低开%': round((q['open'] / prev - 1) * 100, 2),
            '成交额亿': round(q['amount'] / 1e8, 2),
            '东财行业': ind.get(code, ''),
        })
    rows.sort(key=lambda r: -r['成交额亿'])

    if with_minute:
        for r in rows[:20]:
            t = _minute_shape(r['code'], date_str)
            if t:
                r['分时'] = {
                    '来源': t.get('source'),
                    '低点时间': t.get('低点时间'),
                    '全天最低': t.get('最低'), '全天最高': t.get('最高'),
                    '均价': t.get('均价'),
                    '收盘价在均价上方占比%': t.get('收盘价在均价上方占比%'),
                }
    if top:
        rows = rows[:top]

    res = {
        'ok': True, 'date': date_str,
        '口径': {
            '振幅下限%': AMPL_MIN, '收盘/最高下限': CLOSE_NEAR_HIGH,
            '最低/昨收上限': DIP_VS_PREV, '成交额下限(亿)': AMOUNT_MIN / 1e8,
            '说明': '只筛事实、不做判定；反转票不计助攻、不影响仓位',
        },
        '扫描只数': len(snaps), '候选数': len(rows), 'rows': rows,
    }
    return res


def main():
    date_str = sys.argv[1] if len(sys.argv) > 1 else time.strftime('%Y-%m-%d')
    t0 = time.time()
    res = reversal_candidates(date_str)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = os.path.join(root, 'data', 'prep', 'reversal_candidates_%s.json' % date_str)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print('[反转候选] %s 扫描 %d 只 → 候选 %d 只，用时 %.1fs' % (
        date_str, res.get('扫描只数', 0), res.get('候选数', 0), time.time() - t0))
    for r in res.get('rows', [])[:15]:
        print('  %-6s %-8s 涨%+6.2f%% 振幅%5.2f%% 最低%+6.2f%% 收/高%+5.2f%% 额%5.2f亿 %s' % (
            r['code'], r['name'], r['涨幅%'], r['振幅%'], r['最低距昨收%'],
            r['收盘距最高%'], r['成交额亿'], r['东财行业']))
    print('[落盘]', out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
