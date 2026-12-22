"""百日新高池·日K缓存必须覆盖目标日（2026-12-22 修）

事故：12-21 15:44 落的日K缓存，到 12-22 16:20 才 24.6 小时（< 1.2 天阈值）被当"新鲜"复用，
但最后一根K线停在 12-21 → 当日核 1074 只候选里 1014 只判 no_bar_on_date → 命中 0、新增 0。
修法：bars_cached 复用缓存要求「ts 新鲜 且 最后一根K线日期 ≥ target（目标日）」，否则重取。
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import new_high_pool as nhp


def _write_cache(d, mcode, dates):
    bars = [{'date': dt, 'open': 1, 'high': 1, 'low': 1, 'close': 1, 'volume': 1} for dt in dates]
    json.dump({'ts': time.time(), 'bars': bars},
              open(os.path.join(d, '%s.json' % mcode), 'w', encoding='utf-8'))


def test_cache_must_cover_target_date():
    tmp = tempfile.mkdtemp()
    old_dir, old_sina = nhp.KLINE_DIR, nhp.ds.sina_kline
    calls = []

    def fake_sina(mcode, datalen=140, use_cache=False):
        calls.append(mcode)
        return [{'date': d, 'open': 1, 'high': 1, 'low': 1, 'close': 1, 'volume': 1}
                for d in ('2026-12-18', '2026-12-21', '2026-12-22')] * 15

    nhp.KLINE_DIR = tmp
    nhp.ds.sina_kline = fake_sina
    try:
        # 缓存停在 12-21（ts 新鲜），目标日 12-22 → 必须重取
        _write_cache(tmp, 'sh600001', ['2026-12-18', '2026-12-21'])
        b = nhp.bars_cached('sh600001', '2026-12-22')
        assert calls == ['sh600001'], '缓存没覆盖目标日却没重取: %s' % calls
        assert b[-1]['date'] == '2026-12-22'

        # 缓存已覆盖到目标日 → 直接复用，不再打网络
        calls.clear()
        _write_cache(tmp, 'sh600002', ['2026-12-18', '2026-12-21'])
        b2 = nhp.bars_cached('sh600002', '2026-12-21')
        assert calls == [], '缓存已覆盖目标日却仍重取: %s' % calls
        assert b2[-1]['date'] == '2026-12-21'
    finally:
        nhp.KLINE_DIR = old_dir
        nhp.ds.sina_kline = old_sina
