"""任务开跑前的交易日闸门（早/午/收盘三个任务共用）。

为什么要有：crontab 的 `* * 1-5` 只挡周末，春节/国庆这类休市日照样触发；
非交易日跑收盘复盘取不到三池，还可能把旧数据写进当日文件、白发一封邮件。

两种模式，因为早盘和收盘能拿到的证据不一样：
  pre （overnight 08:25 / noon 11:38 用）：当日日K还不存在（开盘前）或只有半天（中午），
        只能看"周末 + 休市日历"，日历命中当天休市就跳；日历没录到的节假日会误跑一次，
        但不会算错数据（当日接口本来就无数据 → 报告写未核实）。
  post（close 17:43 用）：日K已经有当日 bar，再拿上证日K最后一根的日期＝当日做硬确认，
        对不上就是没开市（比日历更硬，能兜住日历漏录）。

退出码：0 = 交易日，照常跑；3 = 非交易日，跳过；4 = 判不了（post 模式取不到日K），
按"跑但标注未核实"处理——宁可多跑一次并写明未核实，也不静默漏跑。
"""
import datetime
import sys
import time

import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import datasource as ds  # noqa: E402


CAL_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'data', 'trade_calendar.json')


def _holidays():
    try:
        import json
        with open(CAL_PATH, encoding='utf-8') as f:
            return set(x.strip()[:10] for x in (json.load(f).get('holidays') or []))
    except Exception:
        return set()


def check(date_str, retry_wait=180, mode='pre'):
    d10 = str(date_str)[:10]
    try:
        wd = datetime.date(*[int(x) for x in d10.split('-')]).weekday()
        if wd >= 5:   # 周六周日直接判非交易日，不必等复核
            return 3, '非交易日（周末）→ 跳过'
    except Exception:
        pass
    if d10 in _holidays():
        return 3, '非交易日（%s 在休市日历内）→ 跳过' % d10
    if mode == 'pre':
        return 0, '按周末+休市日历判为交易日（早/午盘无法用当日日K确认）'
    r = ds.is_trade_day(date_str)
    if r is True:
        return 0, '交易日'
    if r is None:
        return 4, '交易日判不了（上证日K取不到）→ 照跑并标注未核实'
    if retry_wait:
        print('[闸门] 首次判 %s 非交易日（日K最新未到当日），等 %d 秒复核' % (date_str, retry_wait))
        time.sleep(retry_wait)
        r = ds.is_trade_day(date_str)
        if r is True:
            return 0, '交易日（复核）'
        if r is None:
            return 4, '交易日判不了（复核时日K取不到）→ 照跑并标注未核实'
    return 3, '非交易日（%s，上证日K最新未到当日）→ 跳过' % date_str


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('-')]
    mode = 'post' if '--post' in sys.argv else 'pre'
    date_str = (args[0] if args else datetime.date.today().strftime('%Y-%m-%d'))
    code, msg = check(date_str, mode=mode)
    print('[闸门] %s %s' % (date_str, msg))
    return code


if __name__ == '__main__':
    sys.exit(main())
