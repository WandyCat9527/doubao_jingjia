#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据归档：只保留最近 N 个交易日的数据文件，更早的移动到 data/archive/。

保留对象：
  data/prep/     next_auction_prep_<日期>.json、review_analysis_<日期>.json、
                 collect_<日期>.json、auction_samples_<日期>.json
  data/reports/  <日期>竞价结论.md、<M>月<D>日收盘复盘.md、<M>月<D>日竞价前隔夜消息.md

规则：按文件名中的日期分组（月日格式用文件修改年份补全），日期最新的 N 个保留，
其余整体移动到 data/archive/<原子目录>/，不删除、不改名，需要时可手工搬回。

用法：
  python3 archive_old.py            # 只看计划，不移动（默认）
  python3 archive_old.py --apply    # 真正移动
  python3 archive_old.py --keep 20  # 自定义保留交易日数（默认 10）
"""
import argparse
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
ARCHIVE = os.path.join(DATA, 'archive')
KEEP_DEFAULT = 10

DATE_FULL = re.compile(r'(20\d{2})-(\d{2})-(\d{2})')
DATE_MD = re.compile(r'(\d{1,2})月(\d{1,2})日')


def date_key(fn, path):
    """返回文件名对应的 YYYY-MM-DD；无法解析时用文件修改日期兜底。"""
    m = DATE_FULL.search(fn)
    if m:
        return '%s-%s-%s' % (m.group(1), m.group(2), m.group(3))
    m = DATE_MD.search(fn)
    if m:
        year = int(__import__('datetime').datetime.fromtimestamp(
            os.path.getmtime(path)).strftime('%Y'))
        return '%d-%02d-%02d' % (year, int(m.group(1)), int(m.group(2)))
    return None


def plan(sub):
    src = os.path.join(DATA, sub)
    if not os.path.isdir(src):
        return {}, src, []
    groups = {}
    unknown = []
    for fn in os.listdir(src):
        p = os.path.join(src, fn)
        if not os.path.isfile(p):
            continue
        k = date_key(fn, p)
        if k is None:
            unknown.append(fn)
            continue
        groups.setdefault(k, []).append(fn)
    return groups, src, unknown


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='真正执行移动（默认只打印计划）')
    ap.add_argument('--keep', type=int, default=KEEP_DEFAULT, help='保留最近几个交易日')
    a = ap.parse_args()

    total = 0
    for sub in ('prep', 'reports'):
        groups, src, unknown = plan(sub)
        if not groups:
            continue
        dates = sorted(groups.keys(), reverse=True)
        keep, move = dates[:a.keep], dates[a.keep:]
        print('[%s] 共 %d 个日期，保留 %d 个（%s ~ %s），归档 %d 个' % (
            sub, len(dates), len(keep), keep[-1] if keep else '-', keep[0] if keep else '-', len(move)))
        for d in move:
            for fn in groups[d]:
                total += 1
                dst_dir = os.path.join(ARCHIVE, sub)
                print('   %s %s' % ('移动' if a.apply else '将移动', fn))
                if a.apply:
                    os.makedirs(dst_dir, exist_ok=True)
                    shutil.move(os.path.join(src, fn), os.path.join(dst_dir, fn))
        if unknown:
            print('   [保留] %d 个文件名无日期，不处理：%s' % (len(unknown), ', '.join(unknown[:5])))
    if not a.apply:
        print('\n（计划预览，加 --apply 才会真正移动）')
    else:
        print('\n已归档 %d 个文件到 data/archive/' % total)
    return 0


if __name__ == '__main__':
    sys.exit(main())