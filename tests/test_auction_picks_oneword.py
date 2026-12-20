"""竞价备选的一字助攻口径：撮合价没落在涨停价的"虚封"不算助攻。

场景来自 2026-12-20 用户定版规则 + 学习资料 `595`（赣能 2022-07-04：
竞价摸到 9.53 涨停价、09:25 撮合在 8.94，fbt 口径会被误算成一字）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from common import auction_picks


def _coll():
    """一个板块：龙头 2 板（正常开盘），两个小弟都是 fbt≤092500 的"触板"，
    其中一只 09:25 撮合价＝涨停价（真一字），另一只撮合在 +3%（虚封）。"""
    lu = [
        {'code': '600001', 'name': '龙头股', 'lbc': 2, 'first_seal': 100000,
         'price': 11.00, 'amount': 3.0e8, 'open_pct': 2.0},
        {'code': '600002', 'name': '真一字', 'lbc': 1, 'first_seal': 92500,
         'price': 11.00, 'amount': 1.0e8, 'open_pct': 10.0},
        {'code': '600003', 'name': '虚封股', 'lbc': 1, 'first_seal': 92500,
         'price': 9.53, 'amount': 1.0e8, 'open_pct': 3.2},
    ]
    opens = {
        '600001.SH': {'name': '龙头股', 'open': 8.80, 'prev_close': 8.62,
                      'open_pct': 2.09, 'limit_price': 9.48, 'open_is_limit': False},
        '600002.SH': {'name': '真一字', 'open': 11.00, 'prev_close': 10.00,
                      'open_pct': 10.0, 'limit_price': 11.00, 'open_is_limit': True,
                      'matched_volume': 800000},
        # 赣能式：涨停价 9.53，撮合 8.94，前收 8.66
        '600003.SH': {'name': '虚封股', 'open': 8.94, 'prev_close': 8.66,
                      'open_pct': 3.23, 'limit_price': 9.53, 'open_is_limit': False,
                      'virtual_gap_pct': 6.81, 'matched_volume': 540000},
    }
    boards = {'by_lu': [{'name': '测试板块', 'pct': 3.2, 'lu_cnt': 3,
                         'stocks': ['龙头股', '真一字', '虚封股']}],
              'pool': [], 'by_pct': []}
    return {'date': '2026-12-21', 'auction_limit_up': lu, 'opens': opens, 'boards': boards}


def test_broken_seal_not_counted_as_assist():
    doc = auction_picks.build('2026-12-21', coll=_coll())
    assert doc['ok']
    # 两个小弟都 fbt≤092500，但只有撮合价＝涨停价的那只算一字助攻
    assert doc['seal_stat']['一字'] == 1, doc['seal_stat']
    assert doc['seal_stat']['虚封'] == 1, doc['seal_stat']
    sec = doc['picks'][0] if doc['picks'] else doc['blocked'][0]
    assert sec['one_word_assist'] == 1, sec
    assert [x['name'] for x in sec['one_word_assist_stocks']] == ['真一字']
    assert [x['name'] for x in doc['seal_broken']] == ['虚封股']
    assert abs(doc['seal_broken'][0]['gap_pct'] - 6.81) < 0.01
    # 1 只只能标观察，不能进"离买点最近"
    assert sec['tier'] == 'watch'


def test_missing_open_is_unverified_not_false():
    coll = _coll()
    coll['opens'].pop('600002.SH')     # 真一字那只没有开盘价
    doc = auction_picks.build('2026-12-21', coll=coll)
    # 缺数按 fbt 计入但标未核实，不假装已确认
    assert doc['seal_stat']['未核实'] >= 1, doc['seal_stat']
