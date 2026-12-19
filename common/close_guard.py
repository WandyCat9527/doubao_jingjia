"""收盘任务开跑前的交易日闸门。

为什么要有：crontab 的 `* * 1-5` 只挡周末，春节/国庆这类休市日照样触发；
非交易日跑收盘复盘取不到三池，还可能把旧数据写进当日文件、白发一封邮件。

判定：上证日K最后一根 bar 的日期等于当日 → 交易日。
兜底：日K偶尔延迟，第一次判 False 时等 3 分钟再判一次，仍 False 才判非交易日。

退出码：0 = 交易日，照常跑；3 = 非交易日，跳过；4 = 判不了（取不到日K），
按"跑但标注未核实"处理——宁可多跑一次并写明未核实，也不静默漏跑。
"""
import datetime
import sys
import time

import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import datasource as ds  # noqa: E402


def check(date_str, retry_wait=180):
    try:
        wd = datetime.date(*[int(x) for x in str(date_str)[:10].split('-')]).weekday()
        if wd >= 5:   # 周六周日直接判非交易日，不必等复核
            return 3, '非交易日（周末）→ 跳过'
    except Exception:
        pass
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
    date_str = (sys.argv[1] if len(sys.argv) > 1 else datetime.date.today().strftime('%Y-%m-%d'))
    code, msg = check(date_str)
    print('[闸门] %s %s' % (date_str, msg))
    return code


if __name__ == '__main__':
    sys.exit(main())
