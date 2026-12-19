"""signals.py 纯函数自检：不联网、不读项目数据，只验证公式与边界。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import signals as S


def show(title, got):
    print('%s -> %s' % (title, got))


# 1. 高开匹配度
show('9点/3助攻', S.assist_match(9.2, 3)['label'])
show('9点/1助攻', S.assist_match(9.2, 1)['label'])
show('9点/1助攻 note', S.assist_match(9.2, 1)['note'])
show('7点/2助攻', S.assist_match(7.0, 2)['label'])
show('5点/1助攻', S.assist_match(5.0, 1)['label'])
show('5点/0助攻', S.assist_match(5.0, 0)['label'])
show('2.5点/0助攻', S.assist_match(2.5, 0)['label'])
show('平开', S.assist_match(0.0, 0)['label'])
show('低开-5', S.assist_match(-5.0, 0)['label'])
show('未核实', S.assist_match(None, 0)['label'])

# 2. 竞价下压：构造三档（含一档盘中补采，应被作废）
samples = {'stages': {
    '0920': {'actual_time': '2026-12-21 09:20:02', 'data': {'002001': {'indicative_pct': 6.0}},
             'scheduled_time': '09:20'},
    '0924': {'actual_time': '2026-12-21 09:24:01', 'data': {'002001': {'indicative_pct': 10.0}}},
    '092430': {'actual_time': '2026-12-21 09:24:31', 'data': {'002001': {'indicative_pct': 2.5}}},
}}
show('下压(封板→+2.5开)', S.peak_drop(samples, '002001', 2.5))
show('下压标记', S.peak_drop_flag(S.peak_drop(samples, '002001', 2.5)[0]))
# 盘中补采档位应作废
samples2 = {'stages': {'092430': {'actual_time': '2026-12-21 10:03:00',
                                  'data': {'002001': {'indicative_pct': 9.9}}}}}
show('盘中补采作废', S.peak_drop(samples2, '002001', 2.5))
show('无采样', S.peak_drop({}, '002001', 2.5))

# 3. 天量评级
show('天量/换手28/倍量2.1', S.tianliang_grade(3.2, 28.0, 2.1))
show('天量/换手5.5', S.tianliang_grade(2.0, 5.5, 1.2))
show('天量/换手未核实', S.tianliang_grade(2.0, None, 1.2))
show('非天量', S.tianliang_grade(1.1, 25.0, 1.0))

# 4. 逃逸缺口
show('昨一字今非一字', S.escape_gap(True, False, 5))
show('昨一字今仍一字', S.escape_gap(True, True, 5))
show('昨非一字', S.escape_gap(False, False, 3))
print('OK')
