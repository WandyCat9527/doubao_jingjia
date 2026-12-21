"""prior_state 兼容读取。

为什么要有这个模块：
  prior_state 有两套形态——
    ① 本系统 review_engine/review 产出的是 dict：{'连板数':3,'断板':True,'5日涨幅':..., ...}
    ② 对端（另一模型）产出的 next_auction_prep 里是**字符串**："3连板+10.04%炸板5次尾盘回封，5日约+32.51%"
  同一仓库、同一输入、同一参数下，两种形态都会进到 overnight/report/auction/noon 里。
  直接写 prior_state.get(...) 遇到字符串就 AttributeError（2026-12-21 08:25 overnight 实测崩在这里）。
  所以统一走这里的读取器：dict 照旧，str 用正则解析。
"""

import re

__all__ = ['lianban', 'is_broken', 'five_day_gain', 'as_dict']


def as_dict(ps):
    """只有 dict 才返回原对象，其余给空 dict（供仍按 dict 用的老代码兜底）。"""
    return ps if isinstance(ps, dict) else {}


def lianban(ps, default=0):
    """连板数：dict 取字段；字符串按「N连板 / 首板」解析，解析不出返回 default。"""
    d = as_dict(ps)
    if '连板数' in d:
        try:
            return int(d.get('连板数') or default)
        except (TypeError, ValueError):
            return default
    if isinstance(ps, str):
        m = re.search(r'(\d+)\s*连板', ps)
        if m:
            return int(m.group(1))
        if '首板' in ps:          # 首板含「首板反包」
            return 1
        if '一字' in ps or '涨停' in ps:
            return default or 1
    return default


def is_broken(ps):
    """是否断板/炸板未回封。字符串里「炸板…回封」算封住了，不算断板。"""
    d = as_dict(ps)
    if '断板' in d:
        return bool(d['断板'])
    if isinstance(ps, str):
        if '断板' in ps:
            return True
        if '未回封' in ps or '没能回封' in ps:
            return True
        if '炸板' in ps and '回封' not in ps and '尾盘封' not in ps:
            return True
    return False


def five_day_gain(ps):
    """5日涨幅（百分数数值）；字符串取「5日约+9.78%」「5日+12.3%」这类写法。"""
    d = as_dict(ps)
    for k in ('5日涨幅', 'five_day_gain'):
        if k in d:
            try:
                return float(d[k])
            except (TypeError, ValueError):
                return None
    if isinstance(ps, str):
        m = re.search(r'5\s*日[约]?\s*([+-]?\d+(?:\.\d+)?)\s*%', ps)
        if m:
            return float(m.group(1))
    return None
