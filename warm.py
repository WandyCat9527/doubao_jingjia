#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""09:15 竞价预热：唤醒环境、校验预备文件、提前探活各数据源并测速。
只做只读预热，不写报告、不改名单、不生成任何交易数据；
任一项失败只打印警告，不阻断 09:20 起的正式采样（除非预备文件缺失，会明确报错）。
用法：python3 warm.py [YYYY-MM-DD]
"""
import argparse
import datetime as dt
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from auction import load_prep, all_codes
from common import datasource as ds


def step(name, fn):
    t = time.time()
    try:
        detail = fn()
        print('[warm] %-22s OK  %.2fs  %s' % (name, time.time() - t, detail or ''), flush=True)
        return True
    except Exception as e:
        print('[warm] %-22s 失败 %.2fs  %s' % (name, time.time() - t, e), flush=True)
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=dt.datetime.now().strftime('%Y-%m-%d'))
    a = ap.parse_args()
    date_str = a.date

    try:
        base = dt.datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        print('日期格式应为 YYYY-MM-DD')
        return 2
    if base.weekday() >= 5:
        print('%s 为周末非交易日，跳过预热。' % base)
        return 0

    t0 = time.time()
    print('[warm] 预热开始 %s' % dt.datetime.now().strftime('%F %T'), flush=True)

    # 1. 预备文件（昨日复盘产出）——缺了就直接报错
    try:
        prep = load_prep(date_str)
        codes, names = all_codes(prep)
        print('[warm] 预备文件 OK：%d 个板块 / %d 只观察股（%s）' % (
            len(prep.get('groups', [])), len(codes), date_str), flush=True)
    except Exception as e:
        print('[warm] 预备文件异常：%s' % e, flush=True)
        print('[warm] 请检查昨日 15:05 复盘是否成功生成 next_auction_prep_%s.json' % date_str, flush=True)
        return 2

    idx_codes = list(prep.get('indices', {}).values())
    watch = codes[:60]

    # 2. 行情源探活（新浪为主、腾讯回退）
    step('新浪行情(指数)', lambda: '%d 条' % len(ds.sina_quotes(idx_codes) or {}))
    step('新浪行情(观察股)', lambda: '%d 条' % len(ds.sina_quotes(watch) or {}))
    step('腾讯行情(观察股)', lambda: '%d 条' % len(ds.tencent_quotes(watch) or {}))
    # 3. 东财三大池接口探活
    ymd = date_str.replace('-', '')
    step('东财涨停池', lambda: 'total=%s' % (ds.em_limit_up(ymd)[1],))
    step('东财炸板池', lambda: 'total=%s' % (ds.em_limit_break(ymd)[1],))
    step('东财跌停池', lambda: 'total=%s' % (ds.em_limit_down(ymd)[1],))
    # 4. 全市场快照接口探活（并测得并发抓取耗时，供 09:25 collect 参考）
    def _snap():
        s = ds.all_market_snapshot()
        if isinstance(s, dict):
            raise RuntimeError(s.get('_error'))
        return '%d 只' % len(s)
    step('全市场快照(扫描用)', _snap)

    print('[warm] 预热结束，总耗时 %.2fs；%s 可进入 09:20 采样。' % (
        time.time() - t0, dt.datetime.now().strftime('%H:%M:%S')), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
