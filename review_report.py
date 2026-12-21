# -*- coding: utf-8 -*-
"""
收盘复盘文字报告生成器 —— 严格按 2026-12-18 定版十四章格式

标题：X月X日收盘复盘
  开头结论 → 一、市场宽度与量能 → 二、高标池与量价 → 三、板块强弱及资金容量（热门前5）
  → 四、近7天概念复盘 → 五、综合证据 → 六、龙虎榜及资金结构 → 七、产业逻辑与催化
  → 八、趋势核心与新高 → 九、异常波动及监管 → 十、核心股票池 → 十一、午间判断验证
  → 十二、当日竞价备选验证 → 十三、四条结论 → 十四、明日观察名单与情景预案
  结尾：方法推演学习，不构成投资建议。

无表格、未核实项明说不编造、板块/个股加粗。
输入 review_engine.py 生成的 review_analysis_<date>.json。
"""
from common import sandbox
from common import baseline_guard

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import os
import re
import sys
import json
import argparse
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import datasource as ds
from common import signals
from common import intraday_ref as _iref
from common import model_gate
from common import ths_cross as cx
from review_engine import load_config, next_trade_day, prev_trade_day, CONCEPT_MERGE

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'reports'))
ANALYSIS_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))

IDX = {'上证指数': 'sh000001', '深证成指': 'sz399001', '创业板指': 'sz399006', '科创50': 'sh000688'}


def b(s):
    """Markdown 加粗。"""
    return '**%s**' % s if s else '**未核实**'


def pct(x, plus=True):
    if x is None:
        return '未核实'
    return ('%+.2f%%' % x) if plus else ('%.2f%%' % x)


def _sgn(x):
    return '未核实' if x is None else ('%+.2f' % x)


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


def amount_line(extra, date_str=''):
    # 定版复现用：JINGJIA_AMOUNT_PIN="sh元,sz元" 把成交额钉成固定值（冒烟验收跨时点对齐基线用）
    import os as _os
    _pin = _os.environ.get('JINGJIA_AMOUNT_PIN') or ''
    if _pin:
        try:
            _sh, _sz = [float(x) for x in _pin.split(',')[:2]]
            return ('沪深两市成交约**%.0f亿元**（上证%.0f亿＋深证%.0f亿，腾讯指数快照（qt.gtimg.cn，字段37成交额），'
                    '大盘指数口径非个股加总）；环比按用户要求不做。' % ((_sh + _sz) / 1e8, _sh / 1e8, _sz / 1e8))
        except Exception:
            pass
    amt = extra.get('amount') or {}
    if not amt.get('ok'):
        # 兜底（12-19）：历史日成交额走东财指数成交额，取到就写，取不到才写未核实；不写实时值顶替历史
        try:
            import sys as _s
            _s.path.insert(0, HERE)
            from common import datasource as _ds
            _a = _ds.index_amount(date_str)
            if _a and _a.get('total'):
                _t = float(_a['total'] or 0) / 1e8
                _sh = float(_a.get('sh') or 0) / 1e8
                _sz = float(_a.get('sz') or 0) / 1e8
                return ('沪深两市成交约**%.0f亿元**（上证%.0f亿＋深证%.0f亿，%s，大盘指数口径非个股加总）；'
                        '环比按用户要求不做。' % (_t, _sh, _sz, _a.get('source') or '指数成交额'))
        except Exception:
            pass
        amt = {}
        why = amt.get('note') or '指数成交额字段未取到'
        return ('沪深两市成交额**未核实**（%s；当日收盘跑时主源＝腾讯指数快照字段37，'
                '历史日因只存实时快照不回溯而写未核实）。' % why)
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


def _fbt_txt(v):
    """首封时间 92500 → 09:25:00；已是字符串就原样返回。"""
    if v in (None, ''):
        return None
    s_ = str(v)
    if ':' in s_:
        return s_
    s_ = s_.zfill(6)
    return '%s:%s:%s' % (s_[0:2], s_[2:4], s_[4:6])


def load_new_high_pool(date_str):
    """读当日百日新高池判据包（new_high_pool.py 产出）；没有就返回 None。"""
    fp = sandbox.redirect(os.path.join(HERE, 'data', 'prep', 'new_high_pool_%s.json' % date_str))
    if not os.path.exists(fp):
        return None
    try:
        d = json.load(open(fp, encoding='utf-8'))
        d['_path'] = fp
        return d
    except Exception:
        return None


def load_new_high_pool_facts(date_str):
    """报告阶段只需要池子这一段事实，避免整个判据包重算。"""
    return {'百日新高池': (load_new_high_pool(date_str) or {})}


def build_facts(date_str, ana):
    """收盘判据包：把十四章要用的证据压缩成结构化事实，定性/结论/选组交模型。"""
    emo = ana.get('emotion') or {}
    tot = ana.get('totals') or {}
    extra = ana.get('extra') or {}
    facts = ana.get('_facts') or load_new_high_pool_facts(date_str)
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
        '百日新高池': (load_new_high_pool(date_str) or {}),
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


GATE = None


def _write_scenarios(for_date, gate):
    """把模型定稿的情景 A/B/C 写回次日竞价预备文件，供竞价端对号（只写文本，不改预案）。"""
    if gate is None:
        return
    j = getattr(gate, 'judgments', {}) or {}
    sc = {}
    for _k in ('A', 'B', 'C'):
        _v = j.get('ch14_情景%s' % _k)
        if isinstance(_v, str) and _v.strip():
            sc[_k] = _v
    if not sc:
        return
    fp = os.path.join(ANALYSIS_DIR, 'next_auction_prep_%s.json' % for_date)
    if not os.path.exists(fp):
        return
    try:
        d = json.load(open(fp, encoding='utf-8'))
    except Exception:
        return
    d['scenarios'] = sc
    d['scenarios_source'] = '收盘复盘第十四章（模型按当日收盘数据推演）'
    json.dump(d, open(fp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('  [情景] A/B/C 已写回 %s' % os.path.basename(fp))


def _finish(L):
    """把占位符换成模型判定，返回报告全文（无判定则标"待模型判定"）。"""
    text = '\n'.join(L)
    if GATE is not None:
        text = GATE.fill(text)
    return text


def pool_index(date_str):
    """{code: 池内股} 与 池子概况，供一章/三章/八章/十四章互证。"""
    d = load_new_high_pool(date_str) or {}
    idx = {str(x.get('code')): x for x in (d.get('stocks') or [])}
    return d, idx


def build_report(date_str, ana, mv=None, verdict_path=None):
    global GATE
    GATE = model_gate.Gate('review', date_str)
    GATE.load(verdict_path) if verdict_path else GATE.load()
    d = ana['date']
    emo = ana['emotion']
    tot = ana['totals']
    analyses = ana['analyses']
    extra = ana.get('extra') or {}
    br = ana.get('breadth') or {}
    facts = load_new_high_pool_facts(date_str)
    for_date = next_trade_day(date_str)
    dt = datetime.datetime.strptime(date_str, '%Y-%m-%d')
    title_day = '%d月%d日' % (dt.month, dt.day)
    _ev = {'date': date_str, '情绪阶段': emo['phase'], '空间板': emo['空间板'],
           '涨停': tot['涨停'], '炸板': tot['炸板'], '跌停': tot['跌停'],
           '封板率': emo['封板率']}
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
    _ev['结论仓位'] = verdict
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
    _scope = br.get('index_scope') or {}
    if br.get('ok') and _scope:
        # 指数家数口径（上证+深证，不含北交所）优先；涨跌分布（含北交所）作对照
        L.append('上涨**%d**家、下跌**%d**家、平盘**%d**家（合计%d只，**东财指数家数口径：上证＋深证，不含北交所**）；'
                 '**上涨占比%.1f%%**，情绪面板：**%s**（%s）。' % (
                     _scope['up'], _scope['down'], _scope['flat'], _scope['total'],
                     _scope['up_ratio'], br.get('tone'), br.get('tone_note')))
        L.append('对照（东财涨跌分布接口，**含北交所**）：涨%d/跌%d/平%d，合计%d只；差%d只即北交所家数。'
                 '两套口径都保留，判断情绪一律看上面那套指数口径。' % (
                     br['up'], br['down'], br['flat'], br['total'],
                     br['total'] - _scope['total']))
        L.append('口径来源：%s；%s' % (_scope.get('source') or '未核实', _scope.get('note') or ''))
    elif br.get('ok'):
        _src = '东财指数涨跌平家数字段（上证/深证分市场）' if br.get('by_market') else '东财涨跌分布接口（两市合计）'
        L.append('上涨**%d**家、下跌**%d**家、平盘**%d**家（全市场%d只，%s）；**上涨占比%.1f%%**，'
                 '情绪面板：**%s**（%s）。' % (
                     br['up'], br['down'], br['flat'], br['total'], _src,
                     br['up_ratio'], br.get('tone'), br.get('tone_note')))
        if br.get('by_market'):
            _bm = '；'.join('%s 涨%d/跌%d/平%d' % (k, v['up'], v['down'], v['flat'])
                           for k, v in br['by_market'].items())
            L.append('分市场：%s。' % _bm)
        else:
            L.append('分市场（上证/深证各自家数）：**未核实**——该口径要靠东财指数家数字段（push2），'
                     '本机 push2 全部节点 503，本次用东财涨跌分布接口给两市合计。')
        if br.get('up5') is not None:
            L.append('涨超5%%共%d只（其中涨超9%%含涨停%d只）、跌超5%%共%d只（其中跌超9%%含跌停%d只）；'
                     '涨跌分布档：涨停档%d、跌停档%d。' % (
                         br['up5'], br['up9'], br['down5'], br['down9'],
                         br.get('limit_up_in_breadth') or 0, br.get('limit_down_in_breadth') or 0))
    else:
        L.append('上涨/下跌/平盘家数**未核实**（%s）。' % (br.get('note') or '东财口径入口不可达'))
    L.append(amount_line(extra, date_str))
    if br.get('ok') and br.get('limit_up_in_breadth') is not None:
        _lu_n = (extra.get('first_board') or {}).get('total')
        _cmp = ''
        if _lu_n is not None:
            _cmp = '，与东财三池涨停%d只%s' % (_lu_n, '一致' if int(_lu_n) == int(br['limit_up_in_breadth']) else '**不一致，标冲突**')
        L.append('互证一：东财涨跌分布档11（涨停）%d只、档-11（跌停）%d只%s。' % (
            br['limit_up_in_breadth'], br.get('limit_down_in_breadth') or 0, _cmp))
    fb = extra.get('first_board') or {}
    if fb.get('ratio') is not None:
        L.append('首板占比%.1f%%（首板%d只 / 涨停%d只）。' % (fb['ratio'], fb['first'], fb['total']))
    L.append('口径（数据源用途对照表 2026-12-19）：宽度取东财自家统计的涨跌平家数——一级为东财指数涨跌平家数字段'
             '（上证/深证分市场），二级为东财涨跌分布接口（两市合计、可回补历史日，档11＝涨停、档-11＝跌停）；'
             '都取不到写未核实，**不拿新浪/腾讯逐只行情自算顶替**。'
             '上涨占比＝上涨÷（上涨＋下跌＋平盘），仅作情绪冷热刻度，不参与买卖判定。')
    L.append('')

    _nhp, _pidx = pool_index(date_str)
    if _nhp.get('stocks'):
        _added = len(_nhp.get('added_today') or [])
        _kick = len(_nhp.get('kicked_today') or [])
        _tight = sum(1 for x in (_nhp.get('stocks') or []) if (x.get('drawdown_pct') or 99) <= 3)
        L.append('- 百日新高池（趋势情绪指标）：池内 **%d** 只，今日新增 **%d**、踢出 **%d**；'
                 '贴近新高（回撤≤3%%）%d 只。' % (_nhp.get('total') or 0, _added, _kick, _tight))
        L.append('- 互证：%s' % ('新增>踢出说明趋势资金仍在扩张，与涨停家数%s；'
                              '新增>0 但涨停家数收缩＝趋势资金与短线资金背离，说明钱在换方向而不是离场。'
                              % ('同向' if _added else '收缩')
                              if _added else '今日无新增，趋势端停滞；与涨停/跌停结构对照看是整体退潮还是短线退潮。'))
        L.append('')

    # 三池互校（同花顺只做互校，不改东财主口径）
    _ths = ana.get('ths') or {}
    if _ths.get('ok'):
        _cmp = []
        for _lbl, _e, _t in (('涨停', tot.get('涨停'), _ths.get('up_cnt')),
                             ('炸板', tot.get('炸板'), _ths.get('br_cnt')),
                             ('跌停', tot.get('跌停'), _ths.get('dn_cnt'))):
            if _e is None or _t is None:
                _cmp.append('%s 未核实' % _lbl)
            else:
                _cmp.append('%s 东财%s/同花顺%s%s' % (_lbl, _e, _t, '（一致）' if int(_e) == int(_t) else '（**不一致**）'))
        L.append('- 三池互校（同花顺 vs 东财，口径冲突不改主口径）：%s。' % '；'.join(_cmp))
        if _ths.get('conflicts'):
            L.append('- 互校冲突：%s。' % '；'.join(_ths['conflicts']))
        if _ths.get('notes'):
            L.append('- 互校说明：%s。' % '；'.join(_ths['notes']))
        L.append('')

    L.append(GATE.ask('ch1_宽度量能解读', '第一章 市场宽度与量能',
        '这段宽度与量能说明什么：增量还是缩量、分化还是普涨、与涨停/跌停结构是否背离',
        evidence=dict(_ev, 宽度=(br if br.get('ok') else '未核实'), 成交额=extra.get('amount'),
                      首板占比=(extra.get('first_board') or {}).get('ratio')),
        hint='只解读结构与背离，不给买卖建议；数据未核实就直说口径受限'))
    L.append('')

    # ===== 二、高标池与量价 =====
    L.append('## 二、高标池与量价（03）')
    L.append('')
    hp = extra.get('high_pool') or []
    # 天量质量与昨日一字：从各主线观察单的 prior_state 里取（review_engine 已算好，缺失不编造）
    tq_map = {}
    try:
        _prep_fp = os.path.join(os.path.dirname(ANALYSIS_DIR), 'prep',
                                'next_auction_prep_%s.json' % for_date)
        _prep = json.load(open(_prep_fp, encoding='utf-8'))
        for _g in (_prep.get('groups') or []):
            for _s in (_g.get('stocks') or []):
                if _s.get('name'):
                    _ps = _s.get('prior_state')
                    # 兼容两种 prep 写法：本引擎写 dict；对端/外部包写文本，文本转 {'摘要': ...}
                    tq_map[_s['name']] = _ps if isinstance(_ps, dict) else ({'摘要': _ps} if _ps else {})
    except Exception:
        tq_map = {}
    # 引擎算好的个股事实优先（换手/平台高/5日涨幅），不依赖 prep 文件是否为本轮新写
    for _n, _v in (extra.get('stock_facts') or {}).items():
        if _n and _v:
            tq_map[_n] = dict(_v, **{k: v for k, v in (tq_map.get(_n) or {}).items() if v is not None})
    if hp:
        for r in hp:
            if r['lbc'] < 2:
                continue
            bits = ['%s（%s）' % (b(r['name']), r.get('hybk') or '行业未核实')]
            bits.append('首封%s' % (_fbt_txt(r.get('fbt')) or '未核实'))
            bits.append('炸板%s次' % (r.get('open_times') if r.get('open_times') is not None else '未核实'))
            if r.get('seal'):
                bits.append('封单%s' % cx.fmt_money(r['seal']))
            _tv_ps = tq_map.get(r['name']) or {}
            _tv = _tv_ps.get('换手率') if _tv_ps.get('换手率') is not None else r.get('turnover')
            _tv_src = _tv_ps.get('换手来源') if _tv_ps.get('换手率') is not None else '东财涨停池'
            if _tv is not None:
                bits.append('换手%.1f%%（%s）' % (float(_tv), _tv_src or '来源未核实'))
            _ps = tq_map.get(r['name']) or {}
            if _ps.get('平台高点'):
                bits.append('平台高点%s（距%s%%）' % (_ps['平台高点'], _ps.get('距平台高%')))
            if _ps.get('天量'):
                bits.append('%s（量比5日%s%s）' % (
                    _ps.get('天量评级') or '天量·质量未核实', _ps.get('量比5日') or '未核实',
                    '，倍天量' if _ps.get('倍天量') else ''))
            if _ps.get('昨日一字'):
                _dl, _dlnote = signals.diliang_flag(_ps.get('量比5日'), prior_one_word=True)
                bits.append('昨日一字' + ('（%s）' % _dlnote if _dl else ''))
            L.append('- %d板：%s。' % (r['lbc'], '，'.join(bits)))
        first_b = [r for r in hp if r['lbc'] == 1][:2]
        if first_b:
            L.append('- 首板最高封单：%s。' % '、'.join(
                '%s（%s）' % (b(r['name']), cx.fmt_money(r.get('seal'))) for r in first_b))
    else:
        L.append('- 高标池**未核实**（涨停池未取到）。')
    if hp and tq_map:
        L.append('- 天量评级口径：换手≥20%为优质天量，8%~20%为一般天量，<8%为天量打折（死筹未出，多头利剑）；'
                 '换手取不到标“未核实”，不按0计。')
    broken = extra.get('broken_high') or []
    if broken:
        L.append('- 断板高标：%s。' % '；'.join(
            '%s（近7日曾%d板，最后涨停日%s）' % (b(r['name']), r['lbc'], r['last_day'][5:]) for r in broken))
    else:
        L.append('- 断板高标：近7个交易日内无≥3板高标断板。')
    L.append('- 判断：空间高度%d板，%s。高度上移不等于买点。' % (
        emo['空间板'], '高度仍在扩张但需龙头封板质量确认' if emo['空间板'] and emo['空间板'] >= 3 else '高度偏低，情绪未确立'))
    L.append('')

    # 分时反转核查（东财分时优先→腾讯→新浪；收盘全天口径）
    trends = extra.get('trends') or []
    if trends:
        ok = [x for x in trends if (x.get('trend') or {}).get('source') != '未核实']
        L.append('')
        L.append('- 分时反转核查（%d 只反转候选，取到 %d 只；源：%s）：' % (
            len(trends), len(ok), (ok[0]['trend']['source'] if ok else '未核实')))
        for x in sorted(ok, key=lambda y: -(y['trend'].get('振幅%') or 0))[:8]:
            t = x['trend']
            L.append('  · %s（%s）：振幅%.2f%%，最低%.2f@%s，均价%s，收盘在均价上方占比%s%%' % (
                b(x.get('name')), x.get('hybk') or '行业未核实', t.get('振幅%') or 0,
                t.get('最低') or 0, t.get('低点时间') or '未核实',
                t.get('均价') if t.get('均价') is not None else '未核实',
                t.get('收盘价在均价上方占比%') if t.get('收盘价在均价上方占比%') is not None else '未核实'))
        L.append('  · 口径：只核反转候选（炸板过或首封≠末封），全天未开板的不取分时；均价为成交量加权均价线，'
                 '“站上均价占比”低说明拉高后无承接、多数时间在水下。')
    elif extra.get('trends') is not None:
        L.append('- 分时反转核查：当日无反转候选（无炸板/开板股）。')
    L.append('')

    L.append(GATE.ask('ch2_高标质量', '第二章 高标池与量价',
        '高标梯队质量如何：空间高度、封板质量、天量质量（优质/打折/一字地量）分布、谁最可能接棒、谁已是风险',
        evidence=dict(_ev, 高标=[{'name': r.get('name'), 'lbc': r.get('lbc'), '首封': r.get('fbt'),
                                '炸板': r.get('open_times'), '换手': r.get('turnover')}
                               for r in (extra.get('high_pool') or [])][:8],
                      断板高标=[r.get('name') for r in (extra.get('broken_high') or [])][:6]),
        hint='天量评级与一字地量已由脚本算好，你只判质量与风险，不重算数字'))

    # ===== 三、板块强弱及资金容量（热门前5） =====
    L.append('## 三、板块强弱及资金容量（04，热门前5）')
    L.append('')
    bamt = extra.get('board_amount') or {}
    # 板块资金流（东财板块列表接口，board_fund_flow.py 收盘后落盘；取不到就是未核实）
    _flow_idx, _flow_ind, _flow_ok, _flow_note = {}, {}, False, ''
    try:
        _ffp = os.path.join(os.path.dirname(ANALYSIS_DIR), 'prep', 'board_flow_%s.json' % date_str)
        _fd = json.load(open(_ffp, encoding='utf-8'))
        for _k in ('industry', 'concept'):
            _blk = _fd.get(_k) or {}
            if _blk.get('ok'):
                _flow_ok = True
            for _r in (_blk.get('rows') or []):
                if _k == 'industry':
                    _flow_ind.setdefault(_r.get('name'), _r)
                _flow_idx.setdefault(_r.get('name'), _r)
        if not _flow_ok:
            _flow_note = ((_fd.get('concept') or {}).get('note')
                          or (_fd.get('industry') or {}).get('note') or '接口不可达')
    except Exception:
        _flow_note = '未运行 board_fund_flow.py'
    for i, a in enumerate(analyses[:5], 1):
        ow = a['one_word']
        ow_desc = ('一字助攻%d只（首%d/2板%d/3板%d）' % (
            ow['total'], ow['首板'], ow['2板'], ow['3板'])) if ow['total'] else '一字助攻0只'
        ld = a.get('leader') or {}
        _codes = [str(x.get('code')) for x in (a.get('all_stocks') or [])]
        _inpool = [_pidx[c] for c in _codes if c in _pidx]
        _pool_txt = ('池内%d只（%s）' % (len(_inpool), '、'.join(
            '%s回撤%.1f%%' % (x['name'], x.get('drawdown_pct') or 0) for x in _inpool[:4]))
            if _inpool else '池内0只')
        _amt = sum(float(x.get('amount') or 0) for x in (a.get('all_stocks') or []))
        _amt_txt = ('组内涨停股成交额%s' % _yi(_amt)) if _amt else '组内成交额未核实'
        L.append('%d、%s：涨停%d只，%s；龙头%s（%s板），梯队第%d天；%s；%s。' % (
            i, b(a['concept']), a['涨停家数'], ow_desc,
            b(ld.get('name')) if ld else b('未核实'), ld.get('lbc') or '未核实',
            a['echelon_days'], _pool_txt, _amt_txt))
        # 资金流互证：优先用组名对应的东财概念/行业板块行，取不到写未核实
        _names = list((a.get('em_concept_market') or {}).keys())[:3] or [a['concept']]
        # 组内行业众数（东财 hybk 为 4 字简称，按前缀对上东财行业板块名），行业口径才有 5/10 日历史
        _ind_hint = ''
        _hc = {}
        for _s in (a.get('all_stocks') or []):
            _hy = (_s.get('hybk') or '').strip()
            if _hy:
                _hc[_hy] = _hc.get(_hy, 0) + 1
        # 1) 组名里的词先对上东财行业名（如「华为算力/通信」→「通信设备」），最贴合板块归属
        _hy0 = ''
        _ldn = (a.get('leader') or {}).get('name')
        for _s in (a.get('all_stocks') or []):
            if _ldn and _s.get('name') == _ldn and (_s.get('hybk') or '').strip():
                _hy0 = _s['hybk'].strip()          # 龙头行业最能代表组归属
                break
        if not _hy0 and _hc:
            _hy0 = max(_hc, key=_hc.get)
        for _w in re.split(r'[/、·+\s]+', a['concept'] or ''):
            if len(_w) < 2:
                continue
            _cands = [_nm for _nm in _flow_ind if (_w in _nm or _nm in _w)]
            if _cands:
                # 多个行业都能对上时，选与组内涨停股行业众数一致的那个（如「通信」→ 组内多为通信设备）
                _best = [c for c in _cands
                         if _hy0 and (c.startswith(_hy0) or _hy0.startswith(c))]
                _ind_hint = _best[0] if _best else _cands[0]
                break
        # 2) 组名对不上，再用组内涨停股的东财行业众数
        if not _ind_hint and _hc:
            for _nm in _flow_ind:
                if _nm.startswith(_hy0) or _hy0.startswith(_nm):
                    _ind_hint = _nm
                    break
        _row, _hit = None, ''
        for _nm in ([_ind_hint] if _ind_hint else []) + _names:
            if _nm in _flow_idx:
                _row, _hit = _flow_idx[_nm], _nm
                break
        if _row:
            # 5日/10日主力净额（脚本按最近10个交易日逐日回补累加）
            _f5 = ((extra.get('flow510') or {}).get('concept') or {}).get(_hit) or \
                  ((extra.get('flow510') or {}).get('industry') or {}).get(_hit) or {}
            if _f5:
                _row = dict(_row)
                _row['main_net5_yi'] = _f5.get('net5')
                _row['main_net10_yi'] = _f5.get('net10')

            def _n(v, unit='亿'):
                return ('%s%s' % (v, unit)) if v is not None else '未核实'

            def _p(v):
                return ('%.2f%%' % float(v)) if v is not None else '未核实'

            _ud = ('涨跌%s/%s家' % (_row.get('up'), _row.get('down'))
                   if (_row.get('up') is not None or _row.get('down') is not None)
                   else '涨跌幅%s（家数未核实）' % _p(_row.get('pct')))
            _d5u, _d10u = _row.get('days_used5') or 0, _row.get('days_used10') or 0
            if _row.get('main_net5_yi') is not None and _d5u >= 2:
                _510note = '脚本按最近%d/%d个交易日逐日回补累加；累计净占比无成交额可累，不给' % (_d5u, _d10u)
            else:
                _510note = (_row.get('note5')
                            or '东财概念资金流只提供当日档，5/10日累计不可回补；累计净占比无成交额可累，不给')
            L.append('   资金流互证（东财板块列表·%s）：主力净额%s、净占比%s；5日累计%s、10日累计%s'
                     '（%s）；'
                     '超大单%s/大单%s/中单%s/小单%s；%s、领涨%s。'
                     % (b(_hit), _n(_row.get('main_net_yi')), _p(_row.get('main_pct')),
                        _n(_row.get('main_net5_yi')), _n(_row.get('main_net10_yi')), _510note,
                        _n(_row.get('xl_net_yi')), _n(_row.get('lg_net_yi')),
                        _n(_row.get('md_net_yi')), _n(_row.get('sm_net_yi')),
                        _ud, b(_row.get('leader') or '未核实')))
        else:
            L.append('   资金流互证：**未核实**（%s）。不编数据；板块真假只靠涨停梯队与一字助攻，'
                     '资金流缺位不得当反证。' % (_flow_note or '该组无对应东财板块行'))
        # 板块容量（成分股加总：成交额/流通市值/家数/涨跌家数）
        _cap = (extra.get('board_cap') or {}).get(_hit) if _hit else None
        if not _cap:
            for _nm in _names:
                if (extra.get('board_cap') or {}).get(_nm):
                    _cap = extra['board_cap'][_nm]
                    break
        if _cap and _cap.get('members'):
            L.append('   板块容量（%s）：成分%d只，成交%s、流通市值%s，涨%d/跌%d家。' % (
                _cap.get('source') or '成分股加总', _cap['members'],
                ('%.2f亿' % _cap['amount_yi']) if _cap.get('amount_yi') is not None else '未核实',
                ('%.2f亿' % _cap['nmc_yi']) if _cap.get('nmc_yi') is not None else '未核实',
                _cap.get('up') or 0, _cap.get('down') or 0))
        else:
            L.append('   板块容量：**未核实**（成分表或行情未取到）。')
        # 东财概念参考（口径统一说明用）：组名是人工合并名，这里给出它实际对应的东财概念
        _ed = a.get('em_concept_dist') or {}
        _em = a.get('em_concept_market') or {}
        if _ed:
            _line = '   东财概念参考：组内题材前3＝%s' % '、'.join(
                '%s%d只' % (k, v) for k, v in list(_ed.items())[:3])
            if _em:
                _line += '；组名对应东财概念全市场涨停＝%s（一只股可多属，重叠不加总）' % '、'.join(
                    '%s%d只' % (k, v) for k, v in list(_em.items())[:3])
            L.append(_line)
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
    L.append('口径：概念一只股只归一个、重叠不相加；成交额先给"组内涨停股成交额合计"（可得、可核），'
             '板块全量成交额与主力净额取东财板块列表接口、取不到写未核实；主力＝东财定义（超大单＋大单），'
             '非交易所官方数据，只互证板块真假，不改买点与仓位。')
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

    # 概念标签口径（2026-12-21 起）：行业口径之外补一层个股概念标签，名单外涨停标概念（鹿山案）。
    # 日期闸门：2026-12-21 之前的复盘一律不渲染，保 12-18 定版 md5 逐字节一致。
    _ct = (extra.get('concept_tags') or {}) if date_str >= '2026-12-21' else {}
    _cb_ev = {}
    if _ct and _ct.get('概念聚合'):
        try:
            import concept_boards as _cbr
            for _ln in _cbr.render_lines(_ct, 8):
                L.append(_ln)
        except Exception as _e:
            L.append('概念口径渲染失败：%s' % _e)
        _cb_ev = {'概念标签口径': (_ct.get('概念聚合') or [])[:10],
                  '观察单外涨停补概念': (_ct.get('名单外涨停（概念补标）') or [])[:8],
                  '概念板块度量': {k: v for k, v in (_ct.get('概念板块度量') or {}).items()
                               if not str(k).startswith('_')}}
        _rows_ct = _ct.get('概念聚合') or []
        _big = [r for r in _rows_ct if r['涨停家数'] >= 3 and r['名单内'] == 0][:5]
        if _big:
            L.append('概念标签口径下的**观察单外整片**（涨停≥3 且名单内 0 只）：%s——'
                     '行业口径看不到，是否纳入观察名单新组由第三章判定，脚本不结论。'
                     % '、'.join('%s%d只' % (r['概念'], r['涨停家数']) for r in _big))
    elif date_str >= '2026-12-21':
        L.append('概念标签口径：**未核实**（%s）。行业口径与概念口径不可互替，缺就写缺。'
                 % (_ct.get('note') or '东财概念标签未取到'))
        L.append('')
    L.append(GATE.ask('ch3_板块强弱', '第三章 板块强弱及资金容量',
        '热门前5谁在加强、谁在退、资金容量能否承接；哪条最可能成为主线、哪条只是主流',
        evidence=dict(_ev, **_cb_ev, 前5=[{'概念': a['concept'], '涨停': a['涨停家数'], '梯队天': a['echelon_days'],
                               '一字助攻': (a['one_word'] or {}).get('total'), '主线三条过': a['passed'],
                               '池内只数': sum(1 for x in (a.get('all_stocks') or [])
                                            if str(x.get('code')) in _pidx),
                               '池内明细': [{'name': x['name'], 'drawdown': x.get('drawdown_pct')}
                                       for x in (_pidx[c] for c in
                                                 [str(y.get('code')) for y in (a.get('all_stocks') or [])]
                                                 if c in _pidx)][:5]}
                              for a in analyses[:5]]),
        hint='主线要按七板/翻倍口径判，不要以涨停家数论英雄；主流只做短线'))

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

    L.append(GATE.ask('ch4_生命周期', '第四章 近7天概念复盘',
        '逐板块给生命周期阶段（启动/发酵/高潮/退潮）与该阶段对应的操作纪律',
        evidence=dict(_ev, 板块=[{'概念': a['concept'], '阶段(脚本)': lifecycle(a),
                                '梯队天': a['echelon_days'], '家数序列': a.get('daily')} for a in analyses[:6]]),
        hint='阶段判断可修正脚本四分法，但要说明依据（家数序列/一字/空间）'))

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
            _sc = br.get('index_scope') or {}
            _u = _sc.get('up', br['up']); _d = _sc.get('down', br['down'])
            sup.append('上涨%d家对下跌%d家（%s，%s）' % (
                _u, _d, '多方占优' if _u > _d else '空方占优',
                '东财指数家数口径' if _sc else '东财涨跌分布口径'))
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

    L.append(GATE.ask('ch5_证据判定', '第五章 综合证据',
        '把支持与反证归纳成一句判断：当前情绪阶段是否成立，明日该加、该守还是该退',
        evidence=dict(_ev, 宽度=(br if br.get('ok') else '未核实')),
        hint='结论要能被下一章的四条结论直接引用；不得改变脚本算出的过/拦'))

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

    L.append(GATE.ask('ch6_龙虎榜解读', '第六章 龙虎榜及资金结构',
        '榜单资金结构说明什么：机构与游资谁在买、集中在哪条线、是否与主线一致',
        evidence=dict(_ev, 全席位条数=(extra.get('lhb_stat') or {}).get('全席位条目') or len(extra.get('lhb') or []),
                      机构条数=(extra.get('lhb_stat') or {}).get('机构条目') or len(extra.get('lhb_org') or []),
                      全席位只数=len(extra.get('lhb') or []), 机构只数=len(extra.get('lhb_org') or []),
                      榜单=[{'name': r.get('name'), '净买': r.get('net')} for r in (extra.get('lhb') or [])][:5]),
        hint='17:00 前取不到榜就写未核实，禁止用推测补；样本非全市场'))

    # ===== 七、产业逻辑与催化 =====
    L.append('## 七、产业逻辑与催化（10）')
    L.append('')
    notices = extra.get('notices') or []
    mains = extra.get('main_biz') or {}
    notes = []
    try:
        pth = sandbox.redirect(os.path.join(HERE, 'data', 'prep', 'next_auction_prep_%s.json' % date_str))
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

    L.append(GATE.ask('ch7_催化纯度', '第七章 产业逻辑与催化',
        '逐主线给逻辑纯度：催化是硬逻辑还是情绪变量，主营是否真兑现，澄清公告是否削弱',
        evidence=dict(_ev, 催化条数=len(notes), 主营已核=list((mains or {}).keys())[:6]),
        hint='没核到主营就写未核实，不得凭题材名推断受益'))

    # ===== 八、趋势核心与新高 =====
    L.append('## 八、趋势核心与新高（11）')
    L.append('')
    nhp = facts.get('百日新高池') or {}
    watch_codes, watch_names = set(), {}
    for g in (facts.get('板块') or []):
        for st in (g.get('梯队股') or []):
            pass
    for r in (extra.get('new_high') or []):
        watch_codes.add(str(r.get('code')))
    pool_stocks = nhp.get('stocks') or []
    if pool_stocks:
        ind_dist = nhp.get('industry_dist') or {}
        L.append('池子口径：破前 100 日高点进池、回撤 >10%% 踢出（自定口径），共 **%d** 只，'
                 '今日新增 **%d** 只，今日踢出 **%d** 只。'
                 % (nhp.get('total') or len(pool_stocks),
                    len(nhp.get('added_today') or []), len(nhp.get('kicked_today') or [])))
        fs = nhp.get('filter_stats') or {}
        if fs:
            miss = {k: v for k, v in fs.items() if k != 'ok'}
            L.append('- 筛取明细：候选 %d 只 → 命中 %d；未命中 %s（上市不足=K线不足105根，不硬算）。'
                     % (sum(fs.values()), len(pool_stocks),
                        '、'.join('%s %d' % (k, v) for k, v in sorted(miss.items(), key=lambda x: -x[1])) or '无'))
        L.append('- 行业分布前 10：%s。' % '、'.join(
            '%s%d只' % (k, v) for k, v in sorted(ind_dist.items(), key=lambda kv: -kv[1])[:10]))
        try:
            from new_high_pool import theme_dist as _td
            _themes = _td(pool_stocks, top=12, as_of=date_str)
        except Exception:
            _themes = []
        if _themes:
            L.append('- 题材分布前 12（东财概念板块，已剔指数成分/交易机制类标签）：%s。'
                     % '、'.join('%s%d只' % (k, v) for k, v in _themes))
            _top = {k for k, _ in _themes[:8]}
            # 涨停股本身不带 concepts 字段，实时向东财补概念，再与池内题材求交（失败就写未核实，不硬凑）
            _zt_codes = []
            for a0 in (ana.get('analyses') or [])[:7]:
                for x0 in (a0.get('all_stocks') or []):
                    c0 = re.sub(r'\D', '', str(x0.get('code') or ''))
                    if len(c0) == 6:
                        _zt_codes.append((c0, x0.get('name')))
            _zt_con = {}
            try:
                from common import datasource as _ds
                # 概念缓存是跨运行共享的参考数据（不随 dry-run 沙箱重定向），
                # 否则沙箱里缓存缺失会实时拉今日概念，污染 12-18 定版复现。
                _cache_fp = os.path.join(HERE, 'data', 'cache', 'concepts_%s.json' % date_str)
                if os.path.exists(_cache_fp):
                    _zt_con = json.load(open(_cache_fp, encoding='utf-8'))
                else:
                    _zt_con = {c: v for c, v in _ds.em_stock_concepts(
                        [c for c, _ in _zt_codes]).items()}
                    os.makedirs(os.path.dirname(_cache_fp), exist_ok=True)
                    json.dump(_zt_con, open(_cache_fp, 'w', encoding='utf-8'), ensure_ascii=False)
            except Exception:
                _zt_con = {}
            _hit_t = []
            for c0, n0 in _zt_codes:
                cs = set(_zt_con.get(c0) or [])
                hit = cs & _top
                if hit:
                    _hit_t.append('%s（%s）' % (n0, '/'.join(sorted(hit))))
            if not _zt_con:
                L.append('- 题材互证：涨停股概念未取到（东财概念接口失败），本项写未核实，不硬凑。')
            if _hit_t:
                L.append('- 题材互证：前 8 大池内题材与今日涨停股相交 %d 只——%s。'
                         % (len(_hit_t), '；'.join(_hit_t[:8])))
            else:
                L.append('- 题材互证：前 8 大池内题材与今日涨停股**零相交**，趋势钱与短线题材钱不在同一批概念上。')
        added = [s2 for s2 in pool_stocks if s2.get('entry_date') == nhp.get('updated_date')]
        if added:
            L.append('- 今日新增（%d 只）：%s。' % (len(added), '；'.join(
                '%s %s（%s｜%s，收%.2f，回撤%.1f%%）' % (b(x['name']), x['code'], x.get('industry') or '未核实',
                                                    (x.get('concepts') or '未核实').split(',')[0],
                                                    x.get('close') or 0, x.get('drawdown_pct') or 0)
                for x in added[:10])))
        inter = [x for x in pool_stocks if x['code'] in watch_codes]
        if inter:
            L.append('- 与涨停池/观察单交集（%d 只）：%s。' % (len(inter), '、'.join(
                '%s（回撤%.1f%%）' % (b(x['name']), x.get('drawdown_pct') or 0) for x in inter[:10])))
        else:
            L.append('- 与涨停池/观察单交集：**0 只**（新高股与今日涨停不是同一批资金，互证不成立）。')
        tight = [x for x in pool_stocks if (x.get('drawdown_pct') or 99) <= 3]
        L.append('- 贴近新高（回撤≤3%%）：%d 只；回撤 3%%~10%%：%d 只。'
                 % (len(tight), sum(1 for x in pool_stocks if 3 < (x.get('drawdown_pct') or 99) <= 10)))
        L.append('- 纪律：池子只作趋势核心观察，不进买点判断；退潮期新高股最容易成为最后一棒。')
    else:
        L.append('**百日新高池未建立**（%s 不存在）：先跑 `python3 new_high_pool.py --init --date %s`，'
                 '不拿涨停池前15只的52周新高低替他算。' % (nhp.get('_path') or 'data/prep/new_high_pool_<date>.json', date_str))
    L.append('')

    L.append(GATE.ask('ch8_新高互证', '第八章 趋势核心与新高',
        '百日新高池与观察单/涨停池是否互证：新高集中在哪些行业、能否成为趋势核心或下一主线、'
        '哪几只最可能变成最后一棒',
        evidence=dict(_ev,
                      池子家数=nhp.get('total'),
                      今日新增=len(nhp.get('added_today') or []),
                      今日踢出=len(nhp.get('kicked_today') or []),
                      行业分布=nhp.get('industry_dist'),
                      题材分布=nhp.get('theme_dist'),
                      今日新增题材=[{'name': x['name'], 'concepts': x.get('concepts')}
                                for x in pool_stocks
                                if x.get('entry_date') == nhp.get('updated_date')][:12],
                      池内贴近新高=[{'name': x['name'], 'industry': x.get('industry'),
                                'concepts': (x.get('concepts') or '')[:60],
                                'drawdown': x.get('drawdown_pct')}
                              for x in sorted(pool_stocks, key=lambda y: y.get('drawdown_pct') or 99)][:10],
                      今日新增名单=[{'name': x['name'], 'code': x['code'], 'industry': x.get('industry'),
                                'drawdown': x.get('drawdown_pct')} for x in pool_stocks
                               if x.get('entry_date') == nhp.get('updated_date')][:12],
                      与涨停池交集=[{'name': x['name'], 'code': x['code'],
                                'drawdown': x.get('drawdown_pct')}
                              for x in pool_stocks if x['code'] in watch_codes][:10]),
        hint='新高只观察不加仓；互证不一致要直说不成立；缺池子就说未建立，不臆测；'
             '题材维度（概念板块）要单独判：涨停股的概念是否落在池内题材前列，这才是"主线钱"与"趋势钱"相遇的证据'))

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
    # 巨潮互证（分工：巨潮脚本给龙头/助攻公告补充互证）
    _cn = extra.get('cninfo') or []
    if _cn:
        _titles = {(x.get('title') or '')[:24] for x in reg_hit}
        _only = [x for x in _cn if (x.get('title') or '')[:24] not in _titles]
        L.append('- 巨潮互证：东财%d条 / 巨潮%d条 / 巨潮独有%d条。' % (
            len(reg_hit), len(_cn), len(_only)))
        for x in (_only or _cn)[:5]:
            L.append('  - 巨潮独有：%s（%s）%s' % (
                b(x.get('title') or ''), (x.get('time') or '')[:16], x.get('link') or ''))
    else:
        L.append('- 巨潮互证：**未核实**（巨潮接口未返回，不代表没有）。')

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

    L.append(GATE.ask('ch9_监管结论', '第九章 异常波动及监管',
        '是否有监管/异动风险会压制次日参与，具体到个股与日期',
        evidence=dict(_ev, 监管公告=[x.get('title') for x in reg_hit][:5], 异动期条数=len(abn_lines)),
        hint='窗口内没取到公告就写"未核实，不代表没有"；不下"有/无风险"的绝对结论'))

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
        _nhp = facts.get('百日新高池') or {}
        _added = [x for x in (_nhp.get('stocks') or [])
                  if x.get('entry_date') == _nhp.get('updated_date')]
        if _added:
            L.append('- 趋势新高（百日新高池今日新增）：%s（只观察，池子共%d只）。' % (
                '、'.join('%s（%s，回撤%.1f%%）' % (b(x['name']), x.get('industry') or '未核实',
                                                x.get('drawdown_pct') or 0) for x in _added[:6]),
                _nhp.get('total') or len(_nhp.get('stocks') or [])))
        elif _nhp.get('stocks'):
            L.append('- 趋势新高：今日无新增破百日新高（池子共%d只）。' % len(_nhp.get('stocks')))
        else:
            L.append('- 趋势新高：**百日新高池未建立**，先跑 new_high_pool.py。')
        risk_pool = []
        for r in (extra.get('broken_high') or []):
            risk_pool.append('%s（断%d板）' % (b(r['name']), r['lbc']))
        for a in analyses[:5]:
            for x in (a.get('risk') or [])[:2]:
                risk_pool.append('%s（炸板风险）' % b(x.get('name')))
        L.append('- 风险/负反馈池：%s。次日竞价先看是否止跌。' % ('、'.join(risk_pool) if risk_pool else '未核实'))
        L.append('')

    L.append(GATE.ask('ch10_归池理由', '第十章 核心股票池',
        '说明归池依据：为什么这几只是核心、这几只是助攻、这几只进风险池',
        evidence=dict(_ev, 核心=[a['concept'] for a in analyses[:3]]),
        hint='按角色归池，不按涨跌；风险池必须写负反馈事实'))

    # ===== 形态候选（脚本筛事实，判定见第十四章） =====
    _rv = {}
    _rv_fp = sandbox.redirect(os.path.join(HERE, 'data', 'prep',
                                           'reversal_candidates_%s.json' % date_str))
    if os.path.exists(_rv_fp):
        try:
            _rv = json.load(open(_rv_fp, encoding='utf-8'))
        except Exception:
            _rv = {}
    L.append('**形态候选（日内反转·脚本筛，只给事实）**：口径 振幅≥8%、收盘≥当日最高×0.99、'
             '最低≤昨收×0.96、成交额≥5亿。是否录入观察名单由第十四章判定，'
             '**反转票不计一字助攻、不影响仓位档**。')
    L.append('')
    _rv_rows = (_rv or {}).get('rows') or []
    if _rv_rows:
        for r in _rv_rows[:10]:
            L.append('- %s（%s）：%s，振幅 %s%%，最低 %s%%，收盘距最高 %s%%，成交 %s 亿，%s' % (
                b(r.get('name')), r.get('code'), pct(r.get('涨幅%')), r.get('振幅%'),
                _sgn(r.get('最低距昨收%')), _sgn(r.get('收盘距最高%')), r.get('成交额亿'),
                (r.get('东财行业') or '').split('-')[-1] or '未核实'))
        L.append('')
        L.append('*共 %d 只（扫描 %d 只）。要复跑：`python3 -m common.reversal %s`*' % (
            (_rv or {}).get('候选数') or len(_rv_rows), (_rv or {}).get('扫描只数') or 0, date_str))
    else:
        L.append('**未核实**：本日未跑 `python3 -m common.reversal %s`，形态候选缺失（不编造）。' % date_str)
    L.append('')

    # ===== 十一、午间判断验证 =====
    L.append('## 十一、午间判断验证')
    L.append('')
    # 盘中观察两档快照：只引用、不补跑（缺就写未采集，事后补跑会把结账污染成"早知道"）
    _intra_lines, _intra_ev = _iref.lines(date_str, ('1030', '1400', 'close'), cn='盘中观察')
    for _l in _intra_lines:
        L.append(_l)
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

    # 午间判断逐条结账需要的原文（中午报告存在才读，缺失不编造）
    _noon_md = ''
    _noon_path = (extra.get('noon') or {}).get('path') or ''
    _noon_label = '%d月%d日' % (int(date_str[5:7]), int(date_str[8:10]))
    for _cand in (_noon_path,
                  sandbox.redirect(os.path.join(HERE, 'data', 'reports', '%s中午复盘.md' % _noon_label))):
        if _cand and os.path.exists(_cand):
            try:
                _noon_md = open(_cand, encoding='utf-8').read()
                break
            except Exception:
                pass
    _keeps = []
    if _noon_md:
        for line in _noon_md.split('\n'):
            if any(k in line for k in ('下午只看', '盯三件', '证伪条件', '直接放弃',
                                       '在加强', '在退', '明日上午', '明日竞价')):
                t = line.strip().lstrip('-*• ').strip()
                if 8 < len(t) < 260:
                    _keeps.append(re.sub(r'[*#]', '', t))
    _ev = dict(_ev, 盘中观察=_intra_ev or '未采集')
    L.append(GATE.ask('ch11_午间验证', '第十一章 午间判断验证',
        '把中午的判断逐条拿收盘结果结账：判对的、判错的、判超前或判滞后的各是哪些，错在哪一条触发条件',
        evidence=dict(_ev,
                      午间关键判断=(_keeps[:8] or ['未核实：中午报告未解析到关键判断句']),
                      午间待确认板块=(extra.get('noon') or {}).get('names') or [],
                      收盘实际={
                          '涨停': (extra.get('lu_names') or [])[:15],
                          '跌停': (extra.get('ld_names') or [])[:10],
                          '断板高标': [x.get('name') for x in (extra.get('broken_high') or [])][:8],
                          '板块家数': {a['concept']: a.get('涨停家数') for a in analyses[:6]},
                      },
                      形态候选=[{'name': r.get('name'), '涨幅%': r.get('涨幅%'), '振幅%': r.get('振幅%'),
                                '最低距昨收%': r.get('最低距昨收%'), '行业': r.get('东财行业')}
                               for r in (_rv_rows or [])][:8]),
        hint='逐条结账，不许笼统说"基本符合"；每条给 对/错一半/判早/判晚，并写归因（高度、家数、封板质量、助攻）；'
             '中午没提的异动（形态股、跌停扩散）也要点出来；不改写中午原文'))

    # ===== 十二、昨日竞价备选验证 =====
    L.append('## 十二、当日竞价备选验证')
    L.append('')
    # 口径订正（12-19）：验证的是**当日 09:25 竞价备选**，收盘即当日结账；
    # 数据优先读 data/prep/auction_picks_<date>.json（我方竞价任务自动生成），缺失才回退 extra.yday。
    _picks_doc = {}
    _picks_path = sandbox.redirect(os.path.join(HERE, 'data', 'prep', 'auction_picks_%s.json' % date_str))
    if _picks_path and os.path.exists(_picks_path):
        try:
            _picks_doc = json.load(open(_picks_path, encoding='utf-8'))
        except Exception:
            _picks_doc = {}
    _pk = _picks_doc.get('picks') or []
    if _pk:
        L.append('口径：本节验证**当日 09:25 竞价结论里的备选排序**，用当日收盘结果结账（竞价在早盘，收盘即当日对账）。'
                 '本次备选来源：%s。' % (_picks_doc.get('source') or '未注明'))
        L.append('')
        if _picks_doc.get('formal_conclusion'):
            L.append('竞价正式结论：%s——备选只是优先观察顺序，不是买点。' % _picks_doc['formal_conclusion'])
            L.append('')
        for pk in _pk[:5]:
            _op = ''
            if pk.get('open') is not None:
                _op = '开%.2f（%s）' % (pk['open'], pct(pk['open_pct']) if pk.get('open_pct') is not None else '—')
            L.append('- 备选%d **%s**｜备选龙头 %s %s｜一字助攻%s%s' % (
                pk.get('rank'), pk.get('sector'), b(pk.get('leader')), _op,
                pk.get('one_word') or '未核实',
                ('｜' + pk['follow']) if pk.get('follow') else ''))
            if pk.get('auction_note'):
                L.append('  - 竞价预期：%s。' % pk['auction_note'])
            L.append('  - 收盘结账：%s → **%s**。' % (pk.get('close_result') or '未核实', pk.get('verdict') or '未判'))
            if pk.get('cause'):
                L.append('  - 归因：%s。' % pk['cause'])
            if pk.get('lesson'):
                L.append('  - 教训：%s。' % pk['lesson'])
        if _picks_doc.get('outside'):
            L.append('')
            L.append(_picks_doc['outside'])
        if _picks_doc.get('basis'):
            L.append('')
            L.append('口径说明：%s' % _picks_doc['basis'])
    else:
        yd = extra.get('yday') or {}
        if not yd.get('ok'):
            L.append('**未核实**：当日竞价备选文件缺失，且上一交易也无备选记录。')
        else:
            picks = yd.get('names') or []
            out = extra.get('yday_outcome') or {}
            byname = {v.get('name'): v for v in out.values() if isinstance(v, dict)}
            if not picks:
                if yd.get('none'):
                    L.append('上一交易日**无备选**（竞价判定写着无符合条件的备选），本节无标的可验证。')
                else:
                    L.append('备选**未核实**（报告存在，但未解析到备选条目；不推断为无备选）。')
            else:
                for i, n in enumerate(picks[:3], 1):
                    v = byname.get(n) or {}
                    L.append('- 备选%d %s：今日%s。' % (i, b(n), pct(v.get('pct')) if v.get('pct') is not None else '**未核实**'))
                L.append('- 排序对错：按当日结果复盘，强势兑现的排序正确，未兑现的写明原因（板块联动/情绪压制/个股自身）。')
    L.append('')

    L.append(GATE.ask('ch12_备选验证', '第十二章 当日竞价备选验证',
        '昨日备选排序对错归因：错在数据、错在判断，还是市场随机',
        evidence=dict(_ev,
                      备选来源=(_picks_doc.get('source') or '未注明') if _pk else '未取到当日竞价备选文件',
                      备选结账=[{'排名':x.get('rank'),'板块':x.get('sector'),'龙头':x.get('leader'),
                                '收盘结果':x.get('close_result'),'判定':x.get('verdict')} for x in _pk][:5],
                      昨日备选_旧口径={'ok':(extra.get('yday') or {}).get('ok'),'names':(extra.get('yday') or {}).get('names')}),
        hint='只做归因，不改昨日结论'))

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

    L.append(GATE.ask('ch13_四条结论', '第十三章 四条结论',
        '用四句话（情绪/主线/抢筹/助攻）收口，写清明日做不做、做多重、条件是什么',
        evidence=dict(_ev, 完整主线=[a['concept'] for a in full], 准主线=[a['concept'] for a in quasi],
                      一字助攻合计=ow_sum, 放行=(emo_pass, ml_pass)),
        hint='过/拦与仓位由脚本算，你只写理由与条件；不得自行改仓位数字'))

    # ===== 十四、明日观察名单与情景预案 =====
    vw = (mv or {}).get('watchlist') or []
    L.append('## 十四、明日观察名单与情景预案（14）')
    L.append('')
    L.append('**四类分组（框架固定，个股每天动态重分）**：①龙头＝板块最高身位；②梯队股＝跟随连板梯队；'
             '③低位助攻＝身位低的跟随股，一字助攻从这里出；④风险股＝炸板/断板/冲高回落/监管异动。'
             '每组先写板块名、梯队第几天、一字助攻几只及构成、主线三条过几条，再分四类，某类没有写「无」。')
    L.append('')
    _cls_map = (mv or {}).get('classes') or {}
    _cls_groups = (mv or {}).get('class_groups') or []
    if _cls_groups:
        for g in _cls_groups[:8]:
            L.append('**%s**（梯队第%s天；一字助攻%s；主线三条过%s条）' % (
                b(g.get('sector') or '未核实'), g.get('echelon_days') or '未核实',
                g.get('one_word') or '未核实', g.get('passed') if g.get('passed') is not None else '未核实'))
            for _k in ('龙头', '梯队股', '低位助攻', '风险股'):
                _v = g.get(_k)
                L.append('- %s：%s' % (_k, ('、'.join(_v) if isinstance(_v, list) else (_v or '无'))))
            L.append('')
    elif not vw and not GATE.judgments.get('ch14_四类分组'):
        # 脚本初排（只为模型定稿提供槽位，不作结论）；模型已按 key 定稿时不再输出，避免两套分组并列
        for a in analyses[:6]:
            _lid = a.get('leader') or {}
            _st = a.get('all_stocks') or []
            _p5l = _lid.get('pct5')
            if _p5l is None:
                _p5l = (_lid.get('state') or {}).get('pct5')
            if _p5l is None:
                _p5l = ((extra.get('stock_facts') or {}).get(_lid.get('name')) or {}).get('5日涨幅')
            _lead = ('%s（%s板，5日涨幅%s，次日竞价预期待判）' % (
                _lid.get('name'), _lid.get('lbc'), pct(_p5l)) if _lid.get('name') else '无')
            _ladder = [x['name'] for x in _st if int(x.get('lbc') or 1) >= 2
                       and x.get('name') != _lid.get('name')]
            _low = [x['name'] for x in _st if int(x.get('lbc') or 1) == 1
                    and x.get('name') != _lid.get('name')]
            # 风险股＝炸板烂板（开板≥3次）等拖累项；同一只不重复归类（龙头/梯队股已单列）
            _rk = ['%s（炸板%d次）' % (x['name'], int(x.get('open_times') or 0))
                   for x in _st
                   if int(x.get('open_times') or 0) >= 3
                   and x.get('name') != _lid.get('name')
                   and x.get('name') not in _ladder]
            _hy_set = set((x.get('hybk') or '') for x in _st)   # 断板高标无组名，只能按东财行业对到组
            _rk += ['%s（同组断板，近7日曾%d板）' % (x['name'], x['lbc'])
                    for x in (extra.get('broken_high') or [])
                    if (x.get('hybk') or '') in _hy_set and x.get('name') not in ' '.join(_rk)]
            L.append('%s（梯队第%d天；一字助攻%d只；主线三条过%d条）' % (
                b(a['concept']), a.get('echelon_days') or 1, (a.get('one_word') or {}).get('total') or 0,
                a.get('passed') or 0))
            L.append('- 龙头：%s' % _lead)
            L.append('- 梯队股：%s' % ('、'.join(_ladder) or '无'))
            L.append('- 低位助攻：%s' % ('、'.join(_low[:6]) or '无'))
            L.append('- 风险股：%s' % ('、'.join(_rk[:6]) or '无'))
            L.append('')
        L.append('*以上为脚本按身位/连板/炸板的初排槽位，四类归属由模型按梯队与逻辑定稿（见下方判定点）。*')
        L.append('')

    L.append(GATE.ask('ch14_四类分组', '第十四章 明日观察名单与情景预案',
        '按四类固定框架给每组定稿：龙头（标几板、5日涨幅、次日竞价预期）/ 梯队股 / 低位助攻 / 风险股；'
        '每组先写板块名、梯队第几天、一字助攻几只及构成、主线三条过几条，某类没有写「无」。',
        evidence=dict(_ev,
                      分组事实=[{'板块': a['concept'], '梯队天数': a.get('echelon_days'),
                              '涨停家数': a.get('涨停家数'), '一字助攻': (a.get('one_word') or {}).get('total'),
                              '一字构成': (a.get('one_word') or {}).get('detail'),
                              '主线三条过': a.get('passed'),
                              '龙头': (a.get('leader') or {}).get('name'),
                              '龙头连板': (a.get('leader') or {}).get('lbc'),
                              '龙头5日涨幅': (a.get('leader') or {}).get('pct5'),
                              '组内个股': [{'name': x.get('name'), 'lbc': x.get('lbc')}
                                         for x in (a.get('all_stocks') or [])][:12]}
                             for a in analyses[:6]],
                      风险候选=[{'name': x.get('name'), 'concept': x.get('concept')}
                              for x in (extra.get('broken') or [])][:8],
                      形态候选=[{'name': r.get('name'), '涨幅%': r.get('涨幅%'),
                              '振幅%': r.get('振幅%'), '最低距昨收%': r.get('最低距昨收%'),
                              '收盘距最高%': r.get('收盘距最高%'), '成交额亿': r.get('成交额亿'),
                              '行业': r.get('东财行业'), '分时': r.get('分时')}
                             for r in (_rv_rows or [])][:10]),
        hint='类别固定不能自创、不能合并；个股每天按盘面重分；龙头必须标几板+5日涨幅+次日竞价预期；'
             '形态候选里命中本组主线的日内反转票，可以录进该组「低位助攻」并写明低点%/收盘%/振幅/成交额，'
             '但必须注明"盘中拉升不作买点"；反转票不计一字助攻、不影响仓位档；'
             '某类没有就写「无」，不许凑数；同时按固定框架给情景A/B/C 各写触发条件与对应动作'
             '（A情绪修复主线强化→哪个龙头抢筹弱转强+一字助攻才做、仓位多少；B分化震荡→观察为主只看排序不追；'
             'C退潮走弱→放弃休息、哪些板块降级剔除）'))

    L.append('')
    if vw:
        L.append('**四类分组（模型按梯队与逻辑定稿）**：')
        L.append('')
        # 四类槽位：模型定稿（vw）优先，缺失回退脚本按身位/连板/炸板的初排；只渲染一套，不重复
        _vw_map = {}
        for g in vw:
            _sec = (g.get('sector') or '').strip()
            if _sec:
                _vw_map[_sec] = g

        def _vw_for(concept):
            if concept in _vw_map:
                return _vw_map[concept]
            for _k2, _g2 in _vw_map.items():
                if _k2 and (concept in _k2 or _k2 in concept):
                    return _g2
            return {}

        _ranked = sorted(analyses, key=lambda a: (-a['passed'], -a['涨停家数'], -(a.get('echelon_days') or 0)))
        _shown = 0
        for a in _ranked:
            if a['passed'] == 0 and a['one_word']['total'] == 0:
                continue
            if _shown >= 7:
                break
            _shown += 1
            _g = _vw_for(a['concept'])
            ow = a['one_word']
            ow_desc = ('一字助攻%d只（首%d/2板%d/3板%d）' % (
                ow['total'], ow['首板'], ow['2板'], ow['3板'])) if ow['total'] else '一字助攻0只'
            L.append('%s（梯队第%d天，%s，主线三条过%d条）' % (
                b(a['concept']), a['echelon_days'], ow_desc, a['passed']))
            ld = a.get('leader') or {}
            st = ld.get('state') or {}
            _p5 = st.get('pct5') if isinstance(st, dict) else None
            _lead = (_g.get('leader') or ('%s %s板，5日%s，竞价预期%s' % (
                b(ld.get('name')), ld.get('lbc') or '未核实', pct(_p5),
                '承接走强看弱转强' if (ld.get('lbc') or 1) >= 2 else '看能否加速封板'))) if ld else '无'
            L.append('- 龙头：%s' % _lead)
            tier = [x for x in (a.get('all_stocks') or [])
                    if x.get('name') != (ld or {}).get('name') and (x.get('lbc') or 1) >= 2]
            _ladder_txt = _g.get('ladder') or ('、'.join(
                '%s（%s板）' % (b(x.get('name')), x.get('lbc') or 1) for x in tier[:5]) if tier else '无')
            L.append('- 梯队股：%s' % _ladder_txt)
            low = a.get('low_assist') or []
            _assist_txt = _g.get('assist') or ('、'.join(b(x.get('name')) for x in low[:5]) if low else '无')
            L.append('- 低位助攻：%s' % _assist_txt)
            rk = a.get('risk') or []
            _risk_txt = _g.get('risk') or ('、'.join(b(x.get('name')) for x in rk[:4]) if rk else '无')
            L.append('- 风险股：%s' % _risk_txt)
            _codes14 = [str(x.get('code')) for x in (a.get('all_stocks') or [])]
            _hit14 = [_pidx[c] for c in _codes14 if c in _pidx]
            if _hit14:
                L.append('- 百日新高池呼应：本组池内 %d 只（%s），互证见第八章。' % (
                    len(_hit14), '、'.join('%s回撤%.1f%%' % (x['name'], x.get('drawdown_pct') or 0)
                                          for x in _hit14[:4])))
            else:
                L.append('- 百日新高池呼应：本组池内 0 只。')
            L.append('')

    # ===== 情景 A/B/C（用户 2026-12-19 定版套路）=====
    # 框架固定：每景写触发条件＋对应动作；内容不写死，由模型按当日收盘数据现推，不套模板话。
    # 仓位档由脚本按一字助攻只数给（3只70%、2只50%、1只30%、0只放弃），模型不得改数字。
    _pos_cap = '70%' if ow_sum >= 3 else ('50%' if ow_sum == 2 else ('30%' if ow_sum == 1 else '放弃（0%）'))
    L.append('**情景预案（框架固定，内容由模型按当日收盘数据现推；次日竞价拿实际结果对号入座，只对号不改写预案）**：')
    L.append('')
    L.append('- 仓位档（脚本按一字助攻只数定档，不改）：今日一字助攻合计 **' + str(ow_sum) + ' 只** → '
             '情景A 仓位上限 **' + _pos_cap + '**（3只70%／2只50%／1只30%／0只放弃）。')
    L.append('- 情景A（强化：情绪修复、主线强化）〔判定:ch14_情景A〕')
    L.append('- 情景B（分化：分化震荡）〔判定:ch14_情景B〕')
    L.append('- 情景C（退潮：退潮走弱）〔判定:ch14_情景C〕')
    L.append('- 口径：三景触发条件必须绑**情绪/主线/抢筹/助攻**四条与**一字助攻只数**；情景B 只写观察与备选排序，'
             '不追盘中拉板回封；情景C 必须写清哪些板块降级剔除。')
    L.append('')

    _ev_sc = dict(_ev, 仓位档={'一字助攻合计': ow_sum, 'A景上限': _pos_cap},
                  四条={'情绪': '过' if emo_pass else '拦', '主线': ml_pass,
                        '抢筹': '收盘不产生买点，明日竞价再判',
                        '助攻': '%d只' % ow_sum},
                  情绪={'阶段': phase, '涨停': tot['涨停'], '炸板': tot['炸板'], '跌停': tot['跌停'],
                       '封板率': ('%.1f%%' % (emo['封板率'] * 100)) if emo['封板率'] else None,
                       '空间板': emo['空间板']},
                  主线=[{'板块': a['concept'], '梯队天数': a.get('echelon_days'),
                        '涨停家数': a.get('涨停家数'), '主线三条过': a.get('passed'),
                        '一字助攻': (a.get('one_word') or {}).get('total'),
                        '龙头': (a.get('leader') or {}).get('name'),
                        '龙头连板': (a.get('leader') or {}).get('lbc'),
                        '龙头首封': _fbt_txt((a.get('leader') or {}).get('fbt')),
                        '炸板次数': (a.get('leader') or {}).get('open_times')}
                       for a in analyses[:7]],
                  断板高标=[{'name': x['name'], 'lbc': x['lbc'], 'last_day': x.get('last_day')}
                          for x in (extra.get('broken_high') or [])][:6],
                  池子={'家数': _nhp.get('total'), '今日新增': len(_nhp.get('added_today') or []),
                       '踢出': len(_nhp.get('removed_today') or [])})
    L.append(GATE.ask('ch14_情景A', '第十四章 明日观察名单与情景预案',
        '情景A（强化）：情绪修复、主线强化时明天怎么走；哪个龙头竞价抢筹弱转强＋一字助攻满足才做、做多少仓位',
        evidence=_ev_sc,
        hint='仓位档已由脚本按一字助攻只数给出，不得改数字；必须写清触发条件（可观测：一字只数、'
             '高开幅度、断板股姿态）与对应动作；内容按今日收盘数据现推，不许套模板话'))
    L.append('')
    L.append(GATE.ask('ch14_情景B', '第十四章 明日观察名单与情景预案',
        '情景B（分化）：分化震荡时明天怎么走；观察为主，只看竞价备选排序、不追盘中拉板回封',
        evidence=_ev_sc,
        hint='只写观察口径与备选排序（组内先后顺序），明确不追盘中拉板回封；触发条件要可观测，不套模板'))
    L.append('')
    L.append(GATE.ask('ch14_情景C', '第十四章 明日观察名单与情景预案',
        '情景C（退潮）：退潮走弱时明天怎么走；放弃休息，写清哪些板块降级剔除',
        evidence=_ev_sc,
        hint='必须点名降级/剔除的板块（按主线三条过几条、一字助攻归零、断板扩散判断），'
             '动作是放弃休息；不许写"视情况"这类不可执行的话'))

    # 昨日情景结账：读上一交易日收盘写的 A/B/C，今日实际结果对号并归因（只对号不改写预案）
    try:
        _pv = prev_trade_day(date_str)
        _pfp = os.path.join(os.path.dirname(ANALYSIS_DIR), 'prep', 'next_auction_prep_%s.json' % date_str)
        _pp = json.load(open(_pfp, encoding='utf-8')) if os.path.exists(_pfp) else {}
        _sc_prev = (_pp.get('scenarios') or {})
        if _sc_prev:
            L.append('')
            L.append('**昨日情景结账（上一交易日 %s 收盘写的 A/B/C，今日实际对号）**：' % _pv)
            for _k4 in ('A', 'B', 'C'):
                if _sc_prev.get(_k4):
                    L.append('- 昨日情景%s：%s' % (_k4, _sc_prev[_k4]))
            L.append(GATE.ask('ch14_昨日情景结账', '第十四章 明日观察名单与情景预案',
                '今天实际落到哪个情景？对上了几条触发条件、错在哪条，写清归因',
                evidence=_ev_sc,
                hint='只对号不改写预案；错在哪条触发条件必须点名（情绪/主线/抢筹/助攻/一字只数）；'
                     '推演失效就写"次日预案重写"，不硬套'))
    except Exception:
        pass

    # 池外新方向：池子集中、但今日观察单没覆盖的方向（只记录，不因池子单独进名单）
    try:
        _watched = set()
        for a in analyses[:7]:
            for x in (a.get('all_stocks') or []):
                _watched.add(str(x.get('code')))
        _outside = [x for x in (_nhp.get('stocks') or [])
                    if str(x.get('code')) not in _watched and (x.get('drawdown_pct') or 99) <= 3]
        if _outside:
            from collections import Counter as _Counter
            _c = _Counter(x.get('industry') or '未核实' for x in _outside)
            L.append('**池外新方向（池内贴近新高、观察单未覆盖）**：%s。' % '、'.join(
                '%s %d只' % (k, v) for k, v in _c.most_common(6)))
            L.append('- 名单例示：%s。' % '、'.join(
                '%s（%s，回撤%.1f%%）' % (x['name'], x.get('industry') or '未核实', x.get('drawdown_pct') or 0)
                for x in _outside[:8]))
            L.append('- 处理：只列"其他观察"，**不因池子单独进观察名单**；要等梯队成形＋一字助攻证据齐才进备选，'
                     '无梯队只记录。池子只互证，不改买点与仓位。')
            L.append('')
    except Exception:
        pass

    try:
        _write_scenarios(for_date, GATE)
    except Exception as e:
        print('  [警告] 情景写回预备文件失败:', e)

    L.append('---')
    L.append('')
    L.append('*方法推演学习，不构成投资建议。*')
    return _finish(L)
def main():
    ap = argparse.ArgumentParser(description='收盘复盘文字报告生成器（十四章）')
    ap.add_argument('--date', required=True, help='复盘日 YYYY-MM-DD')
    ap.add_argument('--no-email', action='store_true', help='只生成报告不发邮件')
    ap.add_argument('--out', help='输出路径（回测用，避免覆盖正式报告）')
    ap.add_argument('--facts-out', help='判据包输出路径')
    ap.add_argument('--verdict-json', help='模型收盘判定 JSON（旧接口，第三/十四章用）')
    ap.add_argument('--verdict', help='模型判定闸门 JSON（判定请求单的答案，键=key）')
    args = ap.parse_args()
    fp = os.path.join(ANALYSIS_DIR, 'review_analysis_%s.json' % args.date)
    if not os.path.exists(fp):
        print('[错误] 未找到分析结果：%s' % fp)
        # 新机器最常见的原因不是"忘了跑引擎"，而是"没还原基线"，这时提示跑引擎反而会把人带偏
        ok, msg = baseline_guard.check(args.date)
        if not ok:
            print(msg)
        else:
            print('请先运行：python3 review_engine.py --date %s' % args.date)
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
    VERDICT_PATH = args.verdict
    report = build_report(args.date, ana, verdict, verdict_path=args.verdict)
    jf, mf = GATE.save_request()
    if jf:
        print('[判定请求单] %s' % mf)
        print('[判定覆盖] %s' % GATE.summary())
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
