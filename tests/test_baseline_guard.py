"""基线闸门自检：定版基线日缺 data/prep 时必须停下，而不是偷偷重抓。

背景（2026-12-20 实测）：只 clone 不还原基线时，旧版本 check_env 全绿、
review_engine 会直接用接口重抓 12-18，写出一份"能出报告但与验收基线不一致"的分析，
md5 从此对不上，而且全程不报错。
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from common import baseline_guard as B


def _fixture(tmp):
    """造一个假的仓库结构：_起点数据/prep_20261218 里有基线，data/prep 里空。"""
    base = os.path.join(tmp, '_起点数据')
    prep = os.path.join(tmp, 'data', 'prep')
    bd = os.path.join(base, 'prep_20261218')
    os.makedirs(bd, exist_ok=True)
    os.makedirs(prep, exist_ok=True)
    for fn in ('review_analysis_2026-12-18.json', 'verdict_review_2026-12-18.json'):
        json.dump({'x': 1}, open(os.path.join(bd, fn), 'w', encoding='utf-8'))
    return base, prep, bd


def test_blocks_when_baseline_not_restored():
    tmp = tempfile.mkdtemp()
    base, prep, bd = _fixture(tmp)
    ok, msg = B.check('2026-12-18', prep_dir=prep, base_dir=base)
    assert ok is False
    assert 'review_analysis_2026-12-18.json' in msg
    assert 'restore_baseline.sh' in msg


def test_passes_after_restore():
    tmp = tempfile.mkdtemp()
    base, prep, bd = _fixture(tmp)
    for fn in os.listdir(bd):
        open(os.path.join(prep, fn), 'w', encoding='utf-8').write('{}')
    ok, msg = B.check('2026-12-18', prep_dir=prep, base_dir=base)
    assert ok is True and msg == ''


def test_no_baseline_day_is_never_blocked():
    """普通交易日没有 _起点数据/prep_<ymd>，闸门不该插手。"""
    tmp = tempfile.mkdtemp()
    base, prep, _bd = _fixture(tmp)
    ok, _msg = B.check('2026-12-21', prep_dir=prep, base_dir=base)
    assert ok is True


def test_force_rebuild_bypasses():
    tmp = tempfile.mkdtemp()
    base, prep, _bd = _fixture(tmp)
    ok, _msg = B.check('2026-12-18', prep_dir=prep, base_dir=base, allow_rebuild=True)
    assert ok is True


def test_env_var_bypasses(monkeypatch=None):
    tmp = tempfile.mkdtemp()
    base, prep, _bd = _fixture(tmp)
    old = os.environ.get('JINGJIA_ALLOW_REBUILD')
    os.environ['JINGJIA_ALLOW_REBUILD'] = '1'
    try:
        ok, _msg = B.check('2026-12-18', prep_dir=prep, base_dir=base)
        assert ok is True
    finally:
        if old is None:
            os.environ.pop('JINGJIA_ALLOW_REBUILD', None)
        else:
            os.environ['JINGJIA_ALLOW_REBUILD'] = old
