# -*- coding: utf-8 -*-
"""测试/试跑沙箱：正式跑不碰测试数据，测试数据单独落目录。

用法（入口脚本第一件事，必须在定义输出目录常量之前）：
    from common import sandbox
    sandbox.bootstrap()            # 扫 sys.argv / 环境变量，开启后把所有输出重定向

- 正式跑（默认）：所有路径原样，写 data/ 与 data/reports。
- 测试跑：命令行带 --dry-run 或 --test，或环境变量 JINGJIA_DRY_RUN=1，
  则所有输出重定向到  data_test/<run_id>/<原相对路径>，例如
  data/prep/x.json → data_test/20261219-1530-手动试跑/prep/x.json
  绝不允许落进正式 data/；同时禁止发邮件。
- run_id 可用 --test-tag 或 JINGJIA_TEST_TAG 指定，默认 "20261219-1523-试跑" 式自动生成。
"""
import os
import sys
import shutil
import datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_ROOT = os.path.join(_ROOT, 'data_test')
_STATE = {'dry': False, 'run_id': None}


def _truthy(v):
    return str(v).strip().lower() in ('1', 'true', 'yes', 'on')


def bootstrap(argv=None):
    """只应调用一次；在模块级常量定义前调用。返回是否处于测试态。"""
    if _STATE['dry']:
        return True          # 同一进程内重复 bootstrap：沿用首次的 run_id，不重复打印/镜像
    _global = argv is None
    argv = list(sys.argv if argv is None else argv)
    dry = any(a in ('--dry-run', '--test') for a in argv) or _truthy(os.environ.get('JINGJIA_DRY_RUN'))
    if not dry:
        return False
    tag = os.environ.get('JINGJIA_TEST_TAG')
    for i, a in enumerate(argv):
        if a == '--test-tag' and i + 1 < len(argv):
            tag = argv[i + 1]
    _STATE['dry'] = True
    _STATE['run_id'] = tag or datetime.datetime.now().strftime('%Y%m%d-%H%M-试跑')
    _mirror_inputs()
    os.environ['JINGJIA_DRY_RUN'] = '1'
    os.environ['JINGJIA_NO_EMAIL'] = '1'      # 测试态一律不发邮件
    os.environ['JINGJIA_TEST_TAG'] = _STATE['run_id']
    # 把沙箱专用参数从 argv 里摘掉，避免各脚本 argparse 报"未知参数"
    if _global:
        rest, skip = [], False
        for a in sys.argv[1:]:
            if skip:
                skip = False
                continue
            if a in ('--dry-run', '--test'):
                continue
            if a == '--test-tag':
                skip = True
                continue
            rest.append(a)
        sys.argv = [sys.argv[0]] + rest
    print('[沙箱] ' + describe())
    return True


def is_dry():
    return _STATE['dry'] or _truthy(os.environ.get('JINGJIA_DRY_RUN'))


def run_id():
    return _STATE['run_id'] or os.environ.get('JINGJIA_TEST_TAG') or '未命名试跑'


def redirect(path):
    """把正式输出路径改到测试目录（仅在测试态生效）。"""
    if not is_dry():
        return path
    ap = os.path.abspath(path)
    root = os.path.abspath(_ROOT)
    if ap.startswith(os.path.join(root, 'data') + os.sep):
        rel = os.path.relpath(ap, os.path.join(root, 'data'))
    elif ap == os.path.join(root, 'data'):
        rel = ''
    elif ap.startswith(TEST_ROOT):
        return ap
    else:
        raise RuntimeError('沙箱只重定向 data/ 下的路径，收到：%s' % path)
    return os.path.join(TEST_ROOT, run_id(), rel) if rel else os.path.join(TEST_ROOT, run_id())


def guard_write(path):
    """写盘前自检：测试态下不允许写正式 data/。"""
    if not is_dry():
        return path
    ap = os.path.abspath(path)
    if ap.startswith(os.path.join(os.path.abspath(_ROOT), 'data') + os.sep):
        raise RuntimeError('测试态禁止写正式目录：%s（应走 sandbox.redirect）' % path)
    return path


def _mirror_inputs():
    """测试态先把"输入型"正式数据拷进本次测试目录，让脚本照常读、但只往测试目录写。

    只拷小文件（预备文件、池子主文件与历史索引、成交额历史），不含 27M 的 K 线缓存。

    2026-12-19 修复：原实现按文件名顺序累加、超 2M 就 break，data/prep 一涨到 2.3M
    就把排在后面的 `verdict_*.json`（判定结论，报告的唯一判定来源）整批跳过，
    沙箱跑出来的报告判定全是"待判定"。改为：按体积从小到大拷、单文件超 512KB 跳过、
    总上限 8MB，并显式排除 zip/日志。这样小体积的关键输入（verdict / auction_picks /
    next_auction_prep）永远先落地，大文件（review_analysis、board_flow）让位。
    """
    dst_root = os.path.join(TEST_ROOT, _STATE['run_id'])
    SKIP_EXT = ('.zip', '.log', '.tmp')
    FILE_LIMIT = 512 * 1024
    pairs = [('prep', os.path.join(_ROOT, 'data', 'prep'), 8 * 1024 * 1024),
             ('history/pool', os.path.join(_ROOT, 'data', 'history', 'pool'), 8 * 1024 * 1024)]
    for sub, src, limit in pairs:
        if not os.path.isdir(src):
            continue
        dst = os.path.join(dst_root, sub)
        os.makedirs(dst, exist_ok=True)
        files = []
        for fn in os.listdir(src):
            sp = os.path.join(src, fn)
            if not os.path.isfile(sp) or fn.lower().endswith(SKIP_EXT):
                continue
            files.append((os.path.getsize(sp), fn, sp))
        files.sort()          # 小的先拷，保证关键判定文件不被大文件挤掉
        total = 0
        for size, fn, sp in files:
            if size > FILE_LIMIT:
                continue
            if total + size > limit:
                break
            total += size
            # 不覆盖本 run_id 已产出的文件：复跑同一目录时以本轮结果为准
            if os.path.exists(os.path.join(dst, fn)):
                continue
            shutil.copy2(sp, os.path.join(dst, fn))
    pool = os.path.join(_ROOT, 'data', 'new_high_pool.json')
    if os.path.exists(pool):
        shutil.copy2(pool, os.path.join(dst_root, 'new_high_pool.json'))
    hist = os.path.join(_ROOT, 'data', 'history', 'market_amount.jsonl')
    if os.path.exists(hist):
        os.makedirs(os.path.join(dst_root, 'history'), exist_ok=True)
        shutil.copy2(hist, os.path.join(dst_root, 'history', 'market_amount.jsonl'))


def describe():
    return ('测试态，输出目录＝%s（run_id=%s，不发邮件）' % (os.path.join(TEST_ROOT, run_id()), run_id())
            if is_dry() else '正式态，输出目录＝data/')
