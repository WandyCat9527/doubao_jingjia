# -*- coding: utf-8 -*-
"""判定阶段工具：把"脚本取数"和"模型判定"分开跑。

用法：
  python3 judge.py request <task> <date>   # 只看请求单：有哪些判定点、待判定几项
  python3 judge.py check   <task> <date> [label]   # 校验 verdict 覆盖了哪些 key、缺哪些
  python3 judge.py render  <task> <date> [label]   # 用现有 verdict 重出报告（不发邮件）

task ∈ review|auction|noon|overnight|intraday
label：同一天多份判定时区分，例如盘中观察 1030 / 1400 / noon / manual-1325
       （对应的请求单与 verdict 文件名会带 _<label> 后缀）
"""
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PREP = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))
TASKS = {'review': '收盘复盘', 'auction': '竞价结论', 'noon': '中午复盘',
         'overnight': '隔夜简报', 'intraday': '盘中观察'}
SCRIPTS = {'review': 'review_report.py', 'auction': 'report.py',
           'noon': 'noon_review.py', 'overnight': 'overnight.py', 'intraday': 'intraday.py'}
EXTRA = {'noon': ['--replay'], 'overnight': [], 'review': [], 'auction': [],
         'intraday': ['--stage', '1030']}


def load(task, date_str, kind='judge_request', label=''):
    tail = ('_' + label) if label else ''
    fp = os.path.join(PREP, '%s_%s_%s%s.json' % (kind, task, date_str, tail))
    if not os.path.exists(fp):
        return fp, None
    return fp, json.load(open(fp, encoding='utf-8'))


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        sys.exit(1)
    cmd, task, date_str = sys.argv[1], sys.argv[2], sys.argv[3]
    label = sys.argv[4] if len(sys.argv) > 4 else ''
    if task not in TASKS:
        print('未知 task：%s' % task)
        sys.exit(1)
    if cmd == 'request':
        fp, d = load(task, date_str, label=label)
        if not d:
            print('请求单不存在：%s\n  先跑：python3 %s --date %s --no-email' % (fp, SCRIPTS[task], date_str))
            sys.exit(1)
        print('%s 判定请求单：%s' % (TASKS[task], fp))
        print('共 %d 个判定点' % len(d['items']))
        for it in d['items']:
            print('  - %-18s %s' % (it['key'], it['question'][:46]))
        print('\n请求单 Markdown（给模型读）：%s'
              % os.path.join(PREP, 'judge_request_%s_%s.md' % (task, date_str)))
    elif cmd == 'check':
        _, req = load(task, date_str, label=label)
        vfp, ver = load(task, date_str, 'verdict', label=label)
        if not req:
            print('缺请求单，先跑脚本')
            sys.exit(1)
        keys = [it['key'] for it in req['items']]
        got = ((ver or {}).get('judgments') or {})
        miss = [k for k in keys if not (got.get(k) or '').strip()]
        print('判定点 %d，已填 %d，缺 %d' % (len(keys), len(keys) - len(miss), len(miss)))
        if miss:
            print('缺：%s' % '、'.join(miss))
        if ver is None:
            print('verdict 文件不存在：%s' % vfp)
    elif cmd == 'render':
        if task == 'intraday':
            # 盘中观察的"按判定重出"会发邮件，必须带快照档位，不能在这里代跑免得双发
            _st = label if label in ('1030', '1400') else 'manual'
            print('盘中观察请直接跑：bash run.sh intraday %s --render-only%s'
                  % (_st, (' --label ' + label) if label and label not in ('1030', '1400') else ''))
            sys.exit(2)
        cmdline = [sys.executable, os.path.join(HERE, SCRIPTS[task]), '--date', date_str,
                   '--no-email'] + EXTRA.get(task, [])
        print('执行：%s' % ' '.join(cmdline))
        sys.exit(subprocess.call(cmdline, cwd=HERE))
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
