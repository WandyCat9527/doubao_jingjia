#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""即时备案清单：让每个任务跑完就把自己那份产物推到百度网盘 /jingjia/<M月D日>/。

**为什么要这个脚本**：本机没有 rclone / BaiduPCS-Go（`hidden_files/baidu_archive.py`
的 CLI 上传路径在这台机器上一直走"缺工具就跳过"分支），真正的上传通道是对话侧的网盘工具
（本地文件 → FileBatchUpload 取链接 → 解析成直链 → file_upload_by_url）。这条链路只能由
Agent 在任务执行时调用，所以脚本负责**算清楚"这次该传哪几个文件、传到哪个路径"**，
并且用回执保证不重复传、漏了能补。

用法：
    python3 scripts/archive_now.py --date 2026-12-21                # 列出当日待备案（全部任务）
    python3 scripts/archive_now.py --task auction --date 2026-12-21 # 只看某个任务
    python3 scripts/archive_now.py --date 2026-12-21 --json         # 机器可读
    python3 scripts/archive_now.py --date 2026-12-21 --mark reports/xxx.md  # 传成功后回填回执

约定：
- 网盘目录 `/jingjia/<M月D日>/`，内部结构与当日归档包一致：`reports/`、`prep/`、`logs/`；
- 回执存 `data/prep/archive_receipt_<date>.json`，按 remote 记录 size/mtime，文件变了会重传；
- 只列**存在且未备案（或已变）**的文件，幂等，可反复跑。
"""
import argparse
import datetime
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, 'data')
REPORTS = os.path.join(DATA, 'reports')
PREP = os.path.join(DATA, 'prep')
LOGS = os.path.join(HERE, 'logs')
BASE_REMOTE = '/jingjia'

TASKS = ('overnight', 'auction', 'noon', 'intraday', 'newhigh', 'close')


def _md(date_str):
    d = datetime.date(*[int(x) for x in date_str.split('-')])
    return '%d月%d日' % (d.month, d.day)


def _stamp(date_str):
    return date_str.replace('-', '')


def _mtime_date(p):
    return datetime.date.fromtimestamp(os.path.getmtime(p)).strftime('%Y-%m-%d')


def _exists(items):
    out = []
    for p, rel in items:
        if p and os.path.exists(p) and os.path.isfile(p):
            out.append((p, rel))
    return out


def collect(task, date_str, label=None):
    """返回 [(本地绝对路径, 网盘内相对路径)]。相对路径相对 /jingjia/<M月D日>/。"""
    d, md, tag = date_str, _md(date_str), _stamp(date_str)
    items = []

    if task == 'overnight':
        for p in sorted(glob.glob(os.path.join(REPORTS, '*竞价前隔夜消息.md'))):
            if _mtime_date(p) == d:
                items.append((p, 'reports/' + os.path.basename(p)))
        items += [(os.path.join(PREP, n), 'prep/' + n) for n in (
            'overnight_facts_%s.json' % d, 'verdict_overnight_%s.json' % d,
            'judge_request_overnight_%s.json' % d, 'judge_request_overnight_%s.md' % d)]

    elif task == 'auction':
        items.append((os.path.join(REPORTS, '%s竞价结论.md' % d), 'reports/%s竞价结论.md' % d))
        items += [(os.path.join(PREP, n), 'prep/' + n) for n in (
            'auction_facts_%s.json' % d, 'auction_samples_%s.json' % d, 'collect_%s.json' % d,
            'verdict_auction_%s.json' % d,
            'judge_request_auction_%s.json' % d, 'judge_request_auction_%s.md' % d,
            'next_auction_prep_%s.json' % d)]
        items.append((os.path.join(PREP, 'scan_%s.log' % d), 'logs/scan_%s.log' % d))

    elif task == 'noon':
        items.append((os.path.join(REPORTS, '%s中午复盘.md' % md), 'reports/%s中午复盘.md' % md))
        items += [(os.path.join(PREP, n), 'prep/' + n) for n in (
            'noon_%s.json' % d, 'pattern_facts_%s.json' % d, 'verdict_noon_%s.json' % d,
            'judge_request_noon_%s.json' % d, 'judge_request_noon_%s.md' % d)]

    elif task == 'intraday':
        pat = '%s-intraday-observation-%s-*' % (d, label) if label else '%s-intraday-observation-*' % d
        for p in sorted(glob.glob(os.path.join(REPORTS, pat))):
            items.append((p, 'reports/' + os.path.basename(p)))
        vpat = 'verdict_intraday_%s_%s.json' % (d, label) if label else 'verdict_intraday_%s*' % d
        jpat = 'judge_request_intraday_%s_%s.*' % (d, label) if label else 'judge_request_intraday_%s_*.*' % d
        for p in sorted(glob.glob(os.path.join(PREP, vpat)) + glob.glob(os.path.join(PREP, jpat))):
            items.append((p, 'prep/' + os.path.basename(p)))

    elif task == 'newhigh':
        items.append((os.path.join(DATA, 'new_high_pool.json'), 'new_high_pool.json'))
        items.append((os.path.join(DATA, 'new_high_pool.md'), 'new_high_pool.md'))
        items += [(os.path.join(PREP, n), 'prep/' + n) for n in (
            'new_high_pool_%s.json' % d, 'new_high_pool_%s.md' % d)]

    elif task == 'close':
        items.append((os.path.join(REPORTS, '%s收盘复盘.md' % md), 'reports/%s收盘复盘.md' % md))
        for p in sorted(glob.glob(os.path.join(PREP, '*_%s.json' % d)) +
                        glob.glob(os.path.join(PREP, '*_%s.md' % d))):
            base = os.path.basename(p)
            if base.startswith('archive_'):
                continue
            # 只收收盘复盘自己的判定/请求单；竞价、午盘、隔夜、盘中观察的归各自任务，免得重复传
            if not (base.startswith('review_') or base.startswith('verdict_review_')
                    or base.startswith('judge_request_review_')):
                continue
            items.append((p, 'prep/' + base))
        items.append((os.path.join(PREP, '%s-数据归档.zip' % md), '归档包/%s-数据归档.zip' % md))

    return _exists(items)


def remote_dir(date_str):
    return '%s/%s' % (BASE_REMOTE, _md(date_str))


def _receipt_path(date_str):
    return os.path.join(PREP, 'archive_receipt_%s.json' % date_str)


def load_receipt(date_str):
    fp = _receipt_path(date_str)
    if not os.path.exists(fp):
        return {'date': date_str, 'uploaded': {}}
    try:
        return json.load(open(fp, encoding='utf-8'))
    except Exception:
        return {'date': date_str, 'uploaded': {}}


def save_receipt(date_str, rc):
    os.makedirs(PREP, exist_ok=True)
    json.dump(rc, open(_receipt_path(date_str), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def _lean_keep(rel):
    """精简口径：逐任务即时备案只传「人要看的 + 判定」，大块取数/请求单交给收盘整包。"""
    base = os.path.basename(rel)
    if rel.startswith('reports/'):
        return True
    if base.startswith('verdict_'):
        return True
    if base.endswith('.md') and not base.startswith('judge_request_'):
        return True          # 例如 new_high_pool.md
    return False


def pending(date_str, tasks=None, label=None, receipt=None, lean=False):
    """还没备案（或本地文件已变）的清单。"""
    rc = receipt if receipt is not None else load_receipt(date_str)
    up = rc.get('uploaded') or {}
    out = []
    for t in (tasks or TASKS):
        for p, rel in collect(t, date_str, label=label if t == 'intraday' else None):
            rec = up.get(rel) or {}
            same = (rec.get('size') == os.path.getsize(p) and
                    rec.get('mtime') == int(os.path.getmtime(p)))
            covered = bool(rec.get('covered_by')) and rec.get('size') is None
            if same or covered:
                continue
            if lean and not _lean_keep(rel):
                continue
            out.append({'task': t, 'local': p, 'remote': rel,
                        'dir': '%s/%s' % (remote_dir(date_str), os.path.dirname(rel)),
                        'bytes': os.path.getsize(p)})
    return out


def mark(date_str, rel, ok=True):
    rc = load_receipt(date_str)
    up = rc.setdefault('uploaded', {})
    if ok:
        lp = None
        for t in TASKS:
            for p, r in collect(t, date_str):
                if r == rel:
                    lp = p
        rec = {'at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
        if lp:
            rec.update({'size': os.path.getsize(lp), 'mtime': int(os.path.getmtime(lp)), 'local': lp})
        up[rel] = rec
    else:
        up.pop(rel, None)
    save_receipt(date_str, rc)
    return rc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=datetime.date.today().strftime('%Y-%m-%d'))
    ap.add_argument('--task', default='all', choices=('all',) + TASKS)
    ap.add_argument('--label', help='只对盘中观察有用：1030/1400/noon/close/manual-HHMM')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--mark', help='把某个 remote 标记为已备案')
    ap.add_argument('--unmark', help='撤回某个 remote 的已备案标记')
    ap.add_argument('--mark-zip', help='整包已上传：把当前所有待备案项标记为「已由该压缩包覆盖」，不逐件重传')
    ap.add_argument('--lean', action='store_true',
                    help='精简口径：只列 reports/ 与 verdict_*（大块 prep 交给收盘整包）')
    a = ap.parse_args()

    if a.mark:
        mark(a.date, a.mark, True)
        print('[回执] 已记 %s' % a.mark)
        return 0
    if a.unmark:
        mark(a.date, a.unmark, False)
        print('[回执] 已撤 %s' % a.unmark)
        return 0

    if a.mark_zip:
        # 只标记「压缩包里真的有的」文件：包内路径以 MANIFEST 为准，别把没打进去的也标成已备案
        zp = os.path.join(PREP, a.mark_zip.split('/')[-1])
        inside = None
        if os.path.exists(zp):
            import zipfile
            try:
                with zipfile.ZipFile(zp) as _z:
                    inside = set(_z.namelist())
            except Exception:
                inside = None
        rc = load_receipt(a.date)
        up = rc.setdefault('uploaded', {})
        n = 0
        skipped = 0
        for f in pending(a.date):
            if inside is not None and f['remote'] not in inside:
                skipped += 1          # 不在包里 → 保持待备案，下次还会列出来
                continue
            up[f['remote']] = {'at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                               'covered_by': a.mark_zip, 'local': f['local'],
                               'size': os.path.getsize(f['local']),
                               'mtime': int(os.path.getmtime(f['local']))}
            n += 1
        save_receipt(a.date, rc)
        print('[回执] %d 个文件标记为由 %s 覆盖%s' % (
            n, a.mark_zip, ('；%d 个不在包内仍待备案' % skipped) if skipped else ''))
        return 0

    tasks = None if a.task == 'all' else [a.task]
    todo = pending(a.date, tasks, label=a.label, lean=a.lean)
    if a.json:
        print(json.dumps({'date': a.date, 'remote_dir': remote_dir(a.date),
                          'count': len(todo), 'files': todo}, ensure_ascii=False, indent=1))
        return 0
    print('[备案] %s → 网盘 %s' % (a.date, remote_dir(a.date)))
    if not todo:
        have = 0
        for t in (tasks or TASKS):
            for _p, _r in collect(t, a.date, label=a.label if t == 'intraday' else None):
                if (not a.lean) or _lean_keep(_r):
                    have += 1
        if have == 0:
            print('       该任务今日还没有产物（先跑任务，再来备案）')
        else:
            print('       当日产物已全部备案（回执：%s）' % _receipt_path(a.date))
        return 0
    total = sum(f['bytes'] for f in todo)
    print('       待备案 %d 个文件 / %.1f KB' % (len(todo), total / 1024.0))
    for f in todo:
        print('   - %-8s %-58s %7d B  → %s' % (f['task'], f['remote'], f['bytes'], f['dir']))
    print('\n上传方式：FileBatchUpload 取链接 → python3 hidden_files/baidu_archive.py --resolve-url <链接> '
          '→ mcp__baidu_netdisk__file_upload_by_url(dir=<上面的 dir>, filename=<文件名>, url=<直链>)；'
          '每成功一个执行 --mark <remote>。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
