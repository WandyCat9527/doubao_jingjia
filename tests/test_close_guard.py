"""交易日闸门与沙箱隔离的自检：不联网、不写正式数据。

覆盖三件上线前必须保证的事：
  1) 周末一定判非交易日（pre 模式，靠周末判断，不依赖网络）；
  2) 休市日历命中当天一定判非交易日；
  3) --dry-run 时所有输出必须落 data_test/，且强制不发邮件。
"""
import os
import sys
import json
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from common import close_guard as G
from common import sandbox as SB


def test_weekend_is_not_trade_day():
    # 2026-12-19 是周六
    code, msg = G.check('2026-12-19', mode='pre')
    assert code == 3, '周六应判非交易日，实际 %s %s' % (code, msg)


def test_holiday_calendar_blocks():
    old = G.CAL_PATH
    tmp = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
    json.dump({'holidays': ['2027-01-01']}, tmp)
    tmp.close()
    G.CAL_PATH = tmp.name
    try:
        code, msg = G.check('2027-01-01', mode='pre')
        assert code == 3, '休市日历命中应判非交易日，实际 %s %s' % (code, msg)
        assert '休市日历' in msg
    finally:
        G.CAL_PATH = old
        os.unlink(tmp.name)


def test_holiday_calendar_accepts_datetime_prefix():
    # 日历里可能写 "2027-01-01 00:00:00" 这类，需按前 10 位匹配
    old = G.CAL_PATH
    tmp = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
    json.dump({'holidays': ['2027-01-01 00:00:00']}, tmp)
    tmp.close()
    G.CAL_PATH = tmp.name
    try:
        code, _ = G.check('2027-01-01', mode='pre')
        assert code == 3
    finally:
        G.CAL_PATH = old
        os.unlink(tmp.name)


def test_dry_run_redirects_and_mutes_email():
    # 干净子进程里验，避免污染当前进程状态
    import subprocess
    code = """
import os, sys
ROOT = os.environ["JINGJIA_TEST_ROOT"]
sys.path.insert(0, ROOT)
from common import sandbox
sb = sandbox.bootstrap(["--dry-run", "--test-tag", "pytest隔离"])
assert sb, "bootstrap 未开启测试态"
assert os.environ.get("JINGJIA_NO_EMAIL") == "1", "测试态必须禁发邮件"
p = sandbox.redirect(os.path.join(ROOT, "data", "prep", "x.json"))
assert sandbox.TEST_ROOT in p, "输出必须落 data_test：%s" % p
assert sandbox.run_id() == "pytest隔离", sandbox.run_id()
print("ok")
"""
    env = dict(os.environ, JINGJIA_TEST_ROOT=ROOT)
    r = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_guard_cli_exit_code():
    import subprocess
    r = subprocess.run([sys.executable, '-m', 'common.close_guard', '2026-12-19'],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 3, '周六应退出码 3，实际 %s：%s' % (r.returncode, r.stdout)
