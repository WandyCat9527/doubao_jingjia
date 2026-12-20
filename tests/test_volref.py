"""竞价"一字/虚封"与"竞价昨量比例"的口径自检：不联网、不写正式数据。

对应 2026-12-20 用户定版的三条规则（详见 common/volref.py）：
  1) 09:25 撮合价就是开盘价，一字＝开盘价==涨停价；
  2) fbt 落在竞价档只算"触板"，撮合价低于涨停价 → 虚封，不计一字助攻；
  3) 竞价昨量比例是倍数（竞价量÷前一日全天量），与"量比"不同源、不互套阈值。
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from common import volref


def test_limit_price_by_board():
    assert volref.limit_price(10.00, 10) == 11.00
    assert volref.limit_price(10.00, 20) == 12.00
    assert volref.limit_price(5.00, 5) == 5.25
    assert volref.limit_price(8.66, 10) == 9.53        # 赣能股份 2022-07-04 涨停价
    assert volref.limit_price(None, 10) is None


def test_one_word_uses_0925_price():
    # 撮合价就是开盘价：等于涨停价才算一字
    assert volref.one_word(9.53, 9.53) is True
    assert volref.one_word(9.53, 9.535) is True        # 容差内（浮点抖动）
    assert volref.one_word(8.94, 9.53) is False        # 赣能：竞价摸过板，撮合在 +3.2%
    assert volref.one_word(None, 9.53) is None         # 未核实，不当 False 用


def test_classify_seal():
    # 一字：撮合价＝涨停价且有成交
    assert volref.classify_seal(9.53, 9.53, 54000) == '一字'
    # 虚封：撮合价没到涨停价
    assert volref.classify_seal(8.94, 9.53, 54000) == '虚封'
    # 涨停价但零成交：不算一字（没成交就没有一字）
    assert volref.classify_seal(9.53, 9.53, 0) == '虚封'
    # 缺数一律未核实，绝不猜
    assert volref.classify_seal(None, 9.53, 100) == '未核实'
    assert volref.classify_seal(9.53, None, 100) == '未核实'


def test_virtual_gap_pct():
    # 赣能：涨停 9.53，撮合 8.94，前收 8.66 → 还差约 6.8 个点
    gap = volref.virtual_gap_pct(8.94, 9.53, 8.66)
    assert gap is not None and 6.5 < gap < 7.0
    assert volref.virtual_gap_pct(9.53, 9.53, 8.66) == 0.0


def test_prev_vol_ratio_and_band():
    # 竞价量 54 万股 ÷ 前日 1000 万股 = 0.054 倍（地量档）
    assert volref.prev_vol_ratio(540000, 10000000) == 0.05
    assert volref.ratio_band(0.06) == '地量'
    assert volref.ratio_band(7.26) == '常态'
    assert volref.ratio_band(150.0) == '显著放量'
    assert volref.ratio_band(285.0) == '极端抢筹'
    assert volref.ratio_band(3601.0) == '极端抢筹'
    assert volref.ratio_band(None) == '未核实'
    # 除零/缺值绝不给数
    assert volref.prev_vol_ratio(100, 0) is None
    assert volref.prev_vol_ratio(None, 100) is None


def test_prev_day_volume_from_cache():
    """缓存 volume 是「手」，对外一律折成「股」；before 只取更早的 bar。"""
    tmp = tempfile.mkdtemp()
    try:
        fp = os.path.join(tmp, 'sh600000.json')
        json.dump({'bars': [
            {'date': '2026-12-17', 'open': 1, 'close': 1, 'high': 1, 'low': 1, 'volume': 1000.0},
            {'date': '2026-12-18', 'open': 1, 'close': 1, 'high': 1, 'low': 1, 'volume': 2500.0},
        ]}, open(fp, 'w', encoding='utf-8'))
        shares, day = volref.prev_day_volume_shares('600000', before='2026-12-21', cache_dir=tmp)
        assert (shares, day) == (250000, '2026-12-18')      # 2500 手 → 25 万股，取最后一根
        shares, day = volref.prev_day_volume_shares('600000', before='2026-12-18', cache_dir=tmp)
        assert (shares, day) == (100000, '2026-12-17')      # before 生效
        # 完全没有缓存就返回 None，不拿别的源估
        assert volref.prev_day_volume_shares('600001', before='2026-12-21', cache_dir=tmp) == (None, None)
    finally:
        for f in os.listdir(tmp):
            os.remove(os.path.join(tmp, f))
        os.rmdir(tmp)
