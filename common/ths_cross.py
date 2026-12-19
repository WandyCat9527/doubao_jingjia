# -*- coding: utf-8 -*-
"""
同花顺交叉校验层（中午复盘 / 收盘复盘共用）。

定位：**只做对照，不改主口径**。
  主口径始终是东财涨停/炸板/跌停池；同花顺池与连板天梯只用来核对，
  对不上就标「口径冲突」，不选边、不相减、不替换任何数字。

同时把同花顺独有的三个字段带出来给报告用：
  1) limit_up_reason  涨停原因（东财池没有）
  2) seal_money / max_seal_money  封单额 / 最大封单额
  3) limit_up_ladder  连板天梯（按 2板/3板/4板… 分层，含 seal_nextday）

失败一律返回 None / 空结构，由调用方写「未核实」，不抛异常阻塞主流程。
"""
import os
import sys
import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import ths_source as ths  # noqa: E402


def _pool(kind, date_str=None):
    """按交易日取同花顺池（必须显式带 date_ms，否则接口回退到服务端当天）。"""
    try:
        return ths.limit_pool(kind, date_str=date_str) or None
    except Exception:
        return None


def _ladder(date_str):
    """连板天梯（当日那一条）。返回 {'max': n, 'layers': {2:x,...}, 'names': {}}"""
    try:
        items = ths.limit_up_ladder() or []
    except Exception:
        return None
    cur = None
    for it in items:
        if str(it.get('date') or '').startswith(date_str):
            cur = it
            break
    if not cur:
        return None
    boards = cur.get('boards') or {}
    layers, names = {}, {}
    for key, arr in boards.items():
        if not isinstance(arr, list) or not arr:
            continue
        n = max([int(x.get('board_num') or 0) for x in arr] or [0])
        if n <= 1:
            continue
        layers[n] = layers.get(n, 0) + len(arr)
        names.setdefault(n, []).extend([x.get('name') for x in arr if x.get('name')])
    if not layers:
        return {'max': 0, 'layers': {}, 'names': {}}
    return {'max': max(layers), 'layers': layers, 'names': names}


def fmt_money(x):
    """封单额 → 亿元/万元。"""
    try:
        v = float(x)
    except Exception:
        return '未核实'
    if v >= 1e8:
        return '%.2f亿' % (v / 1e8)
    if v >= 1e4:
        return '%.0f万' % (v / 1e4)
    return '%.0f元' % v


def fmt_seal_time(s):
    """同花顺首封时间 '09:31' → '09:31:00'。"""
    s = str(s or '').strip()
    if not s:
        return '未核实'
    return s if s.count(':') >= 2 else '%s:00' % s


def check(date_str, em, replay=False):
    """交叉校验。

    em: {'lu_tot','lb_tot','ld_tot','max_lbc','space_name'}  东财主口径
    返回 dict：
      ok / up_cnt / br_cnt / dn_cnt / max_board / space_name / layers /
      by_code（code → {reason, seal, max_seal, cnt, open_times, seal_time}）/
      conflicts（口径冲突，逐条中文） / notes（时点等说明） / fetched_at
    任何一项抓取失败，对应字段为 None，并在 notes 里写明「未核实」。
    """
    em = em or {}
    up, br, dn = _pool('up', date_str), _pool('break', date_str), _pool('down', date_str)
    lad = _ladder(date_str)

    by_code = {}
    for x in (up or []):
        code = str(x.get('ticker') or x.get('thscode') or '').split('.')[0]
        if not code:
            continue
        by_code[code] = {
            'name': x.get('name'),
            'reason': (x.get('limit_up_reason') or '').strip() or None,
            'seal': x.get('seal_money'),
            'max_seal': x.get('max_seal_money'),
            'cnt': int(x.get('continue_day_cnt') or 1),
            'open_times': int(x.get('open_times') or 0),
            'seal_time': fmt_seal_time(x.get('limit_up_time')),
            'max_seal_time': None,
        }

    conflicts, notes = [], []
    lu_e, lb_e, ld_e = em.get('lu_tot'), em.get('lb_tot'), em.get('ld_tot')
    lu_t, lb_t, ld_t = (len(up) if up is not None else None,
                        len(br) if br is not None else None,
                        len(dn) if dn is not None else None)

    for label, a, bb in (('涨停', lu_e, lu_t), ('炸板', lb_e, lb_t), ('跌停', ld_e, ld_t)):
        if a is None or bb is None:
            notes.append('%s家数校验未核实（%s一侧抓取失败）' % (label, '同花顺' if bb is None else '东财'))
        elif a != bb:
            conflicts.append('%s家数 东财%d/同花顺%d（差%d）' % (label, a, bb, bb - a))

    em_max, em_name = int(em.get('max_lbc') or 0), em.get('space_name')
    th_max = (lad or {}).get('max') if lad else None
    th_name = None
    if lad and th_max:
        th_name = ((lad.get('names') or {}).get(th_max) or [None])[0]
    if th_max is None:
        notes.append('连板天梯校验未核实')
    elif em_max and th_max and em_max != th_max:
        conflicts.append('空间板高度 东财%d板(%s)/同花顺%d板(%s)' % (
            em_max, em_name or '未核实', th_max, th_name or '未核实'))
    elif em_max and th_max and em_max == th_max and em_name and th_name and em_name != th_name:
        # 同高度但龙头名不同：常见于同板数并列，先看东财那只是否在该层名单里
        layer_names = ((lad or {}).get('names') or {}).get(th_max) or []
        if em_name in layer_names:
            notes.append('空间板同为%d板，存在并列（东财取%s、同花顺取%s），高度一致不算冲突'
                         % (th_max, em_name, th_name))
        else:
            conflicts.append('空间板 东财%s(%d板)/同花顺%s(%d板)' % (em_name, em_max, th_name, th_max))

    if replay:
        notes.append('同花顺池取的是当日终态（非11:30快照），家数差异含时点因素')
    if up is None and br is None and dn is None and lad:
        notes.append('同花顺涨跌停池返回空（非交易日或当日池未更新），仅连板天梯参与校验')

    return {
        'ok': bool(up is not None or lad is not None),
        'up_cnt': lu_t, 'br_cnt': lb_t, 'dn_cnt': ld_t,
        'max_board': th_max, 'space_name': th_name,
        'layers': (lad or {}).get('layers') or {},
        'by_code': by_code,
        'conflicts': conflicts, 'notes': notes,
        'fetched_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }


def layers_text(layers, limit=6):
    """{2:6,3:1,4:1} → '2连板6只、3连板1只、4连板1只'"""
    if not layers:
        return '未核实'
    norm = {}
    for k, v in layers.items():
        try:
            norm[int(k)] = int(v)
        except Exception:
            continue
    ks = sorted(norm)
    seg = ['%d连板%d只' % (k, norm[k]) for k in ks[:limit]]
    if len(ks) > limit:
        seg.append('%d板以上%d只' % (ks[limit], sum(norm[k] for k in ks[limit:])))
    return '、'.join(seg)


def verdict(conflicts):
    return '一致' if not conflicts else '口径冲突（主口径取东财）'
