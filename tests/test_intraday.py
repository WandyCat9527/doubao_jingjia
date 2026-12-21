# -*- coding: utf-8 -*-
"""盘中观察（intraday.py）纯函数测试：修复股识别、分时摘要、标签与路径、只发本人。

不碰网络、不碰真实 prep 文件，只测可复算的规则。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import intraday  # noqa: E402


def _mk(p1, p2, name='测试股'):
    return {'stages': {'0920': {'data': {'1.SH': {'name': name, 'indicative_pct': p1}}},
                       '092430': {'data': {'1.SH': {'name': name, 'indicative_pct': p2}}}}}


def test_repair_candidate_jump_up_but_still_low_open():
    """末段上跳 3.5 点、但仍低开 -1.0% → 是修复候选。"""
    r = intraday.repair_candidates(_mk(-4.5, -1.0))
    assert len(r) == 1
    assert r[0]['jump'] == 3.5 and r[0]['pct_092430'] == -1.0


def test_repair_candidate_excludes_already_high_open():
    """上跳够大但已高开 +3% → 不是「低开修复」，剔除。"""
    assert intraday.repair_candidates(_mk(-2.0, 3.0)) == []


def test_repair_candidate_excludes_small_jump():
    """上跳只有 1 点 → 不算修复。"""
    assert intraday.repair_candidates(_mk(-3.0, -2.0)) == []


def test_repair_candidate_missing_stage_is_silent():
    """只有一档（09:24:30 还没采到）→ 不报错、不出候选。"""
    s = {'stages': {'0920': {'data': {'1.SH': {'name': 'x', 'indicative_pct': -1.0}}}}}
    assert intraday.repair_candidates(s) == []


def test_sent_marker_naming():
    """防重标记必须按 日期+档位 命名，10:30 与 14:00 互不覆盖。"""
    a = intraday.sent_marker('1030', '2026-12-21')
    b = intraday.sent_marker('1400', '2026-12-21')
    assert a.endswith('2026-12-21-intraday-observation-1030-email-sent.json')
    assert b.endswith('2026-12-21-intraday-observation-1400-email-sent.json')
    assert a != b


def test_pct_and_yi_helpers():
    assert intraday._pct(None) == '未核实'
    assert intraday._pct(1.234) == '+1.23%'
    assert intraday._yi(8998.69e8).startswith('8998')


def test_intraday_ref_skips_before_release():
    """上线日（2026-12-21）之前一律不插行：12-18 定版报告要逐字节不变。"""
    from common import intraday_ref as r
    lines, ev = r.lines('2026-12-18')
    assert lines == [] and ev == {}


def test_intraday_ref_writes_uncollected_after_release():
    """上线日之后没采集到 → 写「未采集」，不补跑。"""
    from common import intraday_ref as r
    lines, _ = r.lines('2099-01-05')
    assert len(lines) == 1 and '未采集' in lines[0]


def test_intraday_ref_reads_snapshot_and_verdict(tmp_path, monkeypatch):
    """有快照 + 有判定 → 行里带结论文本。"""
    from common import intraday_ref as r
    monkeypatch.setattr(r, 'REPORTS', str(tmp_path / 'reports'))
    monkeypatch.setattr(r, 'PREP', str(tmp_path / 'prep'))
    import os
    os.makedirs(str(tmp_path / 'reports'))
    os.makedirs(str(tmp_path / 'prep'))
    d = '2026-12-22'
    open(os.path.join(str(tmp_path / 'reports'), '%s-intraday-observation-1030-text.md' % d), 'w').write('x')
    import json
    json.dump({'i2_承接排序': '海南自贸 > 通信设备', 'i12_排序修正': '维持'},
              open(os.path.join(str(tmp_path / 'prep'), 'verdict_intraday_%s.json' % d), 'w'), ensure_ascii=False)
    lines, ev = r.lines(d, ('1030',))
    assert '海南自贸' in lines[0] and '维持' in lines[0]
    assert ev['1030']['path'].endswith('-1030-text.md')
