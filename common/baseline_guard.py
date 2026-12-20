"""基线数据闸门：新机器没跑 restore_baseline.sh 就开跑，会把验收基线悄悄冲掉。

为什么要有它（2026-12-20 实测）：
    只 `git clone` 不还原基线时，`scripts/check_env.sh` 全绿、`run.sh close` 会直接进 review_engine
    用当天接口重抓 12-18 的数据，写出一份"能出报告但和定版基线不一致"的分析结果，
    之后冒烟、第十二章对账全部失真——而且不会报错，只是数字悄悄变了。

规则（只挡"有基线、但 data/ 里没有"这一种情况）：
    - 目标日期在 `_起点数据/prep_<YYYYMMDD>/` 里**有基线**，而 `data/prep/` 里**没有**对应文件 → 硬停，给命令；
    - 目标日期没有基线（正常交易日）→ 放行，不做任何干预；
    - 显式 `--force-rebuild` / 环境变量 `JINGJIA_ALLOW_REBUILD=1` → 放行（用户明确要重建时用）。
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_DIR = os.path.join(HERE, '_起点数据')

# 三个"缺了就跑歪"的文件：分析结果、判定、竞价备选
REQUIRED = ('review_analysis_%s.json', 'verdict_review_%s.json')

HINT = ('先还原 2026-12-18 只读基线，再重出报告：\n'
        '    bash scripts/restore_baseline.sh          # 已存在的文件会跳过，不会覆盖你新跑的数据\n'
        '    bash scripts/smoke_test.sh                # 验收：判定 17/17、章数 14、md5 与基线一致\n'
        '确实要从接口重抓这一天（会得到与定版基线不同的数字），加 --force-rebuild 或 JINGJIA_ALLOW_REBUILD=1。')


def base_dir_for(date_str, base_dir=None):
    ymd = str(date_str or '').replace('-', '')
    d = os.path.join(base_dir or BASE_DIR, 'prep_%s' % ymd)
    return d if os.path.isdir(d) else None


def missing(date_str, prep_dir=None, base_dir=None):
    """返回 [(文件名, 期望路径)]；空列表＝不缺或该日没有基线。"""
    bd = base_dir_for(date_str, base_dir)
    if not bd:
        return []
    prep = prep_dir or os.path.join(HERE, 'data', 'prep')
    out = []
    for pat in REQUIRED:
        fn = pat % date_str
        if os.path.exists(os.path.join(prep, fn)):
            continue
        if os.path.exists(os.path.join(bd, fn)):      # 基线里有，data 里没有 → 该还原
            out.append((fn, os.path.join(prep, fn)))
    return out


def check(date_str, prep_dir=None, base_dir=None, allow_rebuild=False):
    """返回 (ok, message)。ok=False 时调用方应停止本次运行。"""
    if allow_rebuild or os.environ.get('JINGJIA_ALLOW_REBUILD') == '1':
        return True, ''
    miss = missing(date_str, prep_dir=prep_dir, base_dir=base_dir)
    if not miss:
        return True, ''
    names = '、'.join(fn for fn, _ in miss)
    msg = ('[基线闸门] %s 是仓库里的定版基线日，但 data/prep 里缺：%s\n'
           '  直接用接口重跑会写出一份"能出报告、但和验收基线不一致"的数据（不报错，只是数字变了）。\n%s'
           % (date_str, names, HINT))
    return False, msg
