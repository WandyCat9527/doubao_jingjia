# -*- coding: utf-8 -*-
"""
【已停用 · 仅存档】此旧引擎依赖 config.json 的 seed_stocks 种子股名单，违反"数据全部实时抓取"原则。
正式链路请用 review_engine.py（bash run.sh review），它用当日实时涨停/炸板池生成预备文件，无任何预置个股名单。
保留本文件仅供历史对照，勿在正式流程调用；config.json 已移除 themes/seed_stocks，直接运行本文件会报错。

收盘复盘模块 —— 前一交易日 15:05 运行
输出下一交易日预备文件 data/prep/next_auction_prep_<下一交易日>.json

核心逻辑（对应规格文档第三节）：
  1. 拉当日涨停/炸板/跌停池（东财），按行业板块（hybk）聚类 → 找热门方向
  2. 每个候选主题：统计涨停家数、龙头连板高度、低位首板数、梯队延续天数
  3. 按四条标准打分：热门方向 / 近7天梯队延续 / 离主线三条多近 / 保留规则
  4. 每板块选四类股：龙头 / 梯队股 / 低位助攻 / 风险股
  5. 每只股算 prior_state：连板数、5日涨幅、成交额、是否天量、是否断板
  6. 判定情绪（emotion）与主线（mainline）

只用当日收盘及此前数据，不预知次日。
"""
import os
import sys
import json
import argparse
import datetime
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import datasource as ds

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, 'config.json')
PREP_DIR = os.path.join(HERE, 'data', 'prep')


def load_config():
    return json.load(open(CONFIG, encoding='utf-8'))


def next_trade_day(date_str):
    """简单版：跳过周末。正式环境应对接交易日历。"""
    d = datetime.datetime.strptime(date_str, '%Y-%m-%d')
    d += datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def collect_pools(date_str):
    """拉当日三大池，返回结构化数据。"""
    ymd = date_str.replace('-', '')
    lu, lu_total, e1 = ds.em_limit_up(ymd)
    lb, lb_total, e2 = ds.em_limit_break(ymd)
    ld, ld_total, e3 = ds.em_limit_down(ymd)
    return {
        'limit_up': lu, 'lu_total': lu_total,
        'limit_break': lb, 'lb_total': lb_total,
        'limit_down': ld, 'ld_total': ld_total,
        'errors': [x for x in (e1, e2, e3) if x],
    }


# 行业关键词 → 主题名（把东财 hybk 细分行业归入配置里的主题）
THEME_KEYWORDS = {
    '装备制造': ['设备', '机械', '通用', '专用', '电机', '自动化', '机器人', '减速器', '军工', '航空'],
    '半导体': ['半导体', '芯片', '元件', '电子', '光学', '集成电路'],
    '电力/电网设备': ['电力', '电网', '热电', '能源', '燃气', '水务', '环境'],
    '大消费': ['零售', '食品', '饮料', '旅游', '酒店', '家电', '小家电', '服装', '纺织', '家居用品', '白酒'],
    '华为算力/通信': ['通信', '软件', '计算机', 'IT', '互联网', '游戏', '算力'],
    '网络安全/量子科技': ['软件', '通信'],
    '装修建材/家居': ['建材', '装修', '家居', '房地产服务', '装饰'],
    '房地产开发': ['房地产', '地产'],
    '汽车零部件/整车': ['汽车', '摩托', '整车', '零部件'],
    '医药医疗': ['医药', '医疗', '生物', '中药', '化学制药', '医疗器械'],
}


def classify_theme(hybk, name, concepts_text=''):
    """把一只涨停股归入主题。返回主题名或 None。"""
    text = (hybk or '') + ' ' + (name or '') + ' ' + (concepts_text or '')
    best, best_score = None, 0
    for theme, kws in THEME_KEYWORDS.items():
        score = sum(1 for kw in kws if kw in text)
        if score > best_score:
            best, best_score = theme, score
    return best if best_score > 0 else None


def stock_state(code, date_str):
    """用腾讯K线算个股 prior_state。"""
    bars = ds.tencent_kline(code, 40)
    if not isinstance(bars, list) or not bars:
        return {'error': 'K线获取失败'}
    # 定位复盘日
    idx = next((i for i, b in enumerate(bars) if b['date'] == date_str), len(bars) - 1)
    cur = bars[idx]
    pct5 = ds.calc_5day_pct(bars, cur['date'])
    tian, tratio = ds.is_tianliang(bars, cur['date'])
    # 连板数：从复盘日往前数连续涨停（收盘涨幅>=9.5% 且 收盘≈最高）
    lbc = 0
    i = idx
    while i >= 1:
        b = bars[i]
        prev_close = bars[i - 1]['close']
        chg = (b['close'] / prev_close - 1) * 100 if prev_close else 0
        near_limit = chg >= 9.4 and abs(b['close'] - b['high']) < b['close'] * 0.002
        if near_limit:
            lbc += 1
            i -= 1
        else:
            break
    # 是否断板：昨日连板>=2 但今日未涨停
    broken = False
    if idx >= 1:
        prev_chg = (bars[idx - 1]['close'] / bars[idx - 2]['close'] - 1) * 100 if idx >= 2 else 0
        cur_chg = (cur['close'] / bars[idx - 1]['close'] - 1) * 100
        broken = prev_chg >= 9.4 and cur_chg < 9.4
    amount_yi = round(cur['volume'] * 100 * cur['close'] / 1e8, 2)  # 手→股→元→亿
    return {
        'close': cur['close'],
        'change_pct': round((cur['close'] / bars[idx - 1]['close'] - 1) * 100, 2) if idx >= 1 else 0,
        'lbc': lbc,
        'pct5': pct5,
        'tianliang': bool(tian),
        'vol_ratio5': tratio,
        'broken_board': broken,
        'amount_yi': amount_yi,
    }


def score_board(theme, stocks, pools, cfg, date_str):
    """按文档四条标准给主题打分，返回 (score, detail)。"""
    rules = cfg['mainline_rules']
    lu = pools['limit_up']
    # 该主题涨停股（用 hybk 归类）
    theme_lu = [x for x in lu if classify_theme(x.get('hybk'), x.get('name')) == theme]
    cnt = len(theme_lu)
    max_lbc = max([x.get('lbc') or 1 for x in theme_lu], default=0)
    low_assist = sum(1 for x in theme_lu if (x.get('lbc') or 1) == 1)  # 首板数
    # 主线上个股 5日涨幅与天量（用种子股+今日涨停股的代码）
    codes = [s['code'] for s in stocks] + [ds.to_thscode(x['code']) for x in theme_lu]
    codes = list(dict.fromkeys([c for c in codes if c]))[:20]
    pct5s, tian_cnt = [], 0
    for c in codes:
        st = stock_state(c, date_str)
        if st.get('pct5') is not None:
            pct5s.append(st['pct5'])
        if st.get('tianliang'):
            tian_cnt += 1
    max_pct5 = max(pct5s, default=0)
    # 四条标准打分
    s_hot = min(cnt, 5) * 2 + min(max_lbc, 7)          # 热门方向：涨停家数+龙头高度
    s_echelon = min(cnt, 3) * 2 if cnt >= 1 else 0      # 梯队延续近似（当日有涨停）
    s_mainline = 0
    if max_pct5 >= rules['day5_pct_min']:
        s_mainline += 3
    if low_assist >= rules['low_assist_min']:
        s_mainline += 3
    if max_lbc >= rules['echelon_days_min']:
        s_mainline += 2
    score = s_hot + s_echelon + s_mainline
    detail = {
        '涨停家数': cnt, '最高连板': max_lbc, '首板助攻': low_assist,
        '最大5日涨幅': max_pct5, '天量股数': tian_cnt,
        's_hot': s_hot, 's_echelon': s_echelon, 's_mainline': s_mainline,
        '入选涨停股': [{'code': x['code'], 'name': x['name'], 'lbc': x.get('lbc'), 'hybk': x.get('hybk')} for x in theme_lu],
    }
    return score, detail


def pick_stocks(theme, cfg, pools, date_str):
    """每主题选四类股：龙头/梯队股/低位助攻/风险股，附 prior_state。
    核心原则：主题配置里的 seed_stocks（人工圈定的核心观察股）全部保留，不漏股；
    东财当日涨停归类只作补充，且单主题补充不超过3只，避免噪声。"""
    lu = pools['limit_up']
    theme_lu = [x for x in lu if classify_theme(x.get('hybk'), x.get('name')) == theme]
    seed = {}
    for s in next((t for t in cfg['themes'] if t['name'] == theme), {}).get('seed_stocks', []):
        seed[ds.to_thscode(s['code'])] = s['name']
    # 核心种子股优先、全部保留
    cand = dict(seed)
    # 东财归类补充（最多3只非种子涨停股）
    added = 0
    for s in theme_lu:
        ths = ds.to_thscode(s['code'])
        if ths not in cand and added < 3:
            cand[ths] = s['name']
            added += 1
    out = []
    for code, name in list(cand.items())[:12]:
        st = stock_state(code, date_str)
        if st.get('error'):
            continue
        # 期望：默认承接；龙头放量换手/弱转强视 prior_state 定
        expect = '承接'
        if st['lbc'] >= 3:
            expect = '连板延续/放量换手'
        elif st['broken_board']:
            expect = '修复'
        elif st['tianliang'] and st['change_pct'] < 5:
            expect = '弱转强观察'
        out.append({
            'name': name, 'code': code.split('.')[0], 'thscode': code,
            'limit_pct': 20 if code.startswith(('30', '688')) else 10,
            'prior_close': st['close'],
            'prior_state': {
                '连板数': st['lbc'], '5日涨幅': st['pct5'], '成交额亿': st['amount_yi'],
                '天量': st['tianliang'], '量比5日': st['vol_ratio5'], '断板': st['broken_board'],
            },
            'expectation': expect,
        })
    # 排序：连板高者在前
    out.sort(key=lambda x: -x['prior_state']['连板数'])
    return out


def judge_emotion(pools):
    lu = pools['lu_total'] or 0
    lb = pools['lb_total'] or 0
    ld = pools['ld_total'] or 0
    seal_rate = round(lu / (lu + lb), 3) if (lu + lb) else 0
    return {
        '涨停家数': lu, '炸板家数': lb, '跌停家数': ld, '封板率': seal_rate,
        '状态': '退潮' if lb >= lu or ld > 5 else ('活跃' if lu >= 40 else '混沌'),
        '_note': '来自东财当日收盘池',
    }


def judge_mainline(board_scores):
    """主线三条：龙头5日>50% / ≥2只低位助攻 / 梯队连续3天有涨停。"""
    passed = []
    for bs in board_scores:
        d = bs['detail']
        hit = sum([
            d['最大5日涨幅'] >= 50,
            d['首板助攻'] >= 2,
            d['最高连板'] >= 3,
        ])
        if hit >= 2:
            passed.append({'板块': bs['theme'], '过几条': hit, '明细': d})
    return {'候选主线': passed[:3], '_note': '按主线三条，命中≥2条入候选'}


def build_prep(date_str, cfg, pools):
    for_date = next_trade_day(date_str)
    # 主题打分
    board_scores = []
    for t in cfg['themes']:
        score, detail = score_board(t['name'], t['seed_stocks'], pools, cfg, date_str)
        board_scores.append({'theme': t['name'], 'score': score, 'detail': detail})
    board_scores.sort(key=lambda x: -x['score'])
    top = board_scores[:cfg.get('select_top_n', 9)]
    # 生成 groups
    groups = []
    for i, bs in enumerate(top):
        stocks = pick_stocks(bs['theme'], cfg, pools, date_str)
        if not stocks:
            continue
        d = bs['detail']
        status = '梯队第%d天观察' % max(d['最高连板'], 1)
        if d['最大5日涨幅'] >= 50 and d['首板助攻'] >= 2:
            status = '准主线观察'
        groups.append({
            'title': '%s%s' % (bs['theme'], status),
            'sector': bs['theme'],
            '_score': bs['score'],
            '_detail': {k: v for k, v in d.items() if k != '入选涨停股'},
            'stocks': stocks,
        })
    prep = {
        'for_date': for_date,
        'based_on_review_date': date_str,
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'correction_applied': '',
        'emotion': judge_emotion(pools),
        'mainline': judge_mainline(board_scores),
        'echelons': [{'板块': g['sector'], 'title': g['title'], 'score': g['_score']} for g in groups],
        'indices': cfg['indices'],
        'groups': groups,
        'overnight_notes': [],
        '_data_errors': pools['errors'],
        '_note': '本文件由收盘复盘模块自动生成；隔夜消息待08:30追加。同花顺数据未用于本结论。',
    }
    return prep


def main():
    ap = argparse.ArgumentParser(description='收盘复盘：生成下一交易日竞价预备文件')
    ap.add_argument('--date', default=datetime.date.today().strftime('%Y-%m-%d'), help='复盘交易日 YYYY-MM-DD')
    args = ap.parse_args()
    cfg = load_config()
    print('[复盘日]', args.date)
    print('[1/3] 拉取当日涨停/炸板/跌停池...')
    pools = collect_pools(args.date)
    if pools['errors']:
        print('  [警告] 部分数据失败:', pools['errors'])
    print('  涨停', pools['lu_total'], '炸板', pools['lb_total'], '跌停', pools['ld_total'])
    print('[2/3] 主题打分与选股（需拉取个股K线，稍候）...')
    prep = build_prep(args.date, cfg, pools)
    print('[3/3] 生成预备文件...')
    os.makedirs(PREP_DIR, exist_ok=True)
    fp = os.path.join(PREP_DIR, 'next_auction_prep_%s.json' % prep['for_date'])
    json.dump(prep, open(fp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('  情绪:', prep['emotion']['状态'], '封板率', prep['emotion']['封板率'])
    print('  候选主线:', [x['板块'] for x in prep['mainline']['候选主线']])
    print('  入选板块(%d):' % len(prep['groups']), [g['sector'] for g in prep['groups']])
    print('[完成]', fp)


if __name__ == '__main__':
    main()
