#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞价一键守时监控（一条定时任务触发，脚本内部按集合竞价时点依次执行）：
  09:20:00 第一档采样（09:20 可撤单截止前，窗到 09:20:30）
  09:24:00 第二档采样（窗到 09:24:30）
  09:24:30 第三档采样（窗到 09:25:00）
  09:25:15 抓终态(collect，含开盘价/三池，起跑定版)
  collect 完成后立即生成竞价结论并推送(report，约 09:25:17)

用法：python3 auction_watch.py [YYYY-MM-DD]
说明：定时任务只负责在 09:18 左右触发本脚本一次，脚本内部等到点执行；
      任一档迟到超过时间窗则跳过该档（不伪造竞价轨迹），后续步骤照常。
"""
import argparse
import datetime as dt
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RUN = os.path.join(HERE, 'run.sh')


def log(msg):
    print('[watch %s] %s' % (dt.datetime.now().strftime('%H:%M:%S'), msg), flush=True)


def wait_until(target):
    while True:
        now = dt.datetime.now()
        remain = (target - now).total_seconds()
        if remain <= 0:
            return
        time.sleep(1 if remain > 1 else remain)
        # 每秒/半秒醒来一次，保证到点执行


def run_step(args, label, timeout=None):
    log('开始：' + label)
    try:
        r = subprocess.run(['bash', RUN] + args, cwd=HERE, timeout=timeout)
    except subprocess.TimeoutExpired:
        # 硬超时兜底：宁可放弃这一步，也不让整条定时任务挂死在网络请求上。
        log('%s 超时（>%s 秒），强制终止并继续后续步骤' % (label, timeout))
        return 124
    if r.returncode != 0:
        log('%s 失败（exit=%s），继续后续步骤' % (label, r.returncode))
    else:
        log('完成：' + label)
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=dt.datetime.now().strftime('%Y-%m-%d'))
    ap.add_argument('--dry-run', action='store_true', help='测试态：所有子步骤写 data_test/，不发邮件')
    ap.add_argument('--test-tag', help='测试目录标签（配合 --dry-run）')
    a = ap.parse_args()
    date_str = a.date

    try:
        base = dt.datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        print('日期格式应为 YYYY-MM-DD')
        return 2

    now = dt.datetime.now()
    if base.weekday() >= 5:
        print('%s 为周末非交易日，跳过竞价监控。' % base)
        return 0

    extra = []
    if a.dry_run:
        extra.append('--dry-run')
        if a.test_tag:
            extra += ['--test-tag', a.test_tag]

    def at(hms):
        h, m, s = map(int, hms.split(':'))
        return dt.datetime.combine(base, dt.time(h, m, s))

    # (计划时间, 截止时间(过点不再补采/None=迟到也执行), run.sh 参数, 说明, 单步硬超时秒数)
    steps = [
        (at('09:20:00'), at('09:20:30'), ['sample', '0920', date_str], '第一档采样(0920)', 60),
        (at('09:24:00'), at('09:24:30'), ['sample', '0924', date_str], '第二档采样(0924)', 60),
        (at('09:24:30'), at('09:25:00'), ['sample', '092430', date_str], '第三档采样(092430)', 60),
        (at('09:25:15'), None, ['collect', date_str], '抓竞价终态(collect)', 300),
    ]

    log('守时监控启动，日期 %s' % date_str)
    for target, deadline, args, label, timeout in steps:
        cur = dt.datetime.now()
        if deadline is not None and cur > deadline:
            log('已错过 %s 时间窗（截止 %s），跳过该档。' %
                (label, deadline.strftime('%H:%M:%S')))
            continue
        if cur < target:
            log('等待至 %s 执行 %s' % (target.strftime('%H:%M:%S'), label))
            wait_until(target)
        # 等待后再次校对截止
        if deadline is not None and dt.datetime.now() > deadline:
            log('等待后已超过 %s 截止时间，跳过。' % label)
            continue
        rc = run_step(args + extra, label, timeout=timeout)
        if args[0] == 'collect':
            if rc == 0:
                run_step(['report', date_str] + extra, '生成竞价结论报告并邮件推送(report)', timeout=180)
            else:
                log('collect 失败，跳过 report（避免用旧终态出报告）')

    log('全部步骤结束。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
