"""竞价"一字 / 虚封"与"竞价昨量比例"的公共口径（2026-12-20 用户定版）。

三条硬规则，改任何一条都要先问用户：

1) **09:25 集中撮合价就是当日开盘价**。09:25—09:30 只接受申报、不再产生新的集中撮合价，
   所以判断"竞价一字"不需要等 09:30，直接拿 09:25 撮合价（= 开盘价）比涨停价。
2) **"竞价一字" = 开盘价 == 涨停价**（价差 ≤ 0.02 元），且竞价匹配量 > 0。
   `fbt ≤ 09:25:15` 只说明"竞价期间触过板"，是必要条件，不是充分条件——
   赣能股份 2022-07-04（学习资料 `595`）竞价摸到 9.53 涨停价、09:25 撮合在 8.94，
   按 fbt 口径会被误记成"竞价一字"。这类票单列 **竞价虚封**，不计入一字助攻。
3) **竞价昨量比例 ≠ 量比**。前者 = 竞价匹配量(股) ÷ 前一交易日全天成交量(股)，是倍数，
   样本跨度 0.06～3601（`docs/study/notes/10`）；后者是每分钟均量之比。
   两者并列展示，阈值不互套。

成交量单位：`common/datasource.sina_kline` 已把新浪的股 ÷100 折成**手**，
`data/cache/kline140/*.json` 存的就是手；竞价匹配量在本项目已统一归一为**股**。
所以写进报告前一律折算：股 = 手 × 100。
"""
import json
import os
import re

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KLINE_CACHE = os.path.join(HERE, 'data', 'cache', 'kline140')

LIMIT_TOL = 0.02          # 价格容差（元）：涨停价四舍五入到分，1 分钱的浮点抖动不算差异

# 竞价昨量比例分档（只作读数参照，不是买卖阈值；来源 docs/study/notes/10）
BANDS = (
    (0.2, '地量', '竞价几乎无人参与'),
    (20.0, '常态', '正常放量，不作加分项'),
    (200.0, '显著放量', '有资金抢，需结合竞价涨幅方向'),
    (float('inf'), '极端抢筹', '多伴随一字/准一字'),
)


def limit_pct_for(code, name='', given=None):
    """涨跌幅上限（%）：观察单给了就用给的，缺了按板块推——ST 5%、创业/科创 20%、北交 30%、其余 10%。

    竞价（auction.py）与盘中（common/forms_live.py）共用这一份，改口径只改这里。
    """
    try:
        if given is not None:
            return float(given)
    except (TypeError, ValueError):
        pass
    nm = str(name or '').upper()
    if 'ST' in nm:
        return 5.0
    c = str(code or '')
    if c.startswith(('300', '301', '688', '689')):
        return 20.0
    if c.startswith(('8', '4', '920')):
        return 30.0
    return 10.0


def limit_price(prev_close, limit_pct):
    """涨停价 = 前收 ×(1+涨跌幅上限)，四舍五入到分。缺前收返回 None。"""
    try:
        pc = float(prev_close)
        lp = float(limit_pct)
    except (TypeError, ValueError):
        return None
    if pc <= 0:
        return None
    return round(pc * (1 + lp / 100.0), 2)


def one_word(open_price, limit):
    """开盘价是否就是涨停价。任一缺值返回 None（未核实，不当 False 用）。"""
    if open_price is None or limit is None:
        return None
    try:
        return abs(float(open_price) - float(limit)) <= LIMIT_TOL
    except (TypeError, ValueError):
        return None


def classify_seal(open_price, limit, matched_volume=None):
    """竞价封板分类：'一字' / '虚封' / '未核实'。

    虚封 = 竞价触过板（fbt 落在竞价档，由调用方筛）但 09:25 撮合价低于涨停价。
    `gap_pct` 单独由 `virtual_gap_pct` 给。
    """
    flag = one_word(open_price, limit)
    if flag is None:
        return '未核实'
    if not flag:
        return '虚封'
    if matched_volume is not None:
        try:
            if float(matched_volume) <= 0:
                return '虚封'   # 没有成交的"涨停开盘"不成立
        except (TypeError, ValueError):
            pass
    return '一字'


def virtual_gap_pct(open_price, limit, prev_close):
    """虚封缺口：还差几个点才到涨停 =（涨停价 − 开盘价）÷ 前收 ×100。"""
    try:
        op, lm, pc = float(open_price), float(limit), float(prev_close)
    except (TypeError, ValueError):
        return None
    if pc <= 0:
        return None
    return round((lm - op) / pc * 100, 2)


def _norm(code):
    return re.sub(r'\D', '', str(code or '')).zfill(6)[-6:]


def _market_code(code):
    c = _norm(code)
    if c.startswith(('6', '9')):
        return 'sh%s' % c
    if c.startswith(('0', '2', '3')):
        return 'sz%s' % c
    return 'bj%s' % c


def prev_day_volume_shares(code, before=None, cache_dir=None):
    """前一交易日全天成交量，返回 (股, 日期) 或 (None, None)。

    数据来自 `data/cache/kline140/*.json`（`new_high_pool.bars_cached` 在 15:33 落的盘后缓存，
    volume 单位＝手）。**读不到就返回 None，绝不拿别的源估**。
    `before`：'YYYY-MM-DD'，只要日期早于它的最后一根（竞价时传当日，取到的就是前一日）。
    """
    fp = os.path.join(cache_dir or KLINE_CACHE, '%s.json' % _market_code(code))
    if not os.path.exists(fp):
        return None, None
    try:
        with open(fp, encoding='utf-8') as f:
            bars = (json.load(f) or {}).get('bars') or []
    except Exception:
        return None, None
    if not bars:
        return None, None
    bars = [b for b in bars if b.get('date')]
    if not bars:
        return None, None
    if before:
        bars = [b for b in bars if str(b['date'])[:10] < str(before)[:10]]
    if not bars:
        return None, None
    last = bars[-1]
    try:
        return int(round(float(last['volume']) * 100)), str(last['date'])[:10]   # 手 → 股
    except (KeyError, TypeError, ValueError):
        return None, None


def prev_vol_ratio(matched_shares, prev_shares):
    """竞价昨量比例 = 竞价匹配量(股) ÷ 前一交易日全天量(股)。倍数，保留两位。"""
    try:
        m, p = float(matched_shares), float(prev_shares)
    except (TypeError, ValueError):
        return None
    if p <= 0:
        return None
    return round(m / p, 2)


def ratio_band(ratio):
    """竞价昨量比例分档标签；未核实返回 '未核实'。"""
    if ratio is None:
        return '未核实'
    try:
        r = float(ratio)
    except (TypeError, ValueError):
        return '未核实'
    for upper, label, _why in BANDS:
        if r < upper:
            return label
    return '极端抢筹'


def band_note(ratio):
    if ratio is None:
        return ''
    for upper, label, why in BANDS:
        try:
            if float(ratio) < upper:
                return '%s（%s）' % (label, why)
        except (TypeError, ValueError):
            return ''
    return ''
