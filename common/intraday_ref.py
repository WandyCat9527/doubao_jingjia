# -*- coding: utf-8 -*-
"""盘中观察快照引用：给中午复盘（第四章）与收盘复盘（第十一章）读 10:30 / 14:00 的结论。

只做两件事：
1. 找快照文件（text / raw / verdict），三者缺一就当"未采集"；
2. 抽三个最关键的判定（承接排序 i2、排序修正 i12、后续重点 i14）成一句话，供章节直接引用。

**缺失不补跑**：补跑拿到的是事后数据，会把结账污染成"早知道"。
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS = os.path.join(ROOT, 'data', 'reports')
PREP = os.path.join(ROOT, 'data', 'prep')

_LABELS = ('1030', '1400')
# 盘中观察上线日：这一天之前的报告不许出现「未采集」这类新行——12-18 定版报告是逐字节基线。
RELEASE = '2026-12-21'
_KEYS = (('i2_承接排序', '承接排序'), ('i12_排序修正', '排序修正'), ('i14_后续重点', '后续重点'))


def _verdict(date_str):
    fp = os.path.join(PREP, 'verdict_intraday_%s.json' % date_str)
    if not os.path.exists(fp):
        return {}
    try:
        d = json.load(open(fp, encoding='utf-8'))
    except Exception:
        return {}
    out = {}
    for k in ('verdicts', 'items', 'answers'):
        v = d.get(k)
        if isinstance(v, dict):
            for kk, vv in v.items():
                out[kk] = vv.get('text') if isinstance(vv, dict) else vv
    for kk, vv in d.items():          # 兼容「顶层直接就是 key: 文本」
        if isinstance(vv, str) and kk.startswith('i'):
            out.setdefault(kk, vv)
    return out


def snapshot(date_str, label):
    """单个档位的快照摘要；没有快照返回 None。"""
    base = os.path.join(REPORTS, '%s-intraday-observation-%s' % (date_str, label))
    files = [p for p in (base + '-text.md', base + '-raw.md') if os.path.exists(p)]
    if not files:
        return None
    v = _verdict(date_str)
    parts = []
    for k, cn in _KEYS:
        t = v.get(k)
        if isinstance(t, str) and t.strip():
            parts.append('%s：%s' % (cn, ' '.join(t.split())[:120]))
    return {'label': label, 'path': files[0], 'verdict': v,
            'line': '；'.join(parts) if parts else '判定未回填（只有快照数，没有结论）'}


def lines(date_str, labels=_LABELS, cn=None):
    """章节里直接可打印的行。返回 (lines, evidence)。"""
    out, ev = [], {}
    for lb in labels:
        s = snapshot(date_str, lb)
        hh = '%s:%s' % (lb[:2], lb[2:])
        if not s:
            continue
        out.append('- %s 盘中观察（快照档 %s）：%s' % (hh, lb, s['line']))
        ev[cn or lb] = {'label': lb, 'text': s['line'], 'path': os.path.basename(s['path'])}
    if not out:
        if date_str < RELEASE:
            return [], {}           # 上线日之前：一个字都不加，保住 12-18 定版基线
        out.append('- 盘中观察快照**未采集**（缺失不补跑：补跑拿到的是事后数据）。')
    return out, ev
