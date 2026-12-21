# -*- coding: utf-8 -*-
"""即时备案清单（scripts/archive_now.py）：按任务收产物、回执去重、变化重传、整包覆盖。"""
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location('archive_now', os.path.join(ROOT, 'scripts', 'archive_now.py'))
an = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(an)

D = '2026-12-22'


def _env(tmp_path, monkeypatch):
    reports = tmp_path / 'reports'
    prep = tmp_path / 'prep'
    data = tmp_path / 'data'
    for p in (reports, prep, data, tmp_path / 'logs'):
        p.mkdir()
    monkeypatch.setattr(an, 'REPORTS', str(reports))
    monkeypatch.setattr(an, 'PREP', str(prep))
    monkeypatch.setattr(an, 'DATA', str(data))
    monkeypatch.setattr(an, 'LOGS', str(tmp_path / 'logs'))
    return reports, prep, data


def _w(p, text='x'):
    p.write_text(text, encoding='utf-8')
    return str(p)


def test_collect_auction_and_remote_layout(tmp_path, monkeypatch):
    reports, prep, _ = _env(tmp_path, monkeypatch)
    _w(reports / ('%s竞价结论.md' % D))
    _w(prep / ('verdict_auction_%s.json' % D))
    items = dict((rel, local) for local, rel in an.collect('auction', D))
    assert 'reports/%s竞价结论.md' % D in items
    assert 'prep/verdict_auction_%s.json' % D in items
    assert an.remote_dir(D).endswith('12月22日')


def test_close_does_not_swallow_other_tasks(tmp_path, monkeypatch):
    reports, prep, _ = _env(tmp_path, monkeypatch)
    _w(reports / '12月22日收盘复盘.md')
    _w(prep / ('verdict_review_%s.json' % D))
    _w(prep / ('judge_request_auction_%s.json' % D))     # 竞价的不该被收盘收走
    _w(prep / ('verdict_intraday_%s_1030.json' % D))     # 盘中观察的也不该
    rels = [rel for _, rel in an.collect('close', D)]
    assert 'prep/verdict_review_%s.json' % D in rels
    assert not [r for r in rels if 'auction' in r or 'intraday' in r]


def test_intraday_label_scoped(tmp_path, monkeypatch):
    reports, prep, _ = _env(tmp_path, monkeypatch)
    for lb in ('1030', 'noon'):
        _w(reports / ('%s-intraday-observation-%s-text.md' % (D, lb)))
        _w(prep / ('verdict_intraday_%s_%s.json' % (D, lb)))
    rels = [rel for _, rel in an.collect('intraday', D, label='noon')]
    assert rels == ['reports/%s-intraday-observation-noon-text.md' % D,
                    'prep/verdict_intraday_%s_noon.json' % D]


def test_receipt_makes_it_idempotent_and_detects_change(tmp_path, monkeypatch):
    reports, prep, _ = _env(tmp_path, monkeypatch)
    p = _w(reports / '12月22日中午复盘.md')
    assert len(an.pending(D, ['noon'])) == 1
    an.mark(D, 'reports/12月22日中午复盘.md')
    assert an.pending(D, ['noon']) == []
    # 文件变了（大小或 mtime 变）要重新备案
    _w(reports / '12月22日中午复盘.md', 'x' * 50)
    assert len(an.pending(D, ['noon'])) == 1


def test_mark_zip_covers_all_pending(tmp_path, monkeypatch):
    reports, prep, _ = _env(tmp_path, monkeypatch)
    _w(reports / ('%s竞价结论.md' % D))
    _w(reports / '12月22日中午复盘.md')
    assert len(an.pending(D)) == 2
    rc = an.load_receipt(D)
    up = rc.setdefault('uploaded', {})
    for f in an.pending(D):
        up[f['remote']] = {'covered_by': '归档包/12月22日-数据归档.zip'}
    an.save_receipt(D, rc)
    assert an.pending(D) == []
    saved = json.load(open(an._receipt_path(D), encoding='utf-8'))
    assert saved['uploaded']['reports/%s竞价结论.md' % D]['covered_by'].endswith('.zip')


def test_zip_collect_includes_overnight_and_reports_prefix(tmp_path, monkeypatch):
    """整包清单必须收「盘前那份」隔夜简报，并且报告类统一放 reports/ 下。

    2026-12-21 的漏收就是这里：collect 只认「收盘/中午复盘 + prep + 竞价结论」，
    `*竞价前隔夜消息.md` 不在名单，一份都没进过包。
    """
    import datetime
    import importlib
    hb = importlib.import_module('hidden_files.baidu_archive')
    monkeypatch.setattr(hb, 'HERE', str(tmp_path))
    reps = tmp_path / 'data' / 'reports'
    reps.mkdir(parents=True)
    today = datetime.date.today()
    md = '%d月%d日' % (today.month, today.day)
    for n in ('%s竞价前隔夜消息.md' % md, '%s中午复盘.md' % md, '%s竞价结论.md' % today.strftime('%Y-%m-%d')):
        (reps / n).write_text('x', encoding='utf-8')
    rels = [rel for _, rel in hb.collect(today.strftime('%Y-%m-%d'))]
    assert 'reports/%s竞价前隔夜消息.md' % md in rels
    assert 'reports/%s中午复盘.md' % md in rels
    assert 'reports/%s竞价结论.md' % today.strftime('%Y-%m-%d') in rels
    assert len(rels) == len(set(rels)), '清单不该有重复项'
