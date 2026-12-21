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


def test_gate_suffix_isolates_verdict_files(tmp_path):
    """同一天多档：suffix 决定 verdict / 请求单文件名，互不覆盖。"""
    import json
    from common import model_gate as mg
    g1 = mg.Gate('intraday', '2026-12-22', prep_dir=str(tmp_path), suffix='noon')
    g1.ask('i1_盘面定性', '第一章', '判情绪')
    jf, mf = g1.save_request()
    assert jf.endswith('judge_request_intraday_2026-12-22_noon.json')
    assert mf.endswith('judge_request_intraday_2026-12-22_noon.md')
    json.dump({'task': 'intraday', 'date': '2026-12-22', 'label': 'noon',
               'judgments': {'i1_盘面定性': '偏强'}},
              open(str(tmp_path / 'verdict_intraday_2026-12-22_noon.json'), 'w'), ensure_ascii=False)

    g2 = mg.Gate('intraday', '2026-12-22', prep_dir=str(tmp_path), suffix='1030')
    assert g2.load() is False, '1030 档不该读到 noon 档判定'
    g1b = mg.Gate('intraday', '2026-12-22', prep_dir=str(tmp_path), suffix='noon')
    assert g1b.load() is True
    assert '偏强' in g1b.fill('结论：〔判定:i1_盘面定性〕')


def test_intraday_ref_does_not_cross_labels(tmp_path, monkeypatch):
    """无后缀老判定文件若标了别的档位，不能被当前档引用。"""
    import json
    import os
    from common import intraday_ref as r
    monkeypatch.setattr(r, 'REPORTS', str(tmp_path / 'reports'))
    monkeypatch.setattr(r, 'PREP', str(tmp_path / 'prep'))
    os.makedirs(str(tmp_path / 'reports'))
    os.makedirs(str(tmp_path / 'prep'))
    d = '2026-12-22'
    for lb in ('1030', 'noon'):
        open(os.path.join(str(tmp_path / 'reports'), '%s-intraday-observation-%s-text.md' % (d, lb)), 'w').write('x')
    json.dump({'label': 'manual-1325', 'judgments': {'i2_承接排序': '属于 13:25 档'}},
              open(os.path.join(str(tmp_path / 'prep'), 'verdict_intraday_%s.json' % d), 'w'), ensure_ascii=False)
    lines, _ = r.lines(d, ('noon', '1030'))
    assert '属于 13:25 档' not in lines[0]
    assert '未回填' in lines[0]
    # 档内自己的判定文件存在时正常引用
    json.dump({'label': 'noon', 'judgments': {'i2_承接排序': '午盘档结论'}},
              open(os.path.join(str(tmp_path / 'prep'), 'verdict_intraday_%s_noon.json' % d), 'w'), ensure_ascii=False)
    lines2, _ = r.lines(d, ('noon',))
    assert '午盘档结论' in lines2[0] and lines2[0].startswith('- 午盘 ')
