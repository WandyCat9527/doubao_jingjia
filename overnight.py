# -*- coding: utf-8 -*-
"""
隔夜简报模块 —— 每个交易日 08:30 运行

作用：竞价开始前，把隔夜新信息对昨日观察单的影响说清，列出 09:25 竞价重点看什么。
不预判竞价结论，不改昨日仓位结论；隔夜消息不能替代竞价抢筹弱转强这一唯一买点。

数据来源（全部实时抓取，无预置名单）：
  1. 美股三大指数 + 费城半导体指数：新浪美股实时行情（gb_dji/gb_ixic/gb_inx/gb_sox）
  2. 公司公告：东方财富个股公告接口，范围 = 昨日预备文件观察名单的龙头与助攻，
     只筛 异动公告 / 风险提示 / 监管工作函 / 关注函 / 澄清公告
  3. 政策与行业消息：新浪财经滚动新闻，只留与观察单主线方向直接相关的条目
  4. 未检出也明确写"未检出"，不凑条数

产出：
  data/reports/<M>月<D>日竞价前隔夜消息.md   （聊天全文 / 邮件文字版）
  并将核实后的隔夜要点去重追加到预备文件 next_auction_prep_<当日>.json 的 overnight_notes 字段，
  保留已有条目，不覆盖观察名单与结论。

用法：
  python3 overnight.py [--date YYYY-MM-DD]
"""
from common import prior as _prior
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import os
import sys
import json
import urllib.parse
import re
import argparse
import datetime
import urllib.request
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import datasource as ds
from common import model_gate
from review_engine import CONCEPT_MERGE

HERE = os.path.dirname(os.path.abspath(__file__))
PREP_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))
REPORT_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'reports'))

# 美股指数代码 → 展示名称 / 新浪页面链接
# 外盘：主源腾讯（qt.gtimg.cn，实测通），回退新浪美股（hq.sinajs.cn，本机 403 时自动跳过）
US_INDEX_META = [
    ('usDJI', '道琼斯工业指数', 'https://stock.finance.sina.com.cn/usstock/quotes/.DJI.html'),
    ('usIXIC', '纳斯达克综合指数', 'https://stock.finance.sina.com.cn/usstock/quotes/.IXIC.html'),
    ('usINX', '标普500指数', 'https://stock.finance.sina.com.cn/usstock/quotes/.INX.html'),
    ('usSOXX', '费城半导体（SOXX ETF 代指，指数腾讯无）', 'https://stock.finance.sina.com.cn/usstock/quotes/.SOX.html'),
]
US_INDEX_META_SINA = [
    ('gb_dji', '道琼斯工业指数', 'https://stock.finance.sina.com.cn/usstock/quotes/.DJI.html'),
    ('gb_ixic', '纳斯达克综合指数', 'https://stock.finance.sina.com.cn/usstock/quotes/.IXIC.html'),
    ('gb_inx', '标普500指数', 'https://stock.finance.sina.com.cn/usstock/quotes/.INX.html'),
    ('gb_sox', '费城半导体指数', 'https://stock.finance.sina.com.cn/usstock/quotes/.SOX.html'),
]
US_INDEX_TENCENT = ('usDJI', 'usIXIC', 'usINX', 'usSOXX')

# 公告筛选关键词：只查与观察单直接相关的四类
ANN_KEYWORDS = ['异常波动', '风险提示', '监管', '工作函', '关注函', '问询', '澄清', '立案', '留置']
ANN_RISK_KEYWORDS = ['风险提示', '监管', '工作函', '关注函', '问询', '立案', '留置', '停牌核查']

# 概念 → 新闻关键词（由 CONCEPT_MERGE 行业词派生 + 常见同义表达，纯规则、不含个股）
CONCEPT_NEWS_ALIAS = {
    '电力/电网设备': ['电力', '电网', '电价', '电力设备', '燃气', '煤炭', '环保', '水务', '储能', '水电', '火电'],
    '装备制造': ['机器人', '人形机器人', '机械设备', '自动化', '减速器', '电机', '专用设备', '通用设备', '工业母机'],
    '半导体': ['半导体', '芯片', '集成电路', '晶圆', '光刻', '封测', '存储'],
    '大消费': ['消费', '零售', '百货', '食品', '饮料', '白酒', '家电', '旅游', '酒店', '纺织', '服装'],
    '汽车/零部件': ['汽车', '新能源车', '车企', '零部件', '智能驾驶', '整车', '机动车'],
    '房地产': ['房地产', '楼市', '住房', '房企', '土地市场', '保障房', '地产'],
    '装修建材/家居': ['装修', '建材', '家居', '建材行业'],
    '华为算力/通信': ['算力', '通信', '华为', '数据中心', '云计算', '软件', '计算机'],
    '网络安全/量子': ['网络安全', '量子', '数据安全'],
    '医药医疗': ['医药', '医疗', '创新药', '中药', '生物医药', '医保'],
}

RUMOR_WORDS = ['传闻', '知情人士', '消息人士', '据外媒', '网传', '小作文', '据称']


def prev_trade_day(date_str):
    d = datetime.datetime.strptime(date_str, '%Y-%m-%d') - datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def cn_date(date_str):
    d = datetime.datetime.strptime(date_str, '%Y-%m-%d')
    return '%d月%d日' % (d.month, d.day)


def http_get(url, headers=None, timeout=15, encoding='utf-8', retries=3):
    hdrs = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
    if headers:
        hdrs.update(headers)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            return urllib.request.urlopen(req, timeout=timeout).read().decode(encoding, 'ignore')
        except Exception as e:
            last = e
            time.sleep(1.5)
    raise last


# ============ 1. 预备文件校验 ============

def load_prep_checked(date_str):
    """读取当日预备文件并核对日期。缺失或日期不符 → 标记未核实，不编造。"""
    fp = os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % date_str)
    if not os.path.exists(fp):
        # 尝试用最新收盘复盘核对
        cands = []
        for fn in os.listdir(PREP_DIR):
            if fn.startswith('review_analysis_') and fn.endswith('.json'):
                d = fn[len('review_analysis_'):-5]
                if d < date_str:
                    cands.append(d)
        latest = max(cands) if cands else None
        return None, None, ('预备文件缺失（next_auction_prep_%s.json 不存在）；最新收盘复盘：%s，仍无法确认今日预备名单'
                            % (date_str, latest or '未找到'))
    prep = json.load(open(fp, encoding='utf-8'))
    if prep.get('for_date') != date_str:
        return None, None, ('预备文件日期不符（文件 for_date=%s，应为 %s），预备名单未核实'
                            % (prep.get('for_date'), date_str))
    analysis = None
    based = prep.get('based_on_review_date')
    ap = os.path.join(PREP_DIR, 'review_analysis_%s.json' % based)
    if os.path.exists(ap):
        analysis = json.load(open(ap, encoding='utf-8'))
    return prep, analysis, ''


# ============ 2. 美股指数 ============

def _fetch_us_tencent():
    """腾讯美股指数快照：v_usDJI="200~道琼斯~.DJI~最新价~昨收~今开~...~时间~涨跌额~涨跌幅~..."。"""
    url = 'https://qt.gtimg.cn/q=' + ','.join(US_INDEX_TENCENT)
    try:
        txt = http_get(url, headers={'User-Agent': 'Mozilla/5.0'}, encoding='gb18030')
    except Exception as e:
        print('    [警告] 腾讯美股指数抓取失败:', e)
        return []
    out = []
    for line in txt.strip().split(';'):
        if '="' not in line:
            continue
        head, body = line.split('="', 1)
        code = head.strip().replace('v_', '')
        f = body.strip().strip('"').split('~')
        if len(f) < 33:
            continue
        meta = next((x for x in US_INDEX_META if x[0] == code), None)
        if not meta:
            continue
        try:
            value = float(f[3]); prev = float(f[4]); pct = float(f[32])
            dt_txt = (f[30] or '')[:10]
        except Exception:
            continue
        out.append({'name': meta[1], 'value': value, 'pct': pct, 'prev': prev,
                    'date': dt_txt or '日期未核实', 'link': meta[2], 'source': '腾讯美股'})
    return out


def fetch_us_indices():
    """外盘三大指数＋费城半导体。主源腾讯，失败回退新浪美股。返回 [{name,value,pct,date,link,source}]"""
    got = _fetch_us_tencent()
    if got:
        return got
    return _fetch_us_sina()


def _fetch_us_sina():
    """新浪美股实时行情（hq.sinajs.cn，本机常 403，仅作回退）。"""
    codes = ','.join(x[0] for x in US_INDEX_META_SINA)
    url = 'https://hq.sinajs.cn/list=' + codes
    try:
        txt = http_get(url, headers={'Referer': 'https://finance.sina.com.cn/'}, encoding='gb18030')
    except Exception as e:
        print('    [警告] 美股指数抓取失败:', e)
        return []
    out = []
    for line in txt.strip().splitlines():
        m = re.match(r'var hq_str_(\w+)="(.*)";', line.strip())
        if not m:
            continue
        code, body = m.group(1), m.group(2)
        meta = next((x for x in US_INDEX_META_SINA if x[0] == code), None)
        if not meta or not body:
            continue
        f = body.split(',')
        try:
            value = float(f[1])
            pct = float(f[2])
            bj_time = f[3] if len(f) > 3 else ''
            est_time = f[25] if len(f) > 25 else ''
            year = bj_time[:4] or datetime.date.today().strftime('%Y')
            dt = None
            if est_time:
                try:
                    dt = datetime.datetime.strptime(year + ' ' + est_time[:6].strip(), '%Y %b %d')
                except Exception:
                    dt = None
            if dt is None:
                dt = datetime.datetime.strptime(bj_time[:10], '%Y-%m-%d') if bj_time else None
            date_txt = dt.strftime('%Y-%m-%d') if dt else '日期未核实'
            out.append({
                'name': meta[1], 'value': value, 'pct': pct,
                'date': date_txt, 'link': meta[2], 'raw_time': bj_time, 'source': '新浪美股',
            })
        except Exception:
            continue
    return out


# ============ 3. 观察单公司公告 ============

def build_watchlist(prep, analysis):
    """从预备文件 + 复盘分析构造观察单个股元信息（角色：龙头/一字助攻/首板助攻/梯队或断板）。"""
    ana_map = {}
    if analysis:
        for a in analysis.get('analyses', []):
            ana_map[a['concept']] = a
    stocks = []
    for g in prep.get('groups', []):
        sector = g['sector']
        a = ana_map.get(sector, {})
        leader_name = (a.get('leader') or {}).get('name')
        low_names = {x.get('name') for x in (a.get('low_assist') or [])}
        ow_names = {x.get('name') for x in ((a.get('one_word') or {}).get('names') or [])}
        risk_names = {x.get('name') for x in (a.get('risk') or [])}
        for s in g.get('stocks', []):
            nm = s['name']
            if nm == leader_name:
                role = '龙头'
            elif nm in ow_names:
                role = '一字助攻'
            elif nm in low_names:
                role = '首板助攻'
            elif _prior.is_broken(s.get('prior_state')):
                role = '断板/炸板股'
            else:
                role = '梯队股'
            stocks.append({
                'name': nm, 'code': s.get('code') or (s.get('thscode') or '').split('.')[0],
                'ths': s.get('thscode') or ds.to_thscode(s['code']),
                'sector': sector, 'role': role,
                'lbc': _prior.lianban(s.get('prior_state')),
            })
    return stocks


def fetch_announcements(stocks, since_dt, until_dt):
    """东财个股公告，按观察名单批量查询，只留窗口内 + 四类相关公告。"""
    by_thscode = {}
    out = []
    seen = set()
    codes = [s['code'] for s in stocks if s.get('code')]
    meta = {}
    for s in stocks:
        meta[s['code']] = s
    for i in range(0, len(codes), 10):
        chunk = codes[i:i + 10]
        url = ('https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=50&page_index=1'
               '&ann_type=A&client_source=web&stock_list=' + ','.join(chunk))
        try:
            txt = http_get(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.eastmoney.com/'})
            j = json.loads(txt)
        except Exception:
            continue
        for x in (j.get('data') or {}).get('list') or []:
            disp = (x.get('display_time') or '')[:19]
            try:
                dt = datetime.datetime.strptime(disp, '%Y-%m-%d %H:%M:%S')
            except Exception:
                continue
            if dt < since_dt or dt > until_dt:
                continue
            cols = ' '.join(c.get('column_name', '') for c in (x.get('columns') or []))
            title = x.get('title') or ''
            if not any(k in (title + ' ' + cols) for k in ANN_KEYWORDS):
                continue
            code = (x.get('codes') or [{}])[0].get('stock_code') or ''
            m = meta.get(code)
            if not m:
                continue
            key = (code, x.get('art_code'))
            if key in seen:
                continue
            seen.add(key)
            risk = any(k in (title + ' ' + cols) for k in ANN_RISK_KEYWORDS)
            out.append({
                'stock': m['name'], 'code': code, 'sector': m['sector'], 'role': m['role'],
                'source': '东财公告', 'time_precision': 'second',
                'title': title, 'column': cols.strip(), 'time': disp,
                'date': disp[:10], 'risk': risk,
                'link': 'https://data.eastmoney.com/notices/detail/%s/%s.html' % (code, x.get('art_code')),
            })
    out.sort(key=lambda x: x['time'], reverse=True)
    return out


def fetch_cninfo_announcements(stocks, since_dt, until_dt):
    """巨潮公告补充互证（数据源用途对照表：公告＝公开信息现查 + 巨潮互证补独有）。

    复用 local/cninfo_announcements.py 的 orgId 缓存与官方 query 接口，逐只查窗口内公告，
    同样只留四类相关公告（异常波动/风险提示/监管/问询/立案/留置）。失败静默返回 []，不影响主流程。
    """
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'local', 'cninfo_announcements.py')
    if not os.path.exists(path):
        return []
    try:
        spec = importlib.util.spec_from_file_location('cninfo_ann', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mapping = mod.load_map()
    except Exception as e:
        print('    [警告] 巨潮 orgId 映射不可用:', e)
        return []
    days = max(1, (until_dt - since_dt).days + 1)
    out, seen = [], set()
    for s in stocks:
        code = s.get('code')
        meta = mapping.get(code)
        if not code or not meta:
            continue
        try:
            r = mod.query(code, meta.get('orgId'), days, 20)
        except Exception:
            continue
        for a in (r.get('announcements') or []):
            when = a.get('time')
            if not when:
                continue
            try:
                dt = datetime.datetime.strptime(when, '%Y-%m-%d %H:%M')
            except Exception:
                continue
            if dt < since_dt or dt > until_dt:
                continue
            title = a.get('title') or ''
            if not any(k in title for k in ANN_KEYWORDS):
                continue
            key = (code, title)
            if key in seen:
                continue
            seen.add(key)
            _nm = s.get('name') or ''
            if _nm and not re.match(r'^[^:：]{1,10}[:：]', title):
                title = '%s:%s' % (_nm, title)
            out.append({'stock': _nm, 'code': code, 'sector': s.get('sector'),
                        'role': s.get('role'), 'title': title, 'column': a.get('type') or '',
                        'time': when, 'date': when[:10],'time_precision': 'minute' if len(when) > 10 else 'day',
                        'risk': any(k in title for k in ANN_RISK_KEYWORDS),
                        'link': a.get('url'), 'source': '巨潮'})
    out.sort(key=lambda x: x['time'], reverse=True)
    return out


# ============ 4. 政策与行业消息 ============

def concept_keywords(sector):
    kws = [sector, sector.replace('/', ' ')]
    kws += [p for p in sector.split('/') if p]
    kws += CONCEPT_MERGE.get(sector, [])
    kws += CONCEPT_NEWS_ALIAS.get(sector, [])
    # 过滤过短/泛词
    return list(dict.fromkeys([k for k in kws if len(k) >= 2]))


NOISE_WORDS = ['恒指', '恒科', '港股', '午评', '收评', '早评', '早盘', '午盘', '盘中', '收盘', '开盘',
               '低开', '高开', '涨超', '跌超', '大涨', '大跌', '涨幅', '跌幅', '个股', '评级', '目标价',
               '授出', '每股作价', '董事会', '股东大会', '招股']
POLICY_CUES = ['政策', '通知', '意见', '规划', '方案', '部署', '印发', '发布', '国务院', '发改委',
               '工信部', '能源局', '证监会', '财政部', '商务部', '委员会', '补贴', '试点', '标准',
               '条例', '办法', '关税', '出口', '进口', '招标', '中标', '订单', '涨价', '提价',
               '减产', '增产', '重组', '并购', '准入', '监管', '产业', '行业', '供应链', '产能']
NEG_CUES = ['下跌', '走低', '下挫', '跳水', '暴跌', '承压', '走弱', '亏损', '下滑', '下降', '放缓',
            '低迷', '处罚', '调查', '制裁', '加征', '限制', '出口管制', '风险', '警示', '裁员']
POS_CUES = ['上涨', '增长', '利好', '支持', '鼓励', '补贴', '突破', '中标', '订单', '扩产', '提速',
            '回暖', '复苏', '放宽', '降准', '降息', '减税', '规划', '试点', '推进', '加快', '提升']


def news_is_noise(title):
    return any(re.search(w, title) for w in NOISE_WORDS)


def news_sentiment(title):
    neg = any(w in title for w in NEG_CUES) and not any(w in title for w in ['亏损收窄', '降幅收窄'])
    pos = any(w in title for w in POS_CUES) and not any(w in title for w in ['下跌', '走低', '承压'])
    if pos and not neg:
        return '催化'
    if neg and not pos:
        return '压力'
    return '中性'


def match_sectors(title, kw_map):
    return [s for s, kws in kw_map.items() if any(k in title for k in kws)]


def fetch_policy_news(sectors, since_ts, until_ts, max_pages=6):
    """政策与行业消息。主源东财 7×24 快讯（newsapi.eastmoney.com，实测通），
    回退新浪财经滚动（feed.mix.sina.com.cn，本机常 403）。

    过滤：窗口内 → 主线关键词匹配 → 带政策/行业线索 → 剔港股/收评/评级等噪音 → 标记传闻词。
    """
    kw_map = {s: concept_keywords(s) for s in sectors}
    noise_words = ['恒指', '恒科', '港股', '午评', '收评', '早评', '早盘', '午盘', '盘中', '收盘', '开盘',
                   '低开', '高开', '涨超', '跌超', '大涨', '大跌', '涨幅', '跌幅', '个股', '评级', '目标价',
                   '授出', '每股作价', '获.*增持', '董事会', '股东大会', '招股']
    out, seen = [], set()

    # ── 主源：东财 7×24 快讯（按页翻，直到超出窗口）
    for page in range(1, max_pages + 1):
        url = ('https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_%d_.html' % page)
        try:
            txt = http_get(url, headers={'User-Agent': 'Mozilla/5.0',
                                        'Referer': 'https://finance.eastmoney.com/'})
            j = json.loads(re.sub(r'^var ajaxResult=', '', txt.strip()).rstrip(';'))
        except Exception:
            break
        lives = j.get('LivesList') or []
        if not lives:
            break
        oldest = None
        for x in lives:
            t_txt = x.get('showtime') or x.get('ordertime') or ''
            try:
                dt = datetime.datetime.strptime(t_txt[:19], '%Y-%m-%d %H:%M:%S')
            except Exception:
                continue
            ts = dt.timestamp()
            oldest = ts if oldest is None else min(oldest, ts)
            if ts < since_ts or ts > until_ts:
                continue
            title = (x.get('title') or x.get('simtitle') or '').strip()
            url_x = x.get('url_w') or x.get('url_m') or ''
            if not title or not url_x or url_x in seen:
                continue
            if any(re.search(w, title) for w in noise_words):
                continue
            matched = match_sectors(title, kw_map)
            if not matched:
                continue
            if not any(c in title for c in POLICY_CUES):
                continue
            seen.add(url_x)
            out.append({'title': title, 'url': url_x, 'time': dt.strftime('%Y-%m-%d %H:%M'),
                        'sectors': matched, 'rumor': any(w in title for w in RUMOR_WORDS),
                        'sentiment': news_sentiment(title), 'source': '东财7×24快讯'})
        if oldest is not None and oldest < since_ts:
            break

    # ── 回退：新浪财经滚动（403 时静默跳过）
    if not out:
        for page in range(1, 25):
            url = ('https://feed.mix.sina.com.cn/api/roll/get?pageid=153&lid=2516&num=50&page=%d' % page)
            try:
                txt = http_get(url, headers={'User-Agent': 'Mozilla/5.0',
                                            'Referer': 'https://finance.sina.com.cn/'})
                j = json.loads(txt)
            except Exception:
                break
            data = (j.get('result') or {}).get('data') or []
            if not data:
                break
            oldest = None
            for x in data:
                try:
                    ts = int(x.get('ctime'))
                except Exception:
                    continue
                oldest = ts if oldest is None else min(oldest, ts)
                if ts < since_ts or ts > until_ts:
                    continue
                title = x.get('title') or ''
                url_x = x.get('url') or ''
                if not title or not url_x or url_x in seen:
                    continue
                if news_is_noise(title) or any(re.search(w, title) for w in noise_words):
                    continue
                matched = match_sectors(title, kw_map)
                if not matched or not any(c in title for c in POLICY_CUES):
                    continue
                seen.add(url_x)
                out.append({'title': title, 'url': url_x,
                            'time': datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M'),
                            'sectors': matched, 'rumor': any(w in title for w in RUMOR_WORDS),
                            'sentiment': news_sentiment(title), 'source': '新浪滚动'})
            if oldest is not None and oldest < since_ts:
                break

    out.sort(key=lambda x: x.get('time') or '', reverse=True)
    return out[:10]


def _fetch_policy_news_sina_only(sectors, since_ts, until_ts, max_pages=25):
    """[备用] 新浪财经滚动新闻。新浪 feed 本机 403，已并入 fetch_policy_news 作回退。"""
    kw_map = {s: concept_keywords(s) for s in sectors}
    # 盘面复盘/港股个股噪音：不算“政策与行业消息”
    noise_words = ['恒指', '恒科', '港股', '午评', '收评', '早评', '早盘', '午盘', '盘中', '收盘', '开盘',
                   '低开', '高开', '涨超', '跌超', '大涨', '大跌', '涨幅', '跌幅', '个股', '评级', '目标价',
                   '授出', '每股作价', '获.*增持', '董事会', '股东大会', '招股']
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        url = ('https://feed.mix.sina.com.cn/api/roll/get?pageid=153&lid=2516&num=50&page=%d' % page)
        try:
            txt = http_get(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn/'})
            j = json.loads(txt)
        except Exception:
            break
        data = (j.get('result') or {}).get('data') or []
        if not data:
            break
        oldest = None
        for x in data:
            try:
                ts = int(x.get('ctime'))
            except Exception:
                continue
            oldest = ts if oldest is None else min(oldest, ts)
            if ts < since_ts or ts > until_ts:
                continue
            title = x.get('title') or ''
            url_x = x.get('url') or ''
            if not title or not url_x or url_x in seen:
                continue
            if news_is_noise(title):
                continue
            matched = match_sectors(title, kw_map)
            if not matched:
                continue
            # 需带政策/行业线索，纯公司个体新闻不算
            if not any(c in title for c in POLICY_CUES):
                continue
            seen.add(url_x)
            rumor = any(w in title for w in RUMOR_WORDS)
            out.append({
                'title': title, 'url': url_x,
                'time': datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M'),
                'sectors': matched, 'rumor': rumor, 'sentiment': news_sentiment(title),
            })
        if oldest is not None and oldest < since_ts:
            break
    out.sort(key=lambda x: x['time'], reverse=True)
    return out[:10]


# ============ 5. 组装报告 ============

def fetch_policy_search(sectors, since_dt, until_dt):
    """定向检索（补召回）：按主线关键词查东财资讯搜索，按时间倒序，只留窗口内且过同一套噪音/线索筛选。"""
    kw_map = {s: concept_keywords(s) for s in sectors}
    out, seen = [], set()
    calls = 0
    for sector, kws in list(kw_map.items())[:8]:
        keys = [sector] + [k for k in kws if len(k) <= 8][:2]
        for kw in list(dict.fromkeys(keys))[:3]:
            if calls >= 18:
                break
            calls += 1
            param = {"uid": "", "keyword": kw, "type": ["cmsArticleWebOld"],
                     "client": "web", "clientType": "web", "clientVersion": "curr",
                     "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "time",
                                                    "pageIndex": 1, "pageSize": 20,
                                                    "preTag": "", "postTag": ""}}}
            url = ('https://search-api-web.eastmoney.com/search/jsonp?cb=cb&param='
                   + urllib.parse.quote(json.dumps(param, ensure_ascii=False)))
            try:
                txt = http_get(url, headers={'User-Agent': 'Mozilla/5.0',
                                             'Referer': 'https://so.eastmoney.com/'})
                j = json.loads(re.sub(r'^cb\(|\);?$', '', txt.strip()))
                arts = ((j.get('result') or {}).get('cmsArticleWebOld') or [])
            except Exception:
                continue
            for a in arts:
                title = (a.get('title') or '').replace('<em>', '').replace('</em>', '')
                code = a.get('code') or ''
                if not title or not code or code in seen:
                    continue
                try:
                    t = datetime.datetime.strptime(a.get('date'), '%Y-%m-%d %H:%M:%S')
                except Exception:
                    continue
                if t < since_dt or t > until_dt:
                    continue
                if news_is_noise(title) or not any(k in title for k in kw_map.get(sector, [sector])):
                    continue
                if not any(c in title for c in POLICY_CUES):
                    continue
                seen.add(code)
                out.append({
                    'title': title,
                    'url': 'https://finance.eastmoney.com/a/%s.html' % code,
                    'time': t.strftime('%Y-%m-%d %H:%M'),
                    'sectors': match_sectors(title, kw_map) or [sector],
                    'rumor': any(w in title for w in RUMOR_WORDS),
                    'sentiment': news_sentiment(title),
                    'source': a.get('mediaName') or '东方财富',
                })
    out.sort(key=lambda x: x['time'], reverse=True)
    return out


def fmt_pct(v):
    return ('%+.2f%%' % v) if v is not None else '未核实'


def build_facts(date_str, prep, analysis, us, anns, news):
    """隔夜判据包：只给事实，结论交模型。

    美股四大指数逐项（数值/涨跌幅/数据时点）、公告逐条（时间/类型/涉及板块/是否风险类）、
    政策消息逐条（时间/标题/涉及板块/情绪倾向）、昨日观察单板块，以及方法口径与纪律。
    """
    return {
        'date': date_str,
        '美股': [{'name': u.get('name'), 'value': u.get('value'), 'pct': u.get('pct'),
                 'time': u.get('time')} for u in (us or [])],
        '公告': [{'time': x.get('time'), 'title': x.get('title'), 'type': x.get('type'),
                 'sector': x.get('sector'), 'risk': bool(x.get('risk')),
                 'source': x.get('source') or '东财公告',
                 'time_precision': x.get('time_precision') or 'second',
                 'summary': x.get('summary')} for x in (anns or [])],
        '政策消息': [{'time': x.get('time'), 'title': x.get('title'),
                    'sectors': x.get('sectors'), 'sentiment': x.get('sentiment'),
                    'rumor': False if not x.get('rumor') else True,
                    'source': x.get('source') or '新浪财经', 'url': x.get('url')} for x in (news or [])],
        '昨日观察单板块': [g.get('sector') for g in ((prep or {}).get('groups') or [])],
        '方法口径': {
            '判断范围': '只判隔夜外部变量与国内消息对今日竞价情绪的影响，不改昨日复盘结论、不产生买点',
            '美股': '三大指数与费城半导体分开看：指数定外部情绪基调，费半单独映射A股半导体/科技',
            '公告': '风险提示、异动、立案类优先识别为压力；业绩/订单类为正面；澄清类削弱题材',
            '政策': '只认可核实来源与真实受益方向，消息不自动认定核心',
            '纪律': '未核实明说、不编造；买点仍只在09:25竞价天量龙头抢筹上跳弱转强',
        },
    }


GATE = None


def build_report(date_str, prep, analysis, us, anns, news, prep_issue, verdict=None):
    global GATE
    GATE = model_gate.Gate('overnight', date_str)
    GATE.load()
    L = []
    cd = cn_date(date_str)
    L.append('# %s竞价前隔夜消息' % cd)
    L.append('')
    if prep is None:
        L.append('**预备名单未核实**：%s。以下不编造观察名单，仅列已核实的隔夜外部变量。' % prep_issue)
        L.append('')
    else:
        n_sec = len(prep.get('groups', []))
        n_stk = sum(len(g.get('stocks', [])) for g in prep.get('groups', []))
        emo = prep.get('emotion', {})
        phase = emo.get('状态', '未核实')
        mainline = prep.get('mainline', {}).get('候选主线', [])
        has_full = any(x.get('过几条') == 3 for x in mainline)
        if phase in ('发酵/涨潮', '高潮') and has_full:
            pos = '按一字助攻定仓位上限'
        else:
            pos = '情绪/抢筹被拦，仓位0（放弃，无买点）'
        L.append('预备名单已核对：供%s竞价使用，基于%s收盘复盘，观察板块%d个、个股%d只；昨日情绪定性：%s；昨日仓位结论：%s。'
                 % (cd, cn_date(prep.get('based_on_review_date') or ''), n_sec, n_stk, phase, pos))
        L.append('')

    # ===== 一、隔夜要点 =====
    L.append('## 一、隔夜要点')
    L.append('')
    no_major = (not anns) and (not news)
    if no_major:
        L.append('无重大隔夜消息（观察单相关公告、与主线直接相关的政策行业消息均未检出；美股指数仅作外部情绪变量，列示如下）。')
        L.append('')
    # 1) 美股指数
    if us:
        parts = []
        links = []
        dset = sorted({u['date'] for u in us if u.get('date')})
        for u in us:
            parts.append('%s报%s点、%s' % (u['name'], ('%.2f' % u['value']).rstrip('0').rstrip('.'), fmt_pct(u['pct'])))
            links.append('[%s](%s)' % (u['name'], u['link']))
        date_txt = ('美东时间%s收盘' % ('、'.join(dset))) if dset else '日期未核实'
        L.append('**美股三大指数与费城半导体指数**：%s，%s；只作外部情绪变量，不直接推导A股结论。来源：%s'
                 % (date_txt, '，'.join(parts), ' '.join(links)))
        L.append('')
    # 2) 公司公告
    if anns:
        for a in anns[:10]:
            risk_tag = '·风险提示/监管类' if a['risk'] else ''
            L.append('**%s（%s·%s%s）**：%s %s 发布《%s》（公告类别：%s）。[来源](%s)'
                     % (a['stock'], a['sector'], a['role'], risk_tag, a['time'][:10], a['time'][11:16],
                        a['title'], a['column'] or '公告', a['link']))
            L.append('')
    else:
        L.append('**公司公告**：观察名单龙头、关键助攻当晚无新重大公告（未检出异动公告、风险提示、监管工作函、澄清公告）。')
        L.append('')
    # 3) 政策与行业消息
    if news:
        for n in news[:8]:
            sec_txt = '、'.join(n['sectors'])
            rumor_txt = '（传闻口径，仅作情绪变量，未确认）' if n['rumor'] else ''
            L.append('**%s**：%s（%s，来源：新浪财经）%s。[来源](%s)'
                     % (sec_txt, n['title'], n['time'], rumor_txt, n['url']))
            L.append('')
    else:
        L.append('**政策与行业消息**：与主线方向直接相关的隔夜消息未检出。')
        L.append('')

    L.append(GATE.ask('o1_隔夜解读', '一、隔夜要点',
        '隔夜外部变量对今日观察单是加分、减分还是无关，关键的一条是哪条',
        evidence={'date': date_str, '美股': us,
                  '公告': [{'stock': x.get('name'), 'sector': x.get('sector'),
                           'title': x.get('title'), 'risk': x.get('risk')} for x in (anns or [])][:20],
                  '消息': [{'title': x.get('title'), 'sectors': x.get('sectors')} for x in (news or [])][:20],
                  '观察板块数': len((prep or {}).get('groups') or [])},
        hint='只判隔夜变量对竞价的影响权重；不预测全天，不改昨日仓位结论'))
    L.append('')

    # ===== 二、对今日观察单的影响与竞价重点 =====
    L.append('## 二、对今日观察单的影响与竞价重点')
    L.append('')
    if prep is None:
        L.append('预备名单未核实，无法按观察单逐板块核对；请先确认收盘复盘与预备文件。')
        L.append('')
    else:
        ana_map = {a['concept']: a for a in (analysis or {}).get('analyses', [])}
        no_direct = []
        for g in prep.get('groups', []):
            sector = g['sector']
            a = ana_map.get(sector, {})
            echelon = a.get('echelon_days')
            ow = a.get('one_word') or {}
            ow_total = ow.get('total', 0)
            if ow_total:
                ow_desc = '一字助攻%d只（首板%d、2板%d、3板%d）' % (
                    ow_total, ow.get('首板', 0), ow.get('2板', 0), ow.get('3板', 0))
                ow_names = '、'.join('%s%s' % (x['name'], '·打开' if x.get('盘中打开') else '')
                                    for x in (ow.get('names') or []))
                if ow_names:
                    ow_desc += '：' + ow_names
            else:
                ow_desc = '一字助攻0只'
            status = g.get('title') or ''
            if status.startswith(sector):
                status = status[len(sector):]
            status = status or '观察'
            echelon_txt = ('梯队连续%d天' % echelon) if echelon else '梯队天数未核实'
            # 隔夜影响
            sec_anns = [x for x in anns if x['sector'] == sector]
            lead_risk = [x for x in sec_anns if x['role'] == '龙头' and x['risk']]
            any_risk = [x for x in sec_anns if x['risk']]
            sec_news = [x for x in news if sector in x['sectors']]
            if lead_risk:
                impact = '压力——龙头%s有%s类公告（%s），是竞价承接的直接变量' % (
                    lead_risk[0]['stock'], '风险提示/监管', lead_risk[0]['title'])
            elif any_risk:
                impact = '压力——%s有风险提示/监管类公告（%s），关注竞价承接' % (
                    any_risk[0]['stock'], any_risk[0]['title'])
            elif sec_news:
                sents = [x.get('sentiment') or '中性' for x in sec_news]
                if '压力' in sents and '催化' not in sents:
                    direction = '压力'
                elif '催化' in sents and '压力' not in sents:
                    direction = '催化'
                else:
                    direction = '中性（多空信息并存）'
                impact = '%s——隔夜有与板块直接相关的消息（%s），只说方向、不预判强弱' % (
                    direction, sec_news[0]['title'])
            elif sec_anns:
                impact = '中性提示——%s发布公告（%s），非直接利空，需看竞价承接' % (
                    sec_anns[0]['stock'], sec_anns[0]['title'])
            else:
                impact = '无直接影响'
                no_direct.append(sector)
            # 竞价重点
            ld = a.get('leader') or {}
            ld_name = ld.get('name') or (g['stocks'][0]['name'] if g.get('stocks') else '龙头未核实')
            ld_lbc = ld.get('lbc') or 0
            broken = [s['name'] for s in g.get('stocks', []) if _prior.is_broken(s.get('prior_state'))]
            risk_names = [x.get('name') for x in (a.get('risk') or [])][:4]
            focus = ('竞价重点看：龙头%s（%s板）竞价是否放量换手承接、板块能否出现一字助攻、断板股（%s）承接、跌停股是否修复；一字加速不追。'
                     % (ld_name, ld_lbc if ld_lbc else '?', '、'.join(broken or risk_names) or '如有'))
            L.append('**%s**（%s，%s；%s）：隔夜消息影响：%s。%s'
                     % (sector, echelon_txt, status, ow_desc, impact, focus))
            L.append('')
        if no_direct:
            L.append('无直接隔夜消息的板块（%s）：合并一句说明——只看梯队延续与承接。' % '、'.join(no_direct))
            L.append('')

    # ===== 整体判断（有模型判定则用模型结论） =====
    if isinstance(verdict, dict) and verdict.get('overall'):
        L.append('**整体判断**：%s' % verdict['overall'])
        L.append('')
        if verdict.get('mapping'):
            L.append('**板块映射**：%s' % verdict['mapping'])
            L.append('')
        if verdict.get('risks'):
            L.append('**隔夜风险**：%s' % verdict['risks'])
            L.append('')
        L.append('以上判断由模型依据判据包给出；昨日结论不因隔夜消息改判，买点仍只在09:25竞价天量龙头抢筹上跳弱转强。')
        L.append('')
        L.append('以上为方法学习记录，不构成投资建议。')
        return '\n'.join(L)
    if us:
        us_down = all(u['pct'] < 0 for u in us if u.get('pct') is not None)
        sox = next((u for u in us if '费城' in u['name']), None)
    else:
        us_down, sox = False, None
    ext = []
    if us_down:
        ext.append('美股三大指数隔夜收跌，外部情绪偏压力')
    elif us:
        ext.append('美股三大指数隔夜涨跌互现/波动有限，外部情绪变量中性')
    if sox and sox['pct'] < 0:
        ext.append('费城半导体%s，对A股半导体等科技方向偏压力' % fmt_pct(sox['pct']))
    dom_sectors = []
    for x in news:
        for s in x['sectors']:
            if s not in dom_sectors:
                dom_sectors.append(s)
    ann_sectors = []
    risk_sectors = []
    for x in anns:
        if x['sector'] not in ann_sectors:
            ann_sectors.append(x['sector'])
        if x['risk'] and x['sector'] not in risk_sectors:
            risk_sectors.append(x['sector'])
    ext_txt = '；'.join(ext) if ext else '外部变量未核实'
    segs = []
    if dom_sectors:
        segs.append('国内政策/行业消息涉及' + '、'.join(dom_sectors))
    if ann_sectors:
        segs.append('公告涉及' + '、'.join(ann_sectors))
    if risk_sectors:
        segs.append('风险提示/监管类公告落在' + '、'.join(risk_sectors))
    dom_txt = '；'.join(segs) if segs else '与主线直接相关的国内政策消息与公告未检出'
    L.append('**脚本小结（只作对照）**：%s；%s。' % (ext_txt, dom_txt))
    L.append('')
    L.append(GATE.ask('o2_竞价重点', '二、对今日观察单的影响与竞价重点',
        '把影响落到竞价动作：09:20/09:24/09:25 三个时点各看什么，哪些板块今天直接放弃',
        evidence={'date': date_str,
                  '观察板块': [{'板块': g.get('sector'), '个股数': len(g.get('stocks') or []),
                             '龙头': (g.get('stocks') or [{}])[0].get('name') if g.get('stocks') else None}
                            for g in ((prep or {}).get('groups') or [])],
                  '公告涉及板块': ann_sectors, '风险板块': risk_sectors, '消息涉及板块': dom_sectors},
        hint='昨日结论不因隔夜改判；只认天量龙头抢筹上跳弱转强＋一字助攻；可观测指标：竞价跌停家数、一字数、末段上跳'))
    L.append('')
    L.append('以上为方法学习记录，不构成投资建议。')
    text = '\n'.join(L)
    return GATE.fill(text)


# ============ 6. 写入预备文件 overnight_notes ============

def build_notes(date_str, us, anns, news):
    """把核实后的隔夜要点整理成结构化条目，供 09:19 竞价任务与报告引用。"""
    notes = []
    if us:
        parts = []
        for u in us:
            parts.append('%s%s点%s（%s）' % (u['name'], ('%.2f' % u['value']), fmt_pct(u['pct']), u['date']))
        notes.append({
            'date': date_str, 'type': '指数', 'title': '美股三大指数与费城半导体指数',
            'text': '；'.join(parts) + '；仅作外部情绪变量',
            'link': us[0]['link'], 'sector': '', 'stock': '',
        })
    for a in anns[:10]:
        notes.append({
            'date': date_str, 'type': '公告', 'title': '%s（%s·%s）' % (a['stock'], a['sector'], a['role']),
            'text': '%s 发布《%s》（%s）' % (a['time'][:16], a['title'], a['column']),
            'link': a['link'], 'sector': a['sector'], 'stock': a['stock'], 'risk': a['risk'],
        })
    for n in news[:8]:
        notes.append({
            'date': date_str, 'type': '政策行业', 'title': '、'.join(n['sectors']),
            'text': n['title'] + ('（传闻口径，仅作情绪变量）' if n['rumor'] else ''),
            'link': n['url'], 'sector': n['sectors'][0], 'stock': '',
        })
    if not anns and not news:
        notes.append({
            'date': date_str, 'type': '无重大', 'title': '无重大隔夜消息',
            'text': '%s 观察单相关公告与主线政策均未检出，无重大隔夜消息' % date_str,
            'link': '', 'sector': '', 'stock': '',
        })
    return notes


def append_notes(prep_path, notes):
    """去重追加到预备文件 overnight_notes，保留已有条目，不动其它字段。"""
    prep = json.load(open(prep_path, encoding='utf-8'))
    existing = prep.get('overnight_notes') or []
    def key(x):
        if isinstance(x, dict):
            return (x.get('date'), x.get('type'), x.get('title'), x.get('link'))
        return ('str', str(x))
    have = {key(x) for x in existing}
    added = 0
    for n in notes:
        if key(n) in have:
            continue
        existing.append(n)
        have.add(key(n))
        added += 1
    prep['overnight_notes'] = existing
    json.dump(prep, open(prep_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    return added, len(existing)


def main():
    ap = argparse.ArgumentParser(description='隔夜简报（08:30 运行）')
    ap.add_argument('--date', default=datetime.date.today().strftime('%Y-%m-%d'))
    ap.add_argument('--no-email', action='store_true', help='只生成报告不发邮件')
    ap.add_argument('--facts-out', help='判据包输出路径（模型判定用）')
    ap.add_argument('--verdict-json', help='模型判定结果 JSON（overall/mapping/risks）')
    ap.add_argument('--verdict', help='模型判定闸门 JSON（默认按路径自动加载）')
    args = ap.parse_args()
    date_str = args.date
    now = datetime.datetime.now()
    cutoff = datetime.datetime.strptime(date_str + ' 08:30:00', '%Y-%m-%d %H:%M:%S')
    if now > cutoff:
        now = cutoff  # 08:30 之后补跑也按 08:30 简报口径截断，不把盘中新闻算作隔夜

    prep, analysis, prep_issue = load_prep_checked(date_str)
    print('[1] 预备文件校验:', 'OK' if prep else ('未核实 - ' + prep_issue))

    print('[2] 抓取美股指数...')
    us = fetch_us_indices()
    print('    ', '、'.join('%s %s %s' % (u['name'], u['value'], fmt_pct(u['pct'])) for u in us) or '未取到')

    since = datetime.datetime.strptime(prev_trade_day(date_str) + ' 15:00:00', '%Y-%m-%d %H:%M:%S')
    until = now

    anns, stocks = [], []
    if prep:
        stocks = build_watchlist(prep, analysis)
        print('[3] 查询观察单公司公告（%d 只）...' % len(stocks))
        anns = fetch_announcements(stocks, since, until)
        print('    东财公告命中 %d 条' % len(anns))
        # 巨潮补充互证：只补东财没有的"独有公告"
        _cn = fetch_cninfo_announcements(stocks, since, until)
        def _norm(a):
            t = (a.get('title') or '').strip()
            return (a.get('code'), re.sub(r'^[^:：]{1,10}[:：]', '', t))

        _have = set(_norm(a) for a in anns)
        _add = [x for x in _cn if _norm(x) not in _have]
        if _add:
            print('    巨潮补充独有公告 %d 条（东财已含 %d 条）' % (len(_add), len(_cn) - len(_add)))
            anns = sorted(anns + _add, key=lambda x: x['time'], reverse=True)
        else:
            print('    巨潮互证：无独有公告（巨潮命中 %d 条均已在东财）' % len(_cn))
    else:
        print('[3] 跳过公司公告查询（预备名单未核实）')

    print('[4] 抓取与主线相关的政策行业消息...')
    sectors = [g['sector'] for g in (prep or {}).get('groups', [])]
    news = fetch_policy_news(sectors, since.timestamp(), until.timestamp()) if sectors else []
    print('    滚动新闻命中 %d 条' % len(news))
    if sectors:
        extra_news = fetch_policy_search(sectors, since, until)
        print('    定向检索命中 %d 条（补召回）' % len(extra_news))
        seen_t = set((n.get('title') or '').strip() for n in news)
        for n in extra_news:
            t = (n.get('title') or '').strip()
            if t and t not in seen_t:
                seen_t.add(t)
                news.append(n)
        news.sort(key=lambda x: x.get('time') or '', reverse=True)
        news = news[:12]

    facts = build_facts(date_str, prep, analysis, us, anns, news)
    fp = args.facts_out or sandbox.redirect(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        'data', 'prep', 'overnight_facts_%s.json' % date_str))
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    json.dump(facts, open(fp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('[判据包]', fp)
    verdict = None
    if args.verdict_json:
        verdict = json.load(open(args.verdict_json, encoding='utf-8'))
        print('[模型判定] 已注入', os.path.basename(args.verdict_json))
    report = build_report(date_str, prep, analysis, us, anns, news, prep_issue, verdict)
    os.makedirs(REPORT_DIR, exist_ok=True)
    rp = os.path.join(REPORT_DIR, '%s竞价前隔夜消息.md' % cn_date(date_str))
    open(rp, 'w', encoding='utf-8').write(report)
    jf, mf = GATE.save_request()
    if jf:
        print('[判定请求单]', mf)
        print('[判定覆盖]', GATE.summary())
    print('[5] 报告已生成:', rp)
    if not args.no_email:
        try:
            from common import mailer
            terms = ['催化', '压力', '中性提示', '准主线观察', '超预期', '符合预期', '低于预期']
            for g in (prep or {}).get('groups', []):
                terms.append(g.get('sector', ''))
                for st in g.get('stocks', []):
                    terms.append(st.get('name', ''))
            mailer.send_report_email('%s竞价前隔夜消息' % cn_date(date_str), report, bold_terms=terms)
        except Exception as e:
            print('[邮件] 跳过:', e)

    if prep:
        notes = build_notes(date_str, us, anns, news)
        prep_path = os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % date_str)
        added, total = append_notes(prep_path, notes)
        print('[6] overnight_notes 追加 %d 条（现共 %d 条）' % (added, total))
    else:
        print('[6] 预备文件未核实，未写入 overnight_notes')

    print('\n' + '=' * 60 + '\n')
    print(report)


if __name__ == '__main__':
    main()
