# -*- coding: utf-8 -*-
"""本地部署补充数据源（网络兜底层）。

本机网络环境实测（2026-12-19）：
  - hq.sinajs.cn 返回 403（IP 级拦截）→ 行情改用 qt.gtimg.cn 腾讯详细行情映射
  - push2.eastmoney.com 全镜像 503（网关拦截）→ 板块/概念改用新浪板块接口
  - push2ex.eastmoney.com、datacenter-web.eastmoney.com、vip.stock.finance.sina.com.cn 正常

供 common/datasource.py 在主接口失败时调用，口径尽量与东财对齐：
  板块 code 用新浪 gn_xxx，名称与东财概念名接近，板块名比对逻辑不受影响。
"""
import os
import re
import json
import time
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
REFERER = 'https://finance.sina.com.cn'
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(HERE, 'data', 'cache')

SINA_CONCEPT_LIST = ('https://vip.stock.finance.sina.com.cn/q/view/newFLJK.php?param=class')
SINA_INDUSTRY_LIST = ('https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php')
SINA_CLASS_LIST = 'https://vip.stock.finance.sina.com.cn/q/view/newFLJK.php?param=%s'
SINA_NODE_DATA = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                  'Market_Center.getHQNodeData?page=1&num=%d&sort=changepercent&asc=0'
                  '&node=%s&symbol=&_s_r_a=page')


def _get(url, encoding='gb18030', retries=3, timeout=12):
    last = None
    for _ in range(retries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Referer': REFERER})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                return raw.decode('utf-8', errors='replace')
        except Exception as e:
            last = e
            time.sleep(0.4)
    return {'_error': str(last)}


def _num(x):
    try:
        return float(x)
    except Exception:
        return None


# ============ 1. 行情：腾讯详细行情 → 新浪字段口径 ============

_INDEX_CODES = {'000001', '399001', '399006', '399005', '000300', '000688', '000016', '000905', '399300'}


def tencent_quotes_as_sina(mcodes):
    """mcodes: ['sh000001','sz002045']。返回与 ds.sina_quotes 同构的 dict。"""
    out = {}
    for i in range(0, len(mcodes), 60):
        batch = [c for c in mcodes[i:i + 60] if c]
        if not batch:
            continue
        txt = _get('https://qt.gtimg.cn/q=' + ','.join(batch), encoding='gb18030')
        if isinstance(txt, dict):
            continue
        for line in txt.split(';'):
            line = line.strip()
            m = re.match(r'v_(\w+)="(.*)"$', line)
            if not m:
                continue
            mc, v = m.group(1), m.group(2).split('~')
            if len(v) < 35:
                continue
            vol_hand = _num(v[6]) or 0.0
            amt_wan = _num(v[37]) if len(v) > 37 else None
            ts = v[30] if len(v) > 30 else ''
            is_idx = mc[2:] in _INDEX_CODES
            out[mc] = {
                'name': v[1],
                'open': _num(v[5]) or 0.0,
                'prev_close': _num(v[4]) or 0.0,
                'price': _num(v[3]) or 0.0,
                'high': _num(v[33]) or 0.0,
                'low': _num(v[34]) or 0.0,
                'bid1': _num(v[9]) or 0.0,
                'ask1': _num(v[19]) or 0.0,
                # 新浪口径：个股 volume 单位股，指数单位手
                'volume': vol_hand if is_idx else vol_hand * 100,
                'amount': (amt_wan or 0.0) * 10000,
                'date': ts[:8],
                'time': ts[8:],
            }
    return out


# ============ 2. 板块列表（概念/行业） ============

def board_list(kind='concept'):
    """返回 [{'code','name','pct','up','down','leader','leader_pct','amount','mcap','count'}]，按涨幅降序。"""
    url = SINA_CONCEPT_LIST if kind == 'concept' else SINA_INDUSTRY_LIST
    txt = _get(url, retries=2)
    if isinstance(txt, dict):
        return []
    i, j = txt.find('{'), txt.rfind('}')
    if i < 0 or j < 0:
        return []
    try:
        data = json.loads(txt[i:j + 1])
    except Exception:
        return []
    out = []
    for v in data.values():
        p = v.split(',')
        if len(p) < 8:
            continue
        out.append({
            'code': p[0].strip(),
            'name': p[1].strip(),
            'count': _num(p[2]),
            'pct': _num(p[5]),
            'up': None, 'down': None,
            'leader': p[12].strip() if len(p) > 12 else '',
            'leader_pct': _num(p[11]) if len(p) > 11 else None,
            'amount': _num(p[7]),
            'mcap': None,
            'source': 'sina',
        })
    out.sort(key=lambda x: -(x['pct'] if x['pct'] is not None else -999))
    return out


# ============ 3. 个股 → 概念板块（新浪成分股反查，带缓存） ============

_MEM_CACHE = {}
MEM_TTL = 1800
TOP_BOARDS = 200         # 概念板块反查索引数量（新浪概念板块共 172 个，默认全覆盖）
MEMBERS_PER_BOARD = 150


def concept_members_map(force=False):
    """{code6: [{'code': gn_xxx, 'name': 概念名}]}，进程内 + 磁盘缓存（30 分钟）。"""
    now = time.time()
    if not force and _MEM_CACHE.get('ts') and now - _MEM_CACHE['ts'] < MEM_TTL:
        return _MEM_CACHE['map']
    today = time.strftime('%Y%m%d')
    fp = os.path.join(CACHE_DIR, 'sina_concept_members_%s.json' % today)
    if not force and os.path.exists(fp):
        try:
            d = json.load(open(fp, encoding='utf-8'))
            if now - d.get('ts', 0) < MEM_TTL:
                _MEM_CACHE.update({'ts': d['ts'], 'map': d['map']})
                return d['map']
        except Exception:
            pass
    boards = board_list('concept')[:TOP_BOARDS]
    mapping = {}
    for b in boards:
        node = b['code']
        if not node.startswith('gn_'):
            continue
        txt = _get(SINA_NODE_DATA % (MEMBERS_PER_BOARD, node), encoding='utf-8', retries=1, timeout=10)
        if isinstance(txt, dict):
            continue
        try:
            rows = json.loads(txt)
        except Exception:
            continue
        for r in rows or []:
            c = re.sub(r'\D', '', str(r.get('code') or ''))
            if len(c) != 6:
                continue
            mapping.setdefault(c, []).append({'code': node, 'name': b['name']})
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        json.dump({'ts': now, 'map': mapping}, open(fp, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:
        pass
    _MEM_CACHE.update({'ts': now, 'map': mapping})
    return mapping


def stock_boards(code):
    """单个个股所属概念板块；失败返回 []。"""
    c = re.sub(r'\D', '', str(code))
    return concept_members_map().get(c, [])


def industries(codes):
    """{code: {'industry': '', 'concepts': '甲,乙'}}；industry 留空（新浪无行业字段）。"""
    mp = concept_members_map()
    out = {}
    for c in codes:
        k = re.sub(r'\D', '', str(c))
        rows = mp.get(k) or []
        if rows:
            out[k] = {'industry': '', 'concepts': ','.join(r['name'] for r in rows)}
    return out


# ============ 3.5 个股 → 行业（新浪 49 个行业分类全量反查，全市场映射，日缓存） ============

_IND_CACHE = {}
IND_TTL = 86400


def industry_members_map(force=False):
    """{code6: 行业名}，覆盖新浪 49 个行业分类的全部成分股。进程内 + 磁盘缓存（1 天）。

    用途：东财 push2 全线 503 时，行业标签只能靠新浪行业分类反查；
    一次 49 个请求覆盖全市场，比逐只查询快得多。
    """
    now = time.time()
    if not force and _IND_CACHE.get('ts') and now - _IND_CACHE['ts'] < IND_TTL:
        return _IND_CACHE['map']
    today = time.strftime('%Y%m%d')
    fp = os.path.join(CACHE_DIR, 'sina_industry_members_%s.json' % today)
    if not force and os.path.exists(fp):
        try:
            d = json.load(open(fp, encoding='utf-8'))
            if now - d.get('ts', 0) < IND_TTL:
                _IND_CACHE.update({'ts': d['ts'], 'map': d['map']})
                return d['map']
        except Exception:
            pass
    mapping = {}
    # 两套新浪分类互补：new_xxx（49 个行业）+ hangye_xxx（84 个证监会行业）
    nodes = []
    for b in board_list('industry'):
        if b['code'].startswith('new_'):
            nodes.append((b['code'], b['name']))
    try:
        txt0 = _get(SINA_CLASS_LIST % 'industry', retries=2)
        if not isinstance(txt0, dict):
            i, j = txt0.find('{'), txt0.rfind('}')
            raw = json.loads(txt0[i:j + 1])
            for v in raw.values():
                p = v.split(',')
                if len(p) >= 2 and p[0].strip().startswith('hangye_'):
                    nodes.append((p[0].strip(), p[1].strip()))
    except Exception:
        pass
    for node, name in nodes:
        txt = _get(SINA_NODE_DATA % (1000, node), encoding='utf-8', retries=1, timeout=15)
        if isinstance(txt, dict):
            continue
        try:
            rows = json.loads(txt)
        except Exception:
            continue
        for r in rows or []:
            c = re.sub(r'\D', '', str(r.get('code') or ''))
            if len(c) == 6 and c not in mapping:
                mapping[c] = name
    if mapping:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            json.dump({'ts': now, 'map': mapping}, open(fp, 'w', encoding='utf-8'), ensure_ascii=False)
        except Exception:
            pass
    _IND_CACHE.update({'ts': now, 'map': mapping})
    return mapping


def industry_of(code):
    """单只个股的行业名（取不到返回 ''）。"""
    k = re.sub(r'\D', '', str(code))
    return industry_members_map().get(k, '')
