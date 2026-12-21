"""全市场股票名称字典（本地缓存，不联网）。

用途：邮件 HTML 里把股票名称自动加粗，避免每个任务各自传 bold_terms 漏掉、
或者传了却在正文里没匹配上。

来源：data/cache/em_industry_map_YYYYMMDD.json（东财行业映射，code -> {name, industry...}），
由 concept_boards / board 取数时落盘，最新一份即可，无需请求网络。
"""
import glob
import json
import os
import re

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(BASE, 'data', 'cache')

# 与股票代码无关、但会被误当股票名的常见词（数据源、指数、板块语汇）
BLOCK = {
    '东方财富', '同花顺', '新浪财经',   # 数据源/平台名，正文里出现时多半不是指那只票
    '上证指数', '深证成指', '创业板指', '科创50', '沪深300', '中证500', '北证50',
}

_names = None
_maxlen = 0


def _latest_map_file():
    files = sorted(glob.glob(os.path.join(CACHE_DIR, 'em_industry_map_*.json')))
    if files:
        return files[-1]
    # 退路：概念映射里没有 name，再退到行业映射
    alt = sorted(glob.glob(os.path.join(CACHE_DIR, 'industry_map.json')))
    return alt[-1] if alt else None


def name_set(refresh=False):
    """全市场股票名称集合（长度 >= 3 的 A 股简称，过滤明显歧义词）。"""
    global _names, _maxlen
    if _names is not None and not refresh:
        return _names
    names = set()
    fp = _latest_map_file()
    if fp:
        try:
            raw = json.load(open(fp, encoding='utf-8'))
            mp = raw.get('map') if isinstance(raw, dict) and 'map' in raw else raw
            for _code, v in (mp or {}).items():
                nm = (v or {}).get('name') if isinstance(v, dict) else None
                if not nm:
                    continue
                nm = str(nm).strip()
                if len(nm) < 3 or nm in BLOCK:
                    continue
                if re.fullmatch(r'[0-9A-Za-z]+', nm):
                    continue
                names.add(nm)
        except Exception:
            names = set()
    _names = names
    _maxlen = max((len(x) for x in names), default=4)
    return _names


def bold_names(text, nameset=None):
    """把 text 里出现的股票简称包成 <strong>（最长匹配优先，不做嵌套）。"""
    ns = nameset if nameset is not None else name_set()
    if not ns or not text:
        return text
    n = len(text)
    top = min(_maxlen, n)
    out = []
    i = 0
    while i < n:
        ch = text[i]
        if '\u4e00' <= ch <= '\u9fff':
            hit = None
            upper = min(top, n - i)
            for L in range(upper, 1, -1):
                cand = text[i:i + L]
                if cand in ns:
                    hit = cand
                    break
            if hit:
                out.append('<strong>%s</strong>' % hit)
                i += len(hit)
                continue
        out.append(ch)
        i += 1
    return ''.join(out)
