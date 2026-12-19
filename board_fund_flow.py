#!/usr/bin/env python3
"""板块资金流（东财板块列表接口）

取东财**行业板块 + 概念板块**两类，每块：今日/5日/10日主力净额与净占比、
超大单/大单/中单/小单四档、板块涨跌幅、成交额、涨跌家数、领涨股。

口径（2026-12-19 用户定）：
  · 数据源＝东财板块列表接口（与竞价板块扫描同一个接口），自己写脚本取数，无外部包。
  · 主力＝东财自己的定义（超大单＋大单净额），**不是交易所官方数据**，各家口径不完全一致。
  · 只用来互证板块真假，**不改买点、不改仓位**。
  · 收盘后取；节点断连换东财节点重试；全部取不到就写"未核实"，不编。

用法：
  python3 board_fund_flow.py --date 2026-12-18
  python3 board_fund_flow.py --date 2026-12-18 --kind industry
  python3 board_fund_flow.py --date 2026-12-18 --no-email
"""
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from common import datasource as ds

DATA = sandbox.redirect(os.path.join(HERE, 'data'))
PREP = os.path.join(DATA, 'prep')

FIELDS_CN = [
    ('name', '板块'), ('pct', '涨跌幅%'), ('amount', '成交额'),
    ('main_net', '主力净额'), ('main_pct', '主力净占比%'),
    ('xl_net', '超大单净额'), ('lg_net', '大单净额'),
    ('md_net', '中单净额'), ('sm_net', '小单净额'),
    ('main_net5', '5日主力净额'), ('main_pct5', '5日净占比%'),
    ('main_net10', '10日主力净额'), ('main_pct10', '10日净占比%'),
    ('up', '涨家数'), ('down', '跌家数'), ('leader', '领涨股'), ('leader_pct', '领涨幅%'),
]


def _yi(v):
    """净额/成交额统一成亿。"""
    try:
        return round(float(v) / 1e8, 2)
    except Exception:
        return None


def fetch(kind='concept', verbose=True, date_str=None, days=10):
    rows = ds.em_board_fund_flow(kind, verbose=verbose, date_str=date_str)
    # 5日/10日主力净额：数据中心报表只有当日档，这里逐日回补后由脚本累加（净占比无成交额可累，留空）
    try:
        multi = ds.em_board_fund_flow_multi(kind, days=days, end_date=date_str)
    except Exception:
        multi = {}
    if multi:
        for r in rows:
            m = multi.get(r.get('name'))
            if not m:
                continue
            # 只有真的回补到多日才写 5/10 日；只回补到 1 天就留空 + 记原因，绝不拿当日值冒充累计
            _d5, _d10 = m.get('days_used5'), m.get('days_used10')
            r['days_used5'], r['days_used10'] = _d5, _d10
            if m.get('net5') is not None and (_d5 or 0) >= 2:
                r['main_net5'] = m['net5'] * 1e8
            if m.get('net10') is not None and (_d10 or 0) >= 2:
                r['main_net10'] = m['net10'] * 1e8
            if (_d5 or 0) < 2:
                r['note5'] = '该板块近%d个交易日资金流报表只回补到%d日（东财概念资金流仅提供当日档），5/10日累计不给' % (
                    days, _d5 or 0)
    out = []
    for r in rows:
        row = dict(r)
        for k in ('amount', 'main_net', 'xl_net', 'lg_net', 'md_net', 'sm_net',
                  'main_net5', 'xl_net5', 'lg_net5', 'md_net5', 'sm_net5',
                  'main_net10', 'xl_net10', 'lg_net10', 'md_net10', 'sm_net10'):
            if k in row:
                row[k + '_yi'] = _yi(row[k]) if row[k] is not None else None
        out.append(row)
    return out


def render_md(date_str, data):
    _src = ((data.get('concept') or {}).get('source') or (data.get('industry') or {}).get('source') or '')
    L = ['## 板块资金流（%s，东财板块列表接口%s）' % (
        date_str, '·数据中心报表' if 'datacenter' in str(_src) else ''), '']
    L.append('口径：主力＝东财定义（超大单＋大单净额），非交易所官方数据，各家口径不完全一致；'
             '只互证板块真假，不改买点与仓位。')
    L.append('')
    for kind, label in (('industry', '行业板块'), ('concept', '概念板块')):
        blk = (data.get(kind) or {})
        rows = blk.get('rows') or []
        L.append('### %s（%d 个）' % (label, len(rows)))
        L.append('')
        if not blk.get('ok') or not rows:
            L.append('**未核实**：东财板块列表接口本次不可达（%s）。不编数据，复盘相应位置写未核实。'
                     % (blk.get('note') or '未知原因'))
            L.append('')
            continue
        top = sorted(rows, key=lambda r: -(r.get('main_net') or -1e18))[:8]
        bot = sorted(rows, key=lambda r: (r.get('main_net') if r.get('main_net') is not None else 1e18))[:5]
        def _pct(v):
            return ('%.2f%%' % float(v)) if v is not None else '未核实'

        def _ud(r):
            if r.get('up') is not None or r.get('down') is not None:
                return '涨跌家数%s/%s' % (r.get('up'), r.get('down'))
            return '涨跌幅%s（家数未核实）' % _pct(r.get('pct'))

        L.append('主力净流入前 8：%s。' % '；'.join(
            '%s %s亿（净占比%s、%s、领涨%s）' % (
                r.get('name'), r.get('main_net_yi'), _pct(r.get('main_pct')),
                _ud(r), r.get('leader')) for r in top))
        L.append('')
        L.append('主力净流出前 5：%s。' % '；'.join(
            '%s %s亿（净占比%s、%s）' % (r.get('name'), r.get('main_net_yi'),
                                      _pct(r.get('main_pct')), _ud(r)) for r in bot))
        if any(r.get('main_net5') is None for r in rows):
            L.append('')
            L.append('*5日/10日主力净额：数据中心只有当日档，脚本按最近10个交易日逐日回补后累加，'
                     '取不到的板块写未核实；5日/10日净占比因无法累加成交额，一律不给。*')
        L.append('')
    L.append('*资金流只作互证：板块涨幅与主力净额同向＝真加强；涨幅靠前但主力净流出＝拉高出货嫌疑，需与涨停梯队并看。*')
    return '\n'.join(L)


def main():
    ap = argparse.ArgumentParser(description='板块资金流（东财板块列表接口）')
    ap.add_argument('--date', help='交易日 YYYY-MM-DD（默认今天）')
    ap.add_argument('--kind', choices=['concept', 'industry', 'both'], default='both')
    ap.add_argument('--no-email', action='store_true')
    args = ap.parse_args()
    date_str = args.date or datetime.date.today().strftime('%Y-%m-%d')

    kinds = ['industry', 'concept'] if args.kind == 'both' else [args.kind]
    data = {'date': date_str, 'source': '东财板块列表（优先 datacenter 报表，失败回 push2 clist）',
            'def': '主力=超大单+大单净额（东财口径，非交易所官方）',
            'usage': '只互证板块真假，不改买点仓位'}
    for k in kinds:
        rows = fetch(k, date_str=date_str)
        _src = (rows[0].get('source') if rows else None)
        data[k] = {'ok': bool(rows), 'rows': rows, 'source': _src,
                   'note': ('' if rows else
                            'push2/push2his 全部节点 503（upstream connect error，网关层拦截）'
                            '且数据中心报表无该日数据，写未核实')}
        print('[%s] %s 个板块%s' % (k, len(rows), '' if rows else '（不可达，写未核实）'))

    os.makedirs(PREP, exist_ok=True)
    fp = os.path.join(PREP, 'board_flow_%s.json' % date_str)
    tmp = fp + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, fp)
    md = render_md(date_str, data)
    fpm = os.path.join(PREP, 'board_flow_%s.md' % date_str)
    open(fpm, 'w', encoding='utf-8').write(md)
    print('[落盘]', fp)

    if not args.no_email and os.environ.get('JINGJIA_NO_EMAIL') != '1':
        if any((data.get(k) or {}).get('ok') for k in kinds):
            try:
                from common import mailer
                mailer.send_report_email('板块资金流 %s' % date_str, md)
                print('[邮件] 已发送')
            except Exception as e:
                print('[邮件] 跳过:', e)
        else:
            print('[邮件] 全部不可达，不发送（避免发一份空表）')


if __name__ == '__main__':
    main()
