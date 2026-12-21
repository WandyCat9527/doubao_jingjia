# -*- coding: utf-8 -*-
"""概念口径（2026-12-21）离线测试：不打网络，全部用假数据校验脚本层规则。"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import concept_boards as cb          # noqa: E402
import intraday                      # noqa: E402
from common import concept_filter as cf  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, 'CACHE', str(tmp_path))
    monkeypatch.setattr(cb, 'CACHE_FILE', str(tmp_path / 'concept_map.json'))
    monkeypatch.setattr(cb, 'CACHE_V', 99)
    yield


def test_clean_drops_trading_state_tags():
    """交易状态/资金动作类标签不进题材（2026-12-21 新增规则）。"""
    tags = ['人形机器人', '昨日龙虎榜', '昨日连板_含一字', '昨日首板', '次新股',
            '基金增仓', '超跌股', '沪股通', '广东板块', '固态电池']
    got = cf.clean(tags)
    assert '人形机器人' in got and '固态电池' in got
    for bad in ('昨日龙虎榜', '昨日连板_含一字', '昨日首板', '次新股', '基金增仓',
                '超跌股', '沪股通', '广东板块'):
        assert bad not in got


def test_stock_boards_uses_dc_and_caches(monkeypatch):
    calls = {'n': 0}

    def fake_dc(codes):
        calls['n'] += 1
        return {'603051': {'industry': ['化学制品'], 'boards': ['人形机器人', '固态电池', '昨日龙虎榜']}}

    monkeypatch.setattr(cb, '_dc_batch', fake_dc)
    out = cb.stock_boards(['603051'])
    assert out['603051']['industry'] == '化学制品'
    assert out['603051']['concepts'] == ['人形机器人', '固态电池']
    # 第二次走缓存，不再回源
    cb.stock_boards(['603051'])
    assert calls['n'] == 1


def test_aggregate_marks_outside_and_no_double_count(monkeypatch):
    monkeypatch.setattr(cb, 'stock_boards', lambda codes, *a, **k: {
        '600001': {'industry': 'IT服务', 'concepts': ['人工智能', '信创'], 'boards': []},
        '600002': {'industry': '软件开发', 'concepts': ['人工智能'], 'boards': []},
        '600003': {'industry': '', 'concepts': [], 'boards': []},
    })
    items = [{'code': '600001', 'name': '甲', 'lbc': 2},
             {'code': '600002', 'name': '乙', 'lbc': 1},
             {'code': '600003', 'name': '丙', 'lbc': 1}]
    agg = cb.aggregate(items, '2026-12-21', watch={'600001'})
    by = {r['concept']: r for r in agg['concepts']}
    assert by['人工智能']['count'] == 2          # 两只各计一次
    assert by['人工智能']['in_watch'] == 1
    assert by['人工智能']['outside'] == 1
    assert by['人工智能']['outside_stocks'] == ['乙']
    assert by['信创']['count'] == 1
    # 名单外涨停单独列出（鹿山案：按行业看会漏）
    assert [r['name'] for r in agg['outside_hits']] == ['乙']
    # 取不到概念的记未核实，不当 0
    assert agg['unverified'] == ['丙']


def test_summary_and_render_lines_handle_empty():
    sm = {'口径': '概念（未取到）', '概念聚合': [], '名单外涨停（概念补标）': [],
          '概念板块度量': {'_via': 'x'}, '池子': {}}
    lines = cb.render_lines(sm)
    text = '\n'.join(lines)
    assert '概念聚合未取到' in text
    assert '前 0 个' not in text          # 只有 _via 时不打印度量行


def test_intraday_board_row_maps_both_channels():
    """两个通道字段不一样：push2 给 pct/up/down/leader，数据中心回退只有 pct+leader_inflow。
    以前按 change_pct/lead_stock 取 → 新方向涨幅全 null。"""
    a = intraday.board_row({'name': '人工智能', 'pct': 3.75, 'up': 712, 'down': 46, 'leader': '利欧股份'})
    assert a['板块'] == '人工智能' and a['涨幅'] == 3.75
    assert a['涨跌家数'] == '712涨/46跌' and a['领涨'] == '利欧股份'
    b = intraday.board_row({'name': '信创', 'pct': 5.85, 'leader_inflow': '中国长城'})
    assert b['涨幅'] == 5.85 and b['领涨'] == '中国长城' and b['涨跌家数'] is None


def test_assist_boundary_same_and_diff(monkeypatch):
    monkeypatch.setattr(cb, 'stock_boards', lambda codes, *a, **k: {
        '600001': {'concepts': ['华为概念', '通信设备']},
        '600009': {'concepts': ['华为概念']},
        '600010': {'concepts': ['光伏概念']},
    })
    monkeypatch.setattr(cb.ds, 'em_limit_up',
                        lambda d: ([{'name': '助一', 'code': '600009'},
                                    {'name': '助二', 'code': '600010'}], 2, None))
    groups = [{'sector': '通信设备/消费电子',
               'stocks': [{'code': '600001', 'name': '龙头'}]}]
    out = cb.assist_boundary(groups, {'通信设备/消费电子': ['助一', '助二']}, '2026-12-21')
    row = out['通信设备/消费电子']
    assert row['同源'] == 1 and row['不同源'] == 1
    verdicts = {r['name']: r['结论'] for r in row['助攻']}
    assert verdicts == {'助一': '同源', '助二': '不同源'}
