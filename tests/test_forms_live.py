# -*- coding: utf-8 -*-
"""三梯队 11 类形态筛（common/forms_live.py）单元测试。

事实字典用 ASCII 关键字覆盖（中文字段名带 % 不能当关键字），映射见 `_f`。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import forms_live as F     # noqa: E402


def _f(name, **kw):
    """默认一只"涨停未开板、量能 2.5 倍"的连板股；用 ASCII 关键字改字段。"""
    base = {'名称': name, '代码': '002000', '连板': 0, '前收': 10.0, '涨停价': 11.0, '跌停价': 9.0,
            '现价': 11.0, '开盘': 10.5, '最高': 11.0, '最低': 10.2, '涨幅%': 10.0,
            '开盘涨幅%': 5.0, '振幅%': 8.0, '涨停': True, '曾触板': True, '跌停': False,
            '曾跌停': False, '曾跌破5%': False, '低开': False, '深水过': False,
            '打开过': False, '未开板': True, '成交额': 8e8, '打开分钟': None,
            '触板时间': '09:30', '回封时间': None, '量能倍数': 2.5, '日K根数': 20}
    m = {'pct': '涨幅%', 'open_pct': '开盘涨幅%', 'amp': '振幅%', 'opened': '打开过',
         'sealed': '未开板', 'touch': '曾触板', 'limit_up': '涨停', 'limit_dn': '跌停',
         'hit_dn': '曾跌停', 'low5': '曾跌破5%', 'deep': '深水过', 'open_min': '打开分钟',
         'amt': '成交额', 'k5': '量能倍数', 'lbc': '连板', 'price': '现价', 'high': '最高',
         'low': '最低', 're_yin': '昨日阴线', 'pre_limit': '前日涨停',
         'plat_rng': '平台幅度%', 'plat_high': '平台高点', 'reopen': '回封时间'}
    for k, v in kw.items():
        base[m.get(k, k)] = v
    return base


class TestBasics(unittest.TestCase):
    def test_limit_pct(self):
        self.assertEqual(F.limit_pct_for('300123', '创业'), 20.0)
        self.assertEqual(F.limit_pct_for('688001', ''), 20.0)
        self.assertEqual(F.limit_pct_for('830001', ''), 30.0)
        self.assertEqual(F.limit_pct_for('002045', ''), 10.0)
        self.assertEqual(F.limit_pct_for('600000', '*ST某某'), 5.0)
        self.assertEqual(F.limit_pct_for('002045', '', 20), 20.0)   # 观察单给了就用给的

    def test_progress(self):
        self.assertIsNone(F.progress_of(2))          # 进度不足15% 不折算
        self.assertEqual(F.progress_of(60), 0.25)
        self.assertEqual(F.progress_of(210), 0.875)

    def test_elapsed_minutes(self):
        import datetime
        self.assertEqual(F.elapsed_minutes(datetime.datetime(2026, 12, 21, 9, 0), ''), 0)
        self.assertEqual(F.elapsed_minutes(datetime.datetime(2026, 12, 21, 10, 30), ''), 60)
        self.assertEqual(F.elapsed_minutes(datetime.datetime(2026, 12, 21, 12, 0), ''), 120)
        self.assertEqual(F.elapsed_minutes(datetime.datetime(2026, 12, 21, 14, 0), ''), 180)
        self.assertEqual(F.elapsed_minutes(datetime.datetime(2026, 12, 21, 15, 30), ''), 240)


class TestFacts(unittest.TestCase):
    def _kline(self, n=20, vol=1000.0):
        return [{'date': '2026-11-%02d' % (i + 1), 'open': 10.0, 'close': 10.2,
                 'high': 10.4, 'low': 9.9, 'volume': vol} for i in range(n)]

    def test_pool_open_times_overrides_minute(self):
        """池里 open_times=5 就是打开过，不能因为分时没拿到就判未开板。"""
        kl = self._kline()
        kl.append({'date': '2026-12-21', 'open': 10.5, 'close': 11.0, 'high': 11.0,
                   'low': 10.2, 'volume': 5000.0})
        s = {'name': '国光电器', 'code': '002045', 'lbc': 3, 'limit_pct': 10}
        q = {'prev_close': 10.0, 'price': 11.0, 'open': 10.5, 'high': 11.0, 'low': 10.2,
             'volume': 5e7, 'amount': 8e8}
        pi = {'open_times': 5, 'first_seal': 93009, 'last_seal': 105215,
              'turnover': 31.2, '_state': '涨停', 'lbc': 4}
        f = F.stock_facts(s, q, kl, None, 210, today='2026-12-21', pool_item=pi)
        self.assertTrue(f['打开过'])
        self.assertFalse(f['未开板'])
        self.assertEqual(f['回封时间'], '10:52')
        self.assertEqual(f['触板时间'], '09:30')
        self.assertEqual(f['打开分钟'], 82)
        self.assertIn('open_times=5', f['开板来源'])
        self.assertEqual(f['天量评级']['quality'], '优质天量')

    def test_sealed_ones(self):
        kl = self._kline()
        kl.append({'date': '2026-12-21', 'open': 11.0, 'close': 11.0, 'high': 11.0,
                   'low': 11.0, 'volume': 3000.0})
        s = {'name': '海能达', 'code': '002583', 'lbc': 2, 'limit_pct': 10}
        q = {'prev_close': 10.0, 'price': 11.0, 'open': 11.0, 'high': 11.0, 'low': 11.0,
             'volume': 3e7, 'amount': 3e8}
        f = F.stock_facts(s, q, kl, None, 60, today='2026-12-21',
                          pool_item={'open_times': 0, '_state': '涨停', 'lbc': 3})
        self.assertTrue(f['未开板'])
        self.assertFalse(f['打开过'])

    def test_minute_fallback_open(self):
        """没有池数据时用分钟线：必须先触板、之后有低于涨停价的分钟才算打开。"""
        bars = [{'time': '2026-12-21 09:30', 'price': 10.5}, {'time': '2026-12-21 09:35', 'price': 11.0},
                {'time': '2026-12-21 10:00', 'price': 10.8}, {'time': '2026-12-21 10:30', 'price': 11.0}]
        s = {'name': 'X', 'code': '002001', 'lbc': 1, 'limit_pct': 10}
        q = {'prev_close': 10.0, 'price': 11.0, 'open': 10.5, 'high': 11.0, 'low': 10.5,
             'volume': 1e7, 'amount': 1e8}
        f = F.stock_facts(s, q, None, bars, 60, today='2026-12-21')
        self.assertTrue(f['打开过'])
        self.assertEqual(f['回封时间'], '10:30')
        self.assertEqual(f['开板来源'], '分时分钟线推断')


class TestScreen(unittest.TestCase):
    def _screen(self, facts, pools=None, groups=None):
        return F.screen(facts, pools or {}, groups or [])

    def test_aizi_seal(self):
        r = self._screen([_f('国光电器', opened=True, sealed=False, open_min=82)])
        self.assertEqual(r['items']['凹字板']['状态'], '确定')
        self.assertIn('82', r['items']['凹字板']['命中'][0]['依据'])

    def test_aizi_short_open_is_candidate(self):
        r = self._screen([_f('铁流股份', opened=True, sealed=False, open_min=1)])
        self.assertEqual(r['items']['凹字板']['状态'], '候选')

    def test_limit_down_open_is_not_aizi(self):
        r = self._screen([_f('茂硕电源', limit_up=False, touch=False, opened=None,
                             sealed=False, hit_dn=True, price=9.1, pct=-9.0)])
        self.assertEqual(r['items']['凹字板']['状态'], '无')
        self.assertIn('承接修复', r['items']['凹字板']['说明'])

    def test_space_board_pool(self):
        pools = {'涨停': {'items': [{'code': '002045', 'name': '国光电器', 'lbc': 4,
                                   'open_times': 5, 'last_seal': 105215,
                                   'change_pct': 10.03, '_state': '涨停'}]}}
        r = self._screen([_f('国光电器', lbc=4, opened=True, sealed=False)], pools)
        it = r['items']['空间板威压']
        self.assertEqual(it['状态'], '确定')
        self.assertIn('打开回封', it['命中'][0]['依据'])

    def test_space_board_broken(self):
        """首开股份：昨日4板、今日没触板 → 断板，仍算高度打开。"""
        r = self._screen([_f('首开股份', lbc=4, limit_up=False, touch=False, opened=None,
                             sealed=False, pct=0.27)])
        self.assertEqual(r['items']['空间板威压']['状态'], '确定')

    def test_no_space_board(self):
        # 今日封板 → 高度＝昨日连板+1，lbc=1 即 2 板，不到 3 板没有空间板
        r = self._screen([_f('某股', lbc=1)])
        self.assertEqual(r['items']['空间板威压']['状态'], '无')

    def test_one_word_accel(self):
        r = self._screen([_f('海能达', lbc=2, sealed=True), _f('首板股', lbc=1, sealed=True)])
        self.assertEqual(r['items']['一字加速']['状态'], '确定')
        self.assertEqual([h['名称'] for h in r['items']['一字加速']['命中']], ['海能达'])

    def test_strong_to_weak(self):
        r = self._screen([_f('海南发展', limit_up=False, pct=-1.2, open_pct=9.78, sealed=False)])
        self.assertEqual(r['items']['强转弱']['状态'], '确定')
        r2 = self._screen([_f('海南发展', limit_up=False, pct=1.9, open_pct=9.78, sealed=False)])
        self.assertEqual(r2['items']['强转弱']['状态'], '候选')

    def test_sky_to_floor(self):
        r = self._screen([_f('某股', limit_up=False, limit_dn=True, price=9.0, pct=-10.0)])
        self.assertEqual(r['items']['天地板']['状态'], '确定')

    def test_floor_to_sky(self):
        r = self._screen([_f('某股', low5=True)])
        self.assertEqual(r['items']['地天板']['状态'], '确定')

    def test_first_yin_reversal(self):
        r = self._screen([_f('某股', pre_limit=True, re_yin=True)])
        self.assertEqual(r['items']['首阴反包']['状态'], '确定')
        r2 = self._screen([_f('某股', pre_limit=True, re_yin=True, limit_up=False, pct=7.5)])
        self.assertEqual(r2['items']['首阴反包']['状态'], '候选')

    def test_intraday_reversal_same_as_close(self):
        ok = _f('二六三', limit_up=False, price=10.8, high=10.85, low=9.5, amp=10.2,
                deep=True, amt=2.9e9, pct=8.0)
        self.assertEqual(self._screen([ok])['items']['日内反转']['状态'], '确定')
        weak = dict(ok, **{'深水过': False})
        self.assertEqual(self._screen([weak])['items']['日内反转']['状态'], '候选')

    def test_platform_breakout(self):
        base = _f('某股', limit_up=False, price=11.0, pct=5.0, plat_rng=5.0,
                  plat_high=10.4, k5=2.0)
        self.assertEqual(self._screen([base])['items']['平台突破']['状态'], '确定')
        self.assertEqual(self._screen([dict(base, **{'量能倍数': 1.0})])['items']['平台突破']['状态'], '候选')
        self.assertEqual(self._screen([dict(base, **{'平台幅度%': 25.0})])['items']['平台突破']['状态'], '无')

    def test_platform_missing_kline(self):
        r = self._screen([_f('某股', limit_up=False, pct=6.0)])
        it = r['items']['平台突破']
        self.assertEqual(it['状态'], '未核实')
        self.assertIn('不认定', it['说明'])

    def test_card_seat_inherit(self):
        leader = _f('汇源通信', lbc=3, limit_up=False, pct=-1.2)
        low = _f('海能达', lbc=2)
        g = [{'sector': '通信', 'top_lbc': 3, 'stocks': [leader, low]}]
        self.assertEqual(self._screen([leader, low], groups=g)['items']['卡位传承']['状态'], '确定')
        leader2 = dict(leader, **{'涨幅%': 1.5})
        g2 = [{'sector': '通信', 'top_lbc': 3, 'stocks': [leader2, low]}]
        self.assertEqual(self._screen([leader2, low], groups=g2)['items']['卡位传承']['状态'], '候选')

    def test_all_eleven(self):
        r = self._screen([_f('某股')])
        self.assertEqual(len(r['order']), 11)
        self.assertEqual(len(r['items']), 11)
        self.assertEqual(F.FORMS, r['order'])

    def test_render_eleven_lines(self):
        lines = F.render(self._screen([_f('某股')]))
        self.assertEqual(len(lines), 11)
        for ln in lines:
            self.assertTrue(ln.startswith('- **'))


if __name__ == '__main__':
    unittest.main()
