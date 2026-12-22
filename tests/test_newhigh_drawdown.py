"""百日新高池·回撤判定回归测试（2026-12-19）

验的是这条容易错的规则：池内股当天先创出新高、收盘又砸下去时，
回撤必须用**当日最高价**算，而不是上一份记录里的旧新高价——否则会漏踢。
"""
import json
import os
import sys
import tempfile
import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import new_high_pool as nhp


def _bars(code, highs, closes, end='2026-12-18'):
    """按给定 highs/closes 造日K，**最后一根正好落在 end 当天**（工作日，跳过周末）。"""
    e = datetime.date(*map(int, end.split('-')))
    days = []
    d = e
    while len(days) < len(highs):
        if d.weekday() < 5:
            days.append(d)
        d -= datetime.timedelta(days=1)
    days.reverse()
    out = []
    for h, c, day in zip(highs, closes, days):
        out.append({'date': day.strftime('%Y-%m-%d'), 'open': c, 'high': h,
                    'low': c, 'close': c, 'volume': 1e6})
    return out


def _run(tmp, pool, bars_by, snap_rows, target):
    nhp.DATA = tmp
    nhp.POOL_FILE = os.path.join(tmp, 'pool.json')
    nhp.tencent_snapshot = lambda: snap_rows
    nhp.bars_cached = lambda mcode, target=None: bars_by[mcode[2:]]
    nhp.attach_tags = lambda stocks: stocks
    nhp._guard_date = lambda t: True
    if pool is not None:
        json.dump(pool, open(nhp.POOL_FILE, 'w', encoding='utf-8'), ensure_ascii=False)
    data, kicked = nhp.update_pool(target, workers=4, verbose=False)
    return data, kicked


def main():
    target = '2026-12-18'
    base = [10.0] * 120                      # 前120日：高10、收10
    tmp = tempfile.mkdtemp()

    # 情形1：池内股，昨日记录新高10；今日盘中破到11、收盘9.5（相对11回撤13.6% >10%）
    # 期望：用当日最高价11算回撤 → 踢出（旧口径会算5%而漏踢）
    pool = {'updated_date': '2026-12-17', 'total': 1, 'added_today': [], 'kicked_today': [],
            'stocks': [{'code': '600001', 'symbol': 'sh600001', 'name': '甲股',
                        'entry_date': '2026-12-01', 'new_high_date': '2026-12-17',
                        'new_high_price': 10.0, 'close': 10.0, 'drawdown_pct': 0.0,
                        'industry': '机械设备', 'concepts': 'x', 'status': '正常'}]}
    bars = {'600001': _bars('600001', base + [11.0], base + [9.5])}
    snap = [{'code': 'sh600001', 'name': '甲股', 'zxj': '9.5', 'zdf': '-5.0', 'zdf_d60': '3'}]
    data, kicked = _run(tmp, pool, bars, snap, target)
    got = [s['code'] for s in data['stocks']]
    assert '600001' not in got, '应当踢出，实际仍在池内：%s' % got
    assert '600001' in (data.get('kicked_today') or []), 'kicked_today 未记录'
    print('[PASS] 情形1 当日破新高后深跌 → 用当日最高价判回撤，踢出')

    # 情形2：池内股，昨日新高10；今日最高9.9（未破）、收盘9.2（相对10回撤8%）→ 保留
    tmp2 = tempfile.mkdtemp()
    bars2 = {'600001': _bars('600001', base + [9.9], base + [9.2])}
    snap2 = [{'code': 'sh600001', 'name': '甲股', 'zxj': '9.2', 'zdf': '-8.0', 'zdf_d60': '3'}]
    data2, kicked2 = _run(tmp2, pool, bars2, snap2, target)
    assert [s['code'] for s in data2['stocks']] == ['600001'], '不该踢出'
    assert abs(data2['stocks'][0]['drawdown_pct'] - 8.0) < 0.01
    print('[PASS] 情形2 未破新高、回撤8%% → 保留，回撤按旧新高10算')

    # 情形3：池外股（60日涨幅被预筛剔除但仍在池内强制核）——池内股即使 zdf_d60 很差也要核
    tmp3 = tempfile.mkdtemp()
    bars3 = {'600001': _bars('600001', base + [10.2], base + [9.0])}   # 破新高10.2、收9.0（回撤11.8%）
    snap3 = [{'code': 'sh600001', 'name': '甲股', 'zxj': '9.0', 'zdf': '-10.0', 'zdf_d60': '-40'}]
    data3, kicked3 = _run(tmp3, pool, bars3, snap3, target)
    assert '600001' in (data3.get('kicked_today') or []), '预筛不达标也不能漏核池内股'
    print('[PASS] 情形3 60日涨幅-40%% 的池内股仍被强制核验并正确踢出')

    print('\n全部通过：池内回撤判定用当日最高价、未破新高用旧新高、池内股绕过预筛强制核验')


if __name__ == '__main__':
    main()
