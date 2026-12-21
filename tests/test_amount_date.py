# -*- coding: utf-8 -*-
"""成交额取数不许拿"今天此刻"的实时快照顶替历史日（2026-12-21 盘中实测踩坑）。"""
import datetime, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import datasource as ds


def test_historical_date_not_using_live_snapshot():
    old = (datetime.date.today() - datetime.timedelta(days=3)).strftime('%Y-%m-%d')
    assert ds.index_amount(old) is None


def test_today_allows_snapshot():
    today = datetime.date.today().strftime('%Y-%m-%d')
    r = ds.index_amount(today)
    # 有网时应当是 dict（含 sh/sz/total），无网/盘前竞价为 None 也算合法：不断言非空，只断言不报错且字段自洽
    assert r is None or ('total' in r and r['total'] == r['sh'] + r['sz'])
