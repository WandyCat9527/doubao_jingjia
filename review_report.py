# -*- coding: utf-8 -*-
"""
收盘复盘文字报告生成器 —— 严格按 2026-12-18 定版十四章格式

标题：X月X日收盘复盘
  开头结论 → 一、市场宽度与量能 → 二、高标池与量价 → 三、板块强弱及资金容量（热门前5）
  → 四、近7天概念复盘 → 五、综合证据 → 六、龙虎榜及资金结构 → 七、产业逻辑与催化
  → 八、趋势核心与新高 → 九、异常波动及监管 → 十、核心股票池 → 十一、午间判断验证
  → 十二、昨日竞价备选验证 → 十三、四条结论 → 十四、明日观察名单与情景预案
  结尾：方法推演学习，不构成投资建议。

无表格、未核实项明说不编造、板块/个股加粗。
输入 review_engine.py 生成的 review_analysis_<date>.json。
"""
import os
import sys
import json
import argparse
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import datasource as ds
from common import ths_cross as cx
from review_engine import load_config, next_trade_day, prev_trade_day, CONCEPT_MERGE

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT_DIR = os.path.join(HERE, 'data', 'reports')
ANALYSIS_DIR = os.path.join(HERE, 'data', 'prep')

IDX = {'上证指数': 'sh000001', '深证成指': 'sz399001', '创业板指': 'sz399006', '科创50': 'sh000688'}


def b(s):
    """Markdown 加粗。"""
    return '**%s**' % s if s else '**未核实**'


def pct(x, plus=True):
    if x is None:
        return '未核实'
    return ('%+.2f%%' % x) if plus else ('%.2f%%' % x)


def index_overview(date_str):
    """市场总览：指数收盘涨跌幅。

    当日（date_str == 今天）：优先用实时行情（sina_quotes），取到就按实时价/昨收算；
    历史日（回测/回填）：走新浪日K，按当日 bar 收盘与前一 bar 收盘算。
    两者都取不到时写「未核实」，不编造。成交额历史口径不可靠，一律明说未核实。
    """
    today = datetime.datetime.now().strftime('%Y-%m-%d')
    rows = {}
    if date_str == today:
        q = ds.sina_quotes(list(IDX.values()))
        if isinstance(q, dict):
            for name, code in IDX.items():
                v = q.get(ds.to_market_code(code))
                if isinstance(v, dict) and v.get('price') and v.get('prev_close'):
                    rows[name] = ((v['price'] / v['prev_close'] - 1) * 100, v['price'], '实时')
    if not rows:
        # 历史日，或当日实时失败 → 日K（datalen 覆盖到目标日，避免窗口太短取不到）
        span = (datetime.datetime.strptime(today, '%Y-%m-%d') -
                datetime.datetime.strptime(date_str, '%Y-%m-%d')).days
        datalen = max(12, min(200, span + 12))
        for name, code in IDX.items():
            bars = ds.sina_kline(code, datalen)
            if not isinstance(bars, list):
                continue
            i = next((k for k, x in enumerate(bars) if x['date'] == date_str), None)
            if i is None:
                continue
            prev = bars[i - 1]['close'] if i > 0 else bars[i]['close']
            chg = (bars[i]['close'] / prev - 1) * 100 if prev else 0
            rows[name] = (chg, bars[i]['close'], '日K')
    parts = []
    for name in IDX:
        r = rows.get(name)
        if r:
            parts.append('%s %.2f点%s' % (name, r[1], pct(r[0])))
        else:
            parts.append('%s收盘点位未核实' % name)
    return '；'.join(parts) + '。沪深两市成交额历史口径未核实，不编造。'


def concept_construction(concept):
    """概念行业构成说明（文档：合并时必须写明构成）。"""
    kws = CONCEPT_MERGE.get(concept, [])
    return '、'.join(kws) if kws else concept


def _yi(v):
    """成交额：元→亿元字符串。"""
    if v is None:
        return '未核实'
    try:
        return '%.0f亿元' % (float(v) / 1e8)
    except Exception:
        return '未核实'


def lifecycle(a):
    """生命周期判定（05家数序列）：启动/扩散/分化/退潮。"""
    series = a.get('daily') or []
    nums = [r['涨停数'] for r in series]
    if not nums:
        return '未核实'
    if nums[-1] == 0:
        return '退潮'
    peak = max(nums)
    if len(nums) >= 2 and nums[-1] >= peak:
        return '启动' if (a.get('echelon_days') or 1) <= 2 else '扩散'
    if nums[-1] < peak:
        return '分化'
    return '扩散'


def amount_line(extra):
    amt = extra.get('amount') or {}
    if not amt.get('ok'):
        return '沪深两市成交额**未核实**（新浪指数成交额字段未取到）。'
    yi = amt.get('yi')
    pv_yi = amt.get('prev_yi')
    if pv_yi:
        ring = (yi / pv_yi - 1) * 100
        return '沪深两市成交约%.0f亿元，环比前一交易日（%s，%.0f亿元）%+.1f%%。' % (
            yi, amt.get('prev_date'), pv_yi, ring)
    return '沪深两市成交约%.0f亿元；环比前一交易日**未核实**（历史量能记录缺失）。' % yi


def _name_of(analyses, code):
    """按代码反查涨停股名字。"""
    for a in analyses:
        for x in (a.get('all_stocks') or []):
            if str(x.get('code')) == str(code):
                return x.get('name') or code
    return code


def build_facts(date_str, ana):
    """收盘判据包：把十四章要用的证据压缩成结构化事实，定性/结论/选组交模型。"""
    emo = ana.get('emotion') or {}
    tot = ana.get('totals') or {}
    extra = ana.get('extra') or {}
    br = ana.get('breadth') or {}
    bamt = extra.get('board_amount') or {}
    groups = []
    for a in (ana.get('analyses') or []):
        ow = a.get('one_word') or {}
        ld = a.get('leader') or {}
        st = (ld.get('state') or {}) if isinstance(ld.get('state'), dict) else {}
        groups.append({
            'concept': a.get('concept'),
            '涨停家数': a.get('涨停家数'),
            '一字': {'total': ow.get('total'), '首板': ow.get('首板'), '2板': ow.get('2板'),
                     '3板': ow.get('3板'),
                     'names': [x.get('name') if isinstance(x, dict) else x for x in (ow.get('names') or [])]},
            'leader': {'name': ld.get('name'), 'lbc': ld.get('lbc'), 'pct5': st.get('pct5')},
            '梯队天数': a.get('echelon_days'),
            '主线三条过': a.get('passed'),
            '近7日涨停序列': [r.get('涨停数') for r in (a.get('daily') or [])],
            '低位助攻': [x.get('name') for x in (a.get('low_assist') or [])],
            '风险股': [x.get('name') for x in (a.get('risk') or [])],
            '梯队股': [{'name': x.get('name'), 'lbc': x.get('lbc')} for x in (a.get('all_stocks') or [])
                     if x.get('name') != ld.get('name') and (x.get('lbc') or 1) >= 2],
            '板块成交额': bamt.get(a.get('concept')),
        })
    return {
        'date': date_str,
        '情绪': {'涨停': tot.get('涨停'), '炸板': tot.get('炸板'), '跌停': tot.get('跌停'),
                 '封板率': emo.get('封板率'), '空间板': emo.get('空间板'), '阶段': emo.get('phase')},
        '市场宽度': br,
        '量能': (extra.get('amount') or {}),
        '首板占比': (extra.get('first_board') or {}),
        '行业格局': {'前列': ana.get('sectors'), '复盘外新板块': ana.get('new_sectors'),
                     '走弱板块': ana.get('weak_sectors')},
        '板块': groups,
        '公告原文': (extra.get('notices') or []),
        '主营核验': (extra.get('main_biz') or {}),
        '异动期': (extra.get('abnormal') or {}),
        '核心名称': (extra.get('core_name_map') or {}),
        '龙虎榜': (extra.get('lhb') or {}),
        '趋势新高': (extra.get('new_high') or []),
        '监管异常': (extra.get('anomaly') or []),
        '午间验证': (extra.get('noon') or {}),
        '昨日备选验证': (extra.get('yday') or {}),
        '昨日情绪': (ana.get('prev_emotion') or {}),
        '方法口径': {
            '三层': '热门概念前3全市场选；近7天概念逐个过状态/主线三条/去留；明日观察7组左右',
            '只判地位': '收盘复盘不产生买点，买点只在次日09:25竞价天量龙头抢筹上跳弱转强',
            '纪律': '未核实明说、不把未核实写成0；板块一只股只归一个概念，重叠不相加',
        },
    }


def build_report(date_str, ana, mv=None):
    d = ana['date']
    emo = ana['emotion']
    tot = ana['totals']
    analyses = ana['analyses']
    extra = ana.get('extra') or {}
    br = ana.get('breadth') or {}
    for_date = next_trade_day(date_str)
    dt = datetime.datetime.strptime(date_str, '%Y-%m-%d')
    title_day = '%d月%d日' % (dt.month, dt.day)
    L = []
    L.append('# %s收盘复盘' % title_day)
    L.append('')

    # ===== 开头结论 =====
    ow_sum = sum(a['one_word']['total'] for a in analyses if a.get('one_word'))
    phase = emo['phase']
    emo_pass = phase in ('发酵/涨潮', '高潮')
    full = [a for a in analyses if a['passed'] == 3]
    quasi = [a for a in analyses if a['passed'] == 2]
    ml_pass = '过' if full else ('半过' if quasi else '拦')
    if not emo_pass or ml_pass != '过':
        verdict = '放弃，仓位0'
    elif ow_sum >= 3:
        verdict = '轻仓试，仓位上限70%'
    elif ow_sum == 2:
        verdict = '轻仓试，仓位50%'
    elif ow_sum == 1:
        verdict = '轻仓试，仓位30%'
    else:
        verdict = '放弃，仓位0'
    idx = index_overview(date_str)
    L.append('超哥，%s收盘复盘：**%s**。%s' % (title_day, verdict, idx))
    L.append('')
    L.append('涨停%d只、炸板%d只、跌停%d只、封板率约%s，空间板最高%s连板；情绪定性：%s。' % (
        tot['涨停'], tot['炸板'], tot['跌停'],
        ('%.1f%%' % (emo['封板率'] * 100)) if emo['封板率'] else '未核实',
        emo['空间板'], phase))
    L.append('')

    # ===== 一、市场宽度与量能 =====
    L.append('## 一、市场宽度与量能')
    L.append('')
    if br.get('ok'):
        L.append('上涨%d家、下跌%d家、平盘%d家（全市场%d只，新浪 hs_a 快照自算）；涨超5%%共%d只（含临近涨停%d只），跌超5%%共%d只。' % (
            br['up'], br['down'], br['flat'], br['total'],
            br['up5'] + br['up9'], br['up9'], br['down5'] + br['down9']))
    else:
        L.append('上涨/下跌/平盘家数**未核实**（%s）。' % (br.get('note') or '全市场快照未抓到'))
    L.append(amount_line(extra))
    fb = extra.get('first_board') or {}
    if fb.get('ratio') is not None:
        L.append('首板占比%.1f%%（首板%d只 / 涨停%d只）。' % (fb['ratio'], fb['first'], fb['total']))
    L.append('口径：宽度用新浪全市场快照分页自算，不用东财指数涨跌平字段（该字段收盘后不填充）。')
    L.append('')

    # ===== 二、高标池与量价 =====
    L.append('## 二、高标池与量价（03）')
    L.append('')
    hp = extra.get('high_pool') or []
    if hp:
        for r in hp:
            if r['lbc'] < 2:
                continue
            bits = ['%s（%s）' % (b(r['name']), r.get('hybk') or '行业未核实')]
            bits.append('首封%s' % (r.get('fbt') or '未核实'))
            bits.append('炸板%s次' % (r.get('open_times') if r.get('open_times') is not None else '未核实'))
            if r.get('seal'):
                bits.append('封单%s' % cx.fmt_money(r['seal']))
            if r.get('turnover'):
                bits.append('换手%.1f%%' % r['turnover'])
            L.append('- %d板：%s。' % (r['lbc'], '，'.join(bits)))
        first_b = [r for r in hp if r['lbc'] == 1][:2]
        if first_b:
            L.append('- 首板最高封单：%s。' % '、'.join(
                '%s（%s）' % (b(r['name']), cx.fmt_money(r.get('seal'))) for r in first_b))
    else:
        L.append('- 高标池**未核实**（涨停池未取到）。')
    broken = extra.get('broken_high') or []
    if broken:
        L.append('- 断板高标：%s。' % '；'.join(
            '%s（近7日曾%d板，最后涨停日%s）' % (b(r['name']), r['lbc'], r['last_day'][5:]) for r in broken))
    else:
        L.append('- 断板高标：近7个交易日内无≥3板高标断板。')
    L.append('- 判断：空间高度%d板，%s。高度上移不等于买点。' % (
        emo['空间板'], '高度仍在扩张但需龙头封板质量确认' if emo['空间板'] and emo['空间板'] >= 3 else '高度偏低，情绪未确立'))
    L.append('')

    # ===== 三、板块强弱及资金容量（热门前5） =====
    L.append('## 三、板块强弱及资金容量（04，热门前5）')
    L.append('')
    bamt = extra.get('board_amount') or {}
    for i, a in enumerate(analyses[:5], 1):
        ow = a['one_word']
        ow_desc = ('一字助攻%d只（首%d/2板%d/3板%d）' % (
            ow['total'], ow['首板'], ow['2板'], ow['3板'])) if ow['total'] else '一字助攻0只'
        ld = a.get('leader') or {}
        L.append('%d、%s：涨停%d只，%s；龙头%s（%s板），梯队第%d天；板块成交额%s。' % (
            i, b(a['concept']), a['涨停家数'], ow_desc,
            b(ld.get('name')) if ld else b('未核实'), ld.get('lbc') or '未核实',
            a['echelon_days'], _yi(bamt.get(a['concept']))))
        if isinstance(mv, dict):
            md = (mv.get('hot_top5') or {}).get(a['concept']) if isinstance(mv.get('hot_top5'), dict) else None
            if not md:
                for x in (mv.get('hot_top5') or []):
                    if isinstance(x, dict) and x.get('sector') == a['concept']:
                        md = x
                        break
            if md:
                L.append('   定性（%s）：%s' % (md.get('verdict') or '未判定', md.get('detail') or '未核实'))
    L.append('')
    L.append('口径：概念一只股只归一个、重叠不相加；容量取东财概念板块成交额，取不到写未核实，不以涨停家数代替。')
    L.append('')
    secs = ana.get('sectors') or []
    if secs:
        L.append('全市场行业格局（按涨停家数）：%s。' % '；'.join(
            '%s %d只（最高%d板，龙头%s）%s' % (
                b(r['industry']), r['cnt'], r['max_lbc'], b(r['leader']),
                '（复盘外）' if not r.get('in_main') else '') for r in secs[:6]))
        nd = ana.get('new_sectors') or []
        if nd:
            L.append('复盘外新板块（≥2只涨停）：%s。' % '；'.join(
                '%s %d只' % (b(r['industry']), r['cnt']) for r in nd[:5]))
        wk = ana.get('weak_sectors') or []
        if wk:
            L.append('走弱板块（炸板≥2且涨停≤1）：%s。' % '；'.join(
                '%s（涨停%d、炸板%d）' % (b(x['industry']), x['up'], x['brk']) for x in wk[:5]))
        L.append('')

    # ===== 四、近7天概念复盘 =====
    L.append('## 四、近7天概念复盘（05家数序列＋06生命周期＋08龙头竞争）')
    L.append('')
    dates = ana.get('recent_days') or []
    if dates:
        L.append('近7个交易日：%s。' % '、'.join(dates))
        L.append('')
    for a in analyses:
        series = a.get('daily') or []
        nums = '/'.join(str(r['涨停数']) for r in series) if series else '未核实'
        ph = lifecycle(a)
        ld = a.get('leader') or {}
        ladder = a.get('leader_ladder') or []
        ladder_desc = '→'.join('%s(%s起)' % (b(x[1]), x[0][5:]) for x in ladder[-4:])
        L.append('%s：梯队第%d天，近几涨停家数%s，阶段判定**%s**；龙头%s（%s板），龙头竞争与卡位：%s；一字助攻%d只；主线三条过%d条。' % (
            b(a['concept']), a['echelon_days'], nums, ph,
            b(ld.get('name')) if ld else b('未核实'), ld.get('lbc') or '未核实',
            ladder_desc or '近7日无龙头更替记录', a['one_word']['total'], a['passed']))
        kj = '保留（不因单日分化移出，至梯队断裂确认）' if (a['passed'] >= 2 or a['echelon_days'] >= 3) else '降级保留观察'
        if isinstance(mv, dict):
            for x in (mv.get('seven_day') or []):
                if isinstance(x, dict) and x.get('sector') == a['concept']:
                    kj = '**%s**：%s' % (x.get('state') or '未判定', x.get('action') or '未核实')
                    break
        L.append('  - 去留：%s。' % kj)
        L.append('')
    L.append('保留规则：近7天曾三条过两条以上或梯队连续3天以上的板块，不因单日分化移出。')
    L.append('')

    # ===== 五、综合证据 =====
    L.append('## 五、综合证据（07）')
    L.append('')
    ev = (mv or {}).get('evidence') if isinstance(mv, dict) else None
    if isinstance(ev, dict) and (ev.get('support') or ev.get('negate')):
        if ev.get('support'):
            L.append('**支持面**：')
            for t in ev['support'][:6]:
                L.append('- %s' % t)
        if ev.get('negate'):
            L.append('**反证面**：')
            for t in ev['negate'][:6]:
                L.append('- %s' % t)
        if ev.get('phase'):
            L.append('**情绪阶段判定**：%s' % ev['phase'])
        L.append('')
    else:
        L.append('')
        sup, neg = [], []
        if br.get('ok'):
            sup.append('上涨%d家对下跌%d家（%s）' % (br['up'], br['down'], '多方占优' if br['up'] > br['down'] else '空方占优'))
            neg.append('跌超5%%%d只' % (br['down5'] + br['down9'])) if (br['down5'] + br['down9']) > 0 else None
        if tot['跌停'] <= 5:
            sup.append('跌停仅%d只，负反馈收敛' % tot['跌停'])
        else:
            neg.append('跌停%d只，负反馈仍在' % tot['跌停'])
        if tot['炸板'] >= 15:
            neg.append('炸板%d只，承接不足' % tot['炸板'])
        fb = extra.get('first_board') or {}
        if fb.get('ratio') is not None:
            (sup if fb['ratio'] >= 60 else neg).append('首板占比%.1f%%' % fb['ratio'])
        amt = extra.get('amount') or {}
        if amt.get('ok') and amt.get('prev_yi'):
            ring = amt['yi'] / amt['prev_yi'] - 1
            (sup if ring > 0 else neg).append('成交额环比%+.1f%%' % (ring * 100))
        L.append('- 支持：%s。' % ('；'.join(x for x in sup if x) or '无有效支持证据'))
        L.append('- 反证：%s。' % ('；'.join(x for x in neg if x) or '无有效反证'))
        L.append('- 结论：情绪阶段判定**%s**；%s。' % (
            phase, '情绪支持参与' if emo_pass else '退潮/分化期休息，不因指数单日修复认定复苏'))
        L.append('')

    # ===== 六、龙虎榜及资金结构 =====
    L.append('## 六、龙虎榜及资金结构（09）')
    L.append('')
    lhb = extra.get('lhb') or []
    org = extra.get('lhb_org') or []
    if not lhb and not org:
        L.append('**未核实**：龙虎榜当日数据在西向收盘后约17:00才发布，15:05复盘窗口取不到，本节不填、不推测。')
    else:
        top = lhb[:5]
        L.append('全席位口径净买额居前：%s。样本非全市场资金流，游资席位不进结论依据。' % '；'.join(
            '%s %s（净买%s，%s）' % (b(r['name']), pct(r['chg']), cx.fmt_money(r['net']), r['explain']) for r in top))
        if org:
            L.append('机构专用口径净买居前：%s。' % '；'.join(
                '%s 净%s' % (b(r['name']), cx.fmt_money(r['net'])) for r in org[:5]))
        else:
            L.append('机构专用口径**未核实**（当日无机构上榜或接口未返回）。')
    L.append('')

    # ===== 七、产业逻辑与催化 =====
    L.append('## 七、产业逻辑与催化（10）')
    L.append('')
    notices = extra.get('notices') or []
    mains = extra.get('main_biz') or {}
    notes = []
    try:
        pth = os.path.join(HERE, 'data', 'prep', 'next_auction_prep_%s.json' % date_str)
        if os.path.exists(pth):
            notes = json.load(open(pth, encoding='utf-8')).get('overnight_notes') or []
    except Exception:
        notes = []
    # 催化来源：隔夜要点（带来源链接优先）
    if notes:
        for n in notes[:4]:
            txt = n if isinstance(n, str) else (n.get('text') or n.get('title') or '')
            if txt:
                L.append('- 催化来源：%s' % txt)
    else:
        L.append('- 催化**未核实**：当日未有隔夜要点落盘，不编造产业逻辑。')
    # 主营核验：逐热门前5→龙头
    lines = []
    for a in analyses[:5]:
        ld = a.get('leader') or {}
        code = str(ld.get('code') or '')
        mb = mains.get(code) or {}
        if not mb or mb.get('_error'):
            lines.append('%s：龙头%s 主营**未核实**' % (b(a['concept']), b(ld.get('name')) if ld else '未核实'))
            continue
        scope = (mb.get('scope') or '')
        main_txt = '；'.join(x.get('kw') or '' for x in (mb.get('main') or []) if x.get('kw'))
        kws = [a['concept']] + list(CONCEPT_MERGE.get(a['concept'], []))
        hit_kw = [k for k in kws if k and (k in scope or k in main_txt)]
        verdict_txt = ('主营文本命中催化关键词（%s），是否真兑现交模型判' % '、'.join(hit_kw[:3])) if hit_kw \
            else '主营文本未见催化关键词（**不等于无受益，交模型判**）'
        lines.append('%s：龙头%s，主营要点%s；核验结论：%s' % (
            b(a['concept']), b(ld.get('name')), main_txt[:60] or '未披露', verdict_txt))
    if lines:
        for t in lines:
            L.append('- %s。' % t)
    # 模型对催化的定性
    cat = (mv or {}).get('catalyst') if isinstance(mv, dict) else None
    if isinstance(cat, list) and cat:
        for x in cat[:6]:
            if isinstance(x, dict) and x.get('sector'):
                L.append('- 模型核验（%s）：%s' % (x['sector'], x.get('verdict') or '未核实'))
    # 澄清类公告 → 削弱逻辑
    clari = [x for x in notices if any(k in (x.get('title') or '') for k in ('澄清', '不存在', '未涉及'))]
    if clari:
        L.append('- 澄清削弱：%s。' % '；'.join('%s（%s）' % (x['title'], x['time'][5:10]) for x in clari[:3]))
    L.append('口径：资金与题材不自动认定核心；主营核验取东财 F10 经营范围与主营业务要点，取不到写未核实。')
    L.append('')

    # ===== 八、趋势核心与新高 =====
    L.append('## 八、趋势核心与新高（11）')
    L.append('')
    nh = extra.get('new_high') or []
    if nh:
        newed = [r for r in nh if r.get('is_new')]
        L.append('候选样本：涨停池成交额前%d只中，%d只在今日收盘创52周新高。' % (len(nh), len(newed)))
        if newed:
            L.append('- 创新高：%s。' % '；'.join(
                '%s 收%.2f（52周高%.2f）' % (b(_name_of(analyses, r['code'])), r['close'], r['high52'])
                for r in newed[:8]))
        L.append('- 口径：候选样本，不写全市场家数；只作情绪参考，不进买点判断。')
    else:
        L.append('**未核实**：日K 未取到，无法判断52周新高（不推断）。')
    L.append('')

    # ===== 九、异常波动及监管 =====
    L.append('## 九、异常波动及监管（12）')
    L.append('')
    reg_hit = [x for x in (extra.get('notices') or [])
               if any(k in (x.get('title') or '') for k in ('风险提示', '异动', '异常', '立案', '问询', '监管', '处罚', '关注函'))]
    if reg_hit:
        L.append('- 公告原文（窗口内）：')
        for x in reg_hit[:6]:
            L.append('  - %s（%s）%s' % (b(x.get('title')), x.get('time'), x.get('link') or ''))
    elif notes and any(any(k in (n if isinstance(n, str) else str(n)) for k in ('风险提示', '异动', '异常', '立案')) for n in notes):
        L.append('- 相关公告（隔夜要点转述，未取到原文链接）：%s。' % '；'.join(
            (n if isinstance(n, str) else (n.get('text') or ''))[:60] for n in notes[:3]))
    else:
        L.append('- 异动公告、风险提示、立案调查：**未核实**（窗口内未取到原文，不代表没有）。')
    abn = extra.get('abnormal') or {}
    name_by_code = dict(extra.get('core_name_map') or {})
    for a in analyses:
        ld = a.get('leader') or {}
        if ld.get('code') and ld.get('name'):
            name_by_code.setdefault(str(ld['code']), ld['name'])
    abn_lines = []
    for code, r in abn.items():
        nm = name_by_code.get(code, code)
        if not isinstance(r, dict) or not r.get('ok'):
            abn_lines.append('%s 异动期未核实（%s）' % (b(nm), (r or {}).get('note') if isinstance(r, dict) else '取数失败'))
        elif r.get('hit'):
            w = r['window']
            abn_lines.append('%s 异动期 **%s～%s**（3日累计%+.2f%%，阈值%.0f%%）' % (
                b(nm), w['start'][5:], w['end'][5:], w['cum_pct'], w['threshold']))
        else:
            abn_lines.append('%s 近8个交易日无达阈值的三日累计异动' % b(nm))
    if abn_lines:
        L.append('- 异动期（自算口径）：%s。' % '；'.join(abn_lines[:8]))
    L.append('- 口径：公告以交易所与公司披露为准，异动期按日K连续3日累计涨幅自算（主板20%%/创业板科创板30%%）；数据冲突时以行情接口为准。')
    L.append('')

    # ===== 十、核心股票池 =====
    L.append('## 十、核心股票池（13）')
    L.append('')
    pool = (mv or {}).get('pool') if isinstance(mv, dict) else None
    if isinstance(pool, dict) and any(pool.get(k) for k in ('core', 'assist', 'trend', 'risk')):
        labels = {'core': '核心观察', 'assist': '助攻扩散', 'trend': '趋势新高', 'risk': '风险池'}
        for k in ('core', 'assist', 'trend', 'risk'):
            if pool.get(k):
                L.append('- %s：%s。' % (labels[k], '、'.join(b(x) if isinstance(x, str) else b(str(x)) for x in pool[k][:8])))
        L.append('')
    else:
        L.append('')
        core = [b((a.get('leader') or {}).get('name')) for a in analyses[:5] if (a.get('leader') or {}).get('name')]
        L.append('- 核心观察：%s。' % ('、'.join(core) if core else '未核实'))
        assist = []
        for a in analyses[:5]:
            low = a.get('low_assist') or []
            ow = (a.get('one_word') or {}).get('names') or []
            bits = []
            if low:
                bits.append('首板%s' % '、'.join(b(x.get('name')) for x in low[:4]))
            if ow:
                bits.append('一字%s' % '、'.join(b(x.get('name')) for x in ow[:4]))
            if bits:
                assist.append('%s：%s' % (b(a['concept']), '，'.join(bits)))
        L.append('- 助攻扩散：%s。' % ('；'.join(assist) if assist else '未核实'))
        newed = [r for r in (extra.get('new_high') or []) if r.get('is_new')]
        L.append('- 趋势新高：%s（只观察）。' % (
            '、'.join(b(_name_of(analyses, r['code'])) for r in newed[:6]) if newed else '未核实'))
        risk_pool = []
        for r in (extra.get('broken_high') or []):
            risk_pool.append('%s（断%d板）' % (b(r['name']), r['lbc']))
        for a in analyses[:5]:
            for x in (a.get('risk') or [])[:2]:
                risk_pool.append('%s（炸板风险）' % b(x.get('name')))
        L.append('- 风险/负反馈池：%s。次日竞价先看是否止跌。' % ('、'.join(risk_pool) if risk_pool else '未核实'))
        L.append('')

    # ===== 十一、午间判断验证 =====
    L.append('## 十一、午间判断验证')
    L.append('')
    noon = extra.get('noon') or {}
    if not noon.get('ok'):
        L.append('**未核实**：当日中午复盘文件不存在，无法结账（不编造）。')
    else:
        names = noon.get('names') or []
        out = extra.get('noon_outcome') or {}
        byname = {v.get('name'): v for v in out.values() if isinstance(v, dict)}
        lu_names = set(extra.get('lu_names') or [])
        ld_names = set(extra.get('ld_names') or [])
        n2c = extra.get('name2code') or {}
        concepts = [a['concept'] for a in analyses]
        L.append('中午待确认%d项，逐条结账（板块级项见第四章，本节只结个股）：' % len(names))
        shown_i = 0
        for n in names:
            if shown_i >= 8:
                L.append('- 其余%d项略（结论同上口径）。' % (len(names) - shown_i))
                break
            if n not in n2c:
                continue
            shown_i += 1
            if n in lu_names:
                res = '收盘仍在涨停池，待确认成立'
            elif n in ld_names:
                res = '收盘进跌停池，待确认失效'
            elif n in byname and byname[n].get('pct') is not None:
                res = '收盘%s，未涨停' % pct(byname[n]['pct'])
            else:
                res = '收盘结果**未核实**'
            L.append('- %s：%s。' % (b(n), res))
        L.append('- 口径：只说对错与结果，不改写中午原文。')
    L.append('')

    # ===== 十二、昨日竞价备选验证 =====
    L.append('## 十二、昨日竞价备选验证')
    L.append('')
    yd = extra.get('yday') or {}
    if not yd.get('ok'):
        L.append('**未核实**：未找到上一交易日竞价备选记录。')
    else:
        picks = yd.get('names') or []
        out = extra.get('yday_outcome') or {}
        byname = {v.get('name'): v for v in out.values() if isinstance(v, dict)}
        if not picks:
            if yd.get('none'):
                L.append('上一交易日**无备选**（竞价判定写着无符合条件的备选），本节无标的可验证。')
            else:
                L.append('上一交易日备选**未核实**（报告存在，但未解析到备选条目；不推断为无备选）。')
        else:
            for i, n in enumerate(picks[:3], 1):
                v = byname.get(n) or {}
                L.append('- 备选%d %s：今日%s。' % (i, b(n), pct(v.get('pct')) if v.get('pct') is not None else '**未核实**'))
            L.append('- 排序对错：按当日结果复盘，强势兑现的排序正确，未兑现的写明原因（板块联动/情绪压制/个股自身）。')
    L.append('')

    # ===== 十三、四条结论 =====
    vcon = (mv or {}).get('conclusions') or []
    if len(vcon) >= 4:
        L.append('## 十三、四条结论')
        L.append('')
        heads = ['一、情绪（道）', '二、主线（法）', '三、抢筹（术）', '四、助攻（器）']
        for h, t in zip(heads, vcon[:4]):
            for pre in ('情绪', '主线', '抢筹', '助攻'):
                if t.startswith(pre) and '：' in t[:14]:
                    t = t.split('：', 1)[1]
                    break
            L.append('**%s**：%s' % (h, t))
            L.append('')
    else:
        L.append('## 十三、四条结论')
        L.append('')
        L.append('一、情绪（道，%s）：涨停%d/炸板%d/跌停%d、封板率%s、空间板%s板，判定%s。%s。' % (
            '过' if emo_pass else '拦', tot['涨停'], tot['炸板'], tot['跌停'],
            ('%.1f%%' % (emo['封板率'] * 100)) if emo['封板率'] else '未核实', emo['空间板'], phase,
            '情绪支持参与' if emo_pass else '退潮期休息，不因指数单日修复认定复苏'))
        L.append('')
        if full:
            ml = '有完整可做主线：%s' % '、'.join(b(a['concept']) for a in full)
        elif quasi:
            ml = '无完整主线，最接近：%s（过2条）' % '、'.join(b(a['concept']) for a in quasi)
        else:
            ml = '无板块过主线两条，主线缺失'
        L.append('二、主线（法，%s）：%s。' % (ml_pass, ml))
        L.append('')
        L.append('三、抢筹（术，拦）：收盘不产生买点；明日竞价再判有无已核实天量龙头弱转强、末段上跳≥5个百分点且匹配量放大。')
        L.append('')
        L.append('四、助攻（器）：各板块一字助攻合计%d只；%s。' % (ow_sum, verdict))
        L.append('')

    # ===== 十四、明日观察名单与情景预案 =====
    vw = (mv or {}).get('watchlist') or []
    L.append('## 十四、明日观察名单与情景预案（14）')
    L.append('')
    if vw:
        for g in vw[:8]:
            L.append('**%s**（%s）' % (g.get('sector'), g.get('why') or '模型选取'))
            if g.get('leader'):
                L.append('- 龙头：%s' % g['leader'])
            if g.get('ladder'):
                L.append('- 梯队：%s' % g['ladder'])
            if g.get('assist'):
                L.append('- 助攻：%s' % g['assist'])
            if g.get('risk'):
                L.append('- 风险股：%s' % g['risk'])
            L.append('')
        sc = (mv or {}).get('scenarios') or {}
        L.append('情景预案：')
        for k, v in (('A', sc.get('A')), ('B', sc.get('B')), ('C', sc.get('C'))):
            if v:
                L.append('- 情景%s：%s' % (k, v))
        L.append('- 情景只定应对框架，不预判结论、不改仓位规则。')
        L.append('')
    else:
        L.append('## 十四、明日观察名单与情景预案（14）')
        L.append('')
        ranked = sorted(analyses, key=lambda a: (-a['passed'], -a['涨停家数'],
                                                 -(a.get('echelon_days') or 0)))
        shown = 0
        for a in ranked:
            if a['passed'] == 0 and a['one_word']['total'] == 0:
                continue
            if shown >= 7:
                break
            ow = a['one_word']
            ow_desc = ('一字助攻%d只（首%d/2板%d/3板%d）' % (
                ow['total'], ow['首板'], ow['2板'], ow['3板'])) if ow['total'] else '一字助攻0只'
            ld = a.get('leader') or {}
            st = ld.get('state') or {}
            L.append('%s（梯队第%d天，%s，主线三条过%d条）' % (
                b(a['concept']), a['echelon_days'], ow_desc, a['passed']))
            if ld:
                L.append('- 龙头：%s %s板，5日%s，竞价预期%s' % (
                    b(ld.get('name')), ld.get('lbc') or '未核实', pct(st.get('pct5')) if isinstance(st, dict) else '未核实',
                    '承接走强看弱转强' if (ld.get('lbc') or 1) >= 2 else '看能否加速封板'))
            tier = [x for x in (a.get('all_stocks') or [])
                    if x.get('name') != (ld or {}).get('name') and (x.get('lbc') or 1) >= 2]
            if tier:
                L.append('- 梯队股：%s' % '、'.join(
                    '%s（%s板）' % (b(x.get('name')), x.get('lbc') or 1) for x in tier[:5]))
            low = a.get('low_assist') or []
            if low:
                L.append('- 低位助攻：%s' % '、'.join(b(x.get('name')) for x in low[:5]))
            rk = a.get('risk') or []
            if rk:
                L.append('- 风险股：%s（炸板/接续风险）' % '、'.join(b(x.get('name')) for x in rk[:4]))
            L.append('')
        L.append('情景预案：')
        L.append('- 情景A共振修复：竞价指数同步高开、一字助攻≥3只、昨日断板高标不低开超过-3%，则按仓位上限执行。')
        L.append('- 情景B分化（基准）：只有个别板块延续、助攻1～2只，则降一档仓位、只做龙头弱转强。')
        L.append('- 情景C退潮扩散：断板高标继续大跌、炸板家数大于今日，则空仓观望，不做反抽。')
        L.append('- 情景只定应对框架，不预判结论、不改仓位规则。')
        L.append('')

    L.append('---')
    L.append('')
    L.append('*方法推演学习，不构成投资建议。*')
    return '\n'.join(L)
def main():
    ap = argparse.ArgumentParser(description='收盘复盘文字报告生成器（十四章）')
    ap.add_argument('--date', required=True, help='复盘日 YYYY-MM-DD')
    ap.add_argument('--no-email', action='store_true', help='只生成报告不发邮件')
    ap.add_argument('--out', help='输出路径（回测用，避免覆盖正式报告）')
    ap.add_argument('--facts-out', help='判据包输出路径')
    ap.add_argument('--verdict-json', help='模型收盘判定 JSON')
    args = ap.parse_args()
    fp = os.path.join(ANALYSIS_DIR, 'review_analysis_%s.json' % args.date)
    if not os.path.exists(fp):
        print('[错误] 未找到分析结果，请先运行 review_engine.py --date %s' % args.date)
        sys.exit(1)
    ana = json.load(open(fp, encoding='utf-8'))
    facts = build_facts(args.date, ana)
    facts_out = args.facts_out or os.path.join(ANALYSIS_DIR, 'review_facts_%s.json' % args.date)
    json.dump(facts, open(facts_out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('[判据包]', facts_out)
    verdict = None
    if args.verdict_json:
        verdict = json.load(open(args.verdict_json, encoding='utf-8'))
        print('[模型判定] 已注入', os.path.basename(args.verdict_json))
    report = build_report(args.date, ana, verdict)
    os.makedirs(REPORT_DIR, exist_ok=True)
    out = args.out or os.path.join(REPORT_DIR, '%s月%s日收盘复盘.md' % (
        args.date[5:7].lstrip('0'), args.date[8:10].lstrip('0')))
    open(out, 'w', encoding='utf-8').write(report)
    print('[报告生成]', out)
    print(report.split('\n')[1] if len(report.split('\n')) > 1 else report[:200])
    print('[章数]', report.count('\n## '))
    if not args.no_email:
        try:
            from common import mailer
            terms = ['准主线观察', '准主线', '降级保留观察', '超预期', '符合预期', '低于预期']
            for a in ana.get('analyses', []):
                terms.append(a.get('concept', ''))
                ld = a.get('leader') or {}
                if ld.get('name'):
                    terms.append(ld['name'])
                for x in (a.get('low_assist') or []) + (a.get('risk') or []) + (a.get('all_stocks') or []):
                    if x.get('name'):
                        terms.append(x['name'])
                for x in ((a.get('one_word') or {}).get('names') or []):
                    if x.get('name'):
                        terms.append(x['name'])
            mailer.send_report_email('%s月%s日收盘复盘' % (
                args.date[5:7].lstrip('0'), args.date[8:10].lstrip('0')), report, bold_terms=terms)
        except Exception as e:
            print('[邮件] 跳过:', e)


if __name__ == '__main__':
    main()
