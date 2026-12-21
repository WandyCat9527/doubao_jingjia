# -*- coding: utf-8 -*-
"""
报告生成模块 —— 09:26 汇总生成竞价结论
严格按规格文档第五章的6章结构 + 第六章格式规则。

章节：首行结论 / 第一章竞价盘面 / 第二章昨日观察单核对 / 第三章四条核对 /
      第四章竞价备选排序 / 第五章其他观察 / 第六章重点关注
判定：情绪为道、主线为法、抢筹为术、助攻为器（固定顺序）
仓位：一字助攻3只→70%、2只→50%、1只→30%、0只→放弃
只用竞价时点信息，不用盘中/收盘倒推；未核实项明说不编造。
"""
from common import prior as _prior
from common import sandbox

sandbox.bootstrap()   # 必须是第一件事：带 --dry-run/--test 时把输出全部改到 data_test/

import os
import time
import sys
import json
import argparse
import glob
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from common import datasource as ds
from common import signals
from common import model_gate
from auction import load_prep, sample_path, all_codes, calc_jump, PREP_DIR, REPORT_DIR

GATE = None


def load_pool(date_str):
    """[未使用·保留备查] 百日新高池读取。用户定：竞价不引用池子，竞价只做竞价时点的事。"""
    fp = os.path.join(PREP_DIR, 'new_high_pool_%s.json' % date_str)
    if not os.path.exists(fp):
        cands = sorted(glob.glob(os.path.join(PREP_DIR, 'new_high_pool_*.json')))
        cands = [c for c in cands if os.path.basename(c)[len('new_high_pool_'):-5] <= date_str]
        if not cands:
            return {}
        fp = cands[-1]
    try:
        d = json.load(open(fp, encoding='utf-8'))
        d['_used_date'] = os.path.basename(fp)[len('new_high_pool_'):-5]
        return d
    except Exception:
        return {}


def _finish(L):
    """占位符换成模型判定（无判定则标待判定）。"""
    text = '\n'.join(L)
    if GATE is not None:
        text = GATE.fill(text)
    return text


# 仓位数映射
POSITION_MAP = {3: '70%', 2: '50%', 1: '30%', 0: '0'}


def b(s):
    """报告内加粗用简写。"""
    return '**%s**' % s


def fmt_pct(v, digits=2):
    return ('%+.' + str(digits) + 'f%%') % v if v is not None else '—'


def _read_coll(cp):
    try:
        return json.load(open(cp, encoding='utf-8'))
    except Exception:
        return None


def _wait_scan(cp, wait_sec):
    """两处扫描是后台补写的：报告先生成，等它最多 wait_sec 秒；
    等不到就按"未核实"出报告，绝不因为扫描卡住推送。"""
    coll = _read_coll(cp) or {}
    if coll.get('scan_status') in ('done', 'failed') or wait_sec <= 0:
        return coll
    t_end = time.time() + wait_sec
    while time.time() < t_end:
        time.sleep(0.4)
        cur = _read_coll(cp)
        if cur and cur.get('scan_status') in ('done', 'failed'):
            return cur
    return coll


def load_inputs(date_str, scan_wait=20.0):
    prep = load_prep(date_str)
    cp = os.path.join(PREP_DIR, 'collect_%s.json' % date_str)
    coll = _wait_scan(cp, scan_wait) if os.path.exists(cp) else {}
    sp = sample_path(date_str)
    samples = json.load(open(sp, encoding='utf-8')) if os.path.exists(sp) else {'stages': {}}
    return prep, coll, samples


def check_alignment(prep, coll):
    """预备文件股票名单 vs 终态抓取名单是否一致。
    两者不一致（如复盘重跑后名单变了但 collect 还是旧的）会大量误报'未核实'。"""
    prep_codes = []
    for g in prep.get('groups', []):
        for s in g.get('stocks', []):
            ths = s.get('thscode') or ds.to_thscode(s['code'])
            prep_codes.append(ths)
    have = set((coll.get('opens') or {}).keys())
    return [c for c in prep_codes if c not in have]


def sample_window_note(samples):
    """三档采样时点是否在集合竞价窗口内；窗外返回作废说明，窗内返回空串。"""
    st = (samples or {}).get('stages', {}).get('092430', {})
    actual = st.get('actual_time', '')
    if not actual:
        return '缺少09:24:30档采样'
    try:
        t = actual.split(' ')[1]
        hh, mm = int(t.split(':')[0]), int(t.split(':')[1])
        in_window = (hh == 9 and 15 <= mm <= 25)
    except Exception:
        in_window = False
    if in_window:
        return ''
    return '三档采样实际时间%s已过竞价窗口(09:15~09:25)，按规则作废，竞价上跳不可核实' % actual.split(' ')[1]


def _judge_core(open_pct, jump, expect, is_one_word, prior_state, assist_cnt=0, phase=''):
    """个股预期判定：超预期/谨慎符合预期/符合预期/低于预期/未核实（严格按学习笔记口径）。

    1) 预期线按昨日定位分档：
       - 核心连板（≥2板）：高开5点=正常预期，平开=严重不及预期；超预期线8点（参数）。
       - 首板/低位：基准3点、超预期线6点（参数，资料未明说）。
       - 断板/前弱（预期含修复/弱转强）：低开5点=正常预期，高开3-4点=明确弱转强。
    2) 超预期：开盘显著高于自身预期线，或竞价末段上跳≥5个点（弱转强形态）。
    3) 匹配度校验：一个一字助攻≈3个点；≥9点需3只、≥6点需2只、≥4点需1只；
       不足则标注"匹配不足·防高开透支"（德不配位，竞价先砸一半），不计入板块级超预期。
    4) 情绪修正：退潮期高开易被砸——只加风险警示，不给加分。
    5) 评价不构成买点：买点只认天量龙头弱转强上跳+主线放行。
    """
    if open_pct is None:
        return '未核实', '未核实', True
    if is_one_word:
        return '符合预期', '一字涨停加速（不追）', True
    lbc = _prior.lianban(prior_state)
    broken = _prior.is_broken(prior_state)
    if broken or ('修复' in expect) or ('弱转强' in expect):
        base, super_line = -5.0, 3.0   # 断板/前弱：低开5点=正常预期，高开3-4点=弱转强
    elif lbc >= 2:
        # 核心连板：高开5点=正常预期；超预期线取6点（资料：6-7点即超预期，但需≥2只一字助攻校验匹配度）
        base, super_line = 5.0, 6.0
    else:
        base, super_line = 3.0, 6.0    # 首板/低位
    taut = '，退潮期高开易被砸' if '退潮' in (phase or '') else ''
    # 弱转强：末段上跳≥5点
    if jump is not None and jump >= 5:
        return '超预期', '末段上跳%.1f个点超预期%s' % (jump, taut), True
    if open_pct >= super_line:
        # 高开匹配度：一个一字助攻≈3个点（口径统一在 common/signals.py，此处只调用）
        am = signals.assist_match(open_pct, assist_cnt)
        if am.get('ok') is False:
            return '超预期', '高开%s超预期·%s：%s%s' % (
                fmt_pct(open_pct), am['label'], am['note'], taut), False
        return '超预期', '高开%s超预期，匹配%d只一字助攻（%s）%s' % (
            fmt_pct(open_pct), assist_cnt, am['label'], taut), True
    if broken:
        if open_pct < base:
            return '低于预期', '断板后低开%s，弱于正常预期(%s)' % (fmt_pct(open_pct), fmt_pct(base)), True
        return '符合预期', '断板低开为常态(%s)，开盘%s未达弱转强%s' % (
            fmt_pct(base), fmt_pct(open_pct), fmt_pct(super_line)), True
    if open_pct < 0:
        return '低于预期', '低开%s' % fmt_pct(open_pct), True
    if lbc >= 2 and open_pct < 2:
        return '低于预期', '平开/微开%s，核心标的高开5点为正常预期，严重不及预期' % fmt_pct(open_pct), True
    # 2-3 点档：核心连板（≥2板）落在诱多风险区——不加仓、极限三成、等开盘第一笔（2026-12-19 经用户同意新增档位）
    if lbc >= 2 and 2 <= open_pct < 4:
        return '谨慎符合预期', '开%s，落在2-3点诱多风险区：无需助攻但须开盘第一笔向上并拉升5个点才确认，极限三成不加仓%s' % (
            fmt_pct(open_pct), taut), True
    if open_pct < base:
        return '符合预期', '开%s，低于标准预期%s但未转弱' % (fmt_pct(open_pct), fmt_pct(base)), True
    return '符合预期', '开%s，标准预期%s附近' % (fmt_pct(open_pct), fmt_pct(base)), True


def judge_stock(open_pct, jump, expect, is_one_word, prior_state, assist_cnt=0, phase=''):
    """判定入口：先走 _judge_core 的口径，再叠加"逃逸缺口"标注（不改判定本身）。

    逃逸缺口（学习笔记 04）：昨日一字加速，今日只要不是一字，就是落袋为安信号。
    标注只加风险说明，不改超预期/低于预期的等级，避免影响既有主线放行逻辑。
    """
    _ps = _prior.as_dict(prior_state)   # 对端 prep 里 prior_state 是字符串，这里统一兜成 dict
    judge, reason, matched = _judge_core(open_pct, jump, expect, is_one_word,
                                         _ps, assist_cnt, phase)
    esc, esc_note = signals.escape_gap(_ps.get('昨日一字'), is_one_word, _ps.get('连板数'))
    if esc and judge != '未核实':
        reason = '%s｜%s' % (reason, esc_note)
    return judge, reason, matched


def four_checks(coll, boards, prep, samples=None):
    """四条核对：情绪/主线/抢筹/助攻，返回 (checks, pass_count)。"""
    lu = coll.get('limit_up_total') or 0
    lb = coll.get('limit_break_total') or 0
    ld = coll.get('limit_down_total') or 0
    seal = round(lu / (lu + lb), 3) if (lu + lb) else 0
    auction_lu = coll.get('auction_limit_up_total') or 0
    idx = coll.get('indices', {})
    idx_low = sum(1 for v in idx.values() if (v.get('open_pct') or 0) < 0)
    # 情绪为道
    emo_pass = not (idx_low >= 2 and auction_lu <= 4 and ld >= 10)
    emo = '指数低开、竞价涨停稀少、退潮未修复' if not emo_pass else '指数与竞价涨停未现退潮加剧'
    c1 = ('情绪为道', emo_pass,
          '指数%d档低开、竞价涨停%d只、一字跌停约%d只、封板率%.0f%%——%s' % (
              idx_low, auction_lu, ld, seal * 100, '拦' if not emo_pass else '过'))
    # 主线为法（预备文件里的5日涨幅/助攻 + 今日竞价助攻）
    mainline_pass = False
    ml_detail = []
    for b in boards:
        d = b['prior_detail']
        pct5 = d.get('最大5日涨幅', 0) or 0
        assist_n = len(b['assist'])
        hit = sum([pct5 >= 50, assist_n >= 2, (d.get('最高连板', 0) or 0) >= 3])
        ml_detail.append('%s 5日%.0f%%/助攻%d只' % (b['sector'], pct5, assist_n))
        if hit >= 3:
            mainline_pass = True
    c2 = ('主线为法', mainline_pass,
          '%s——%s' % ('；'.join(ml_detail[:3]), '全线未过主线三条，拦' if not mainline_pass else '有板块过三条'))
    # 抢筹为术（弱转强7条件：末段上跳≥5 + 天量 + 前一字助攻支持）
    wtq = []
    vetoed = []
    for b in boards:
        for r in b['stocks']:
            if r['jump'] is not None and r['jump'] >= 5 and not r['one_word']:
                # 竞价下压一票否决：末段上跳但盘中从高位被砸下来的，不算抢筹（"失败案例九成源于竞价下压"）
                if r.get('peak_drop') is not None and r['peak_drop'] >= 3:
                    vetoed.append('%s上跳%.1f点但下压%.1f点' % (r['name'], r['jump'], r['peak_drop']))
                    continue
                wtq.append('%s上跳%.1f点' % (r['name'], r['jump']))
    qiang_pass = len(wtq) > 0 and mainline_pass
    qiang_desc = ('%s；需天量龙头且主线支持——%s' % ('、'.join(wtq[:3]), '过' if qiang_pass else '拦')) if wtq \
        else '无已核实天量龙头弱转强（末段上跳≥5点）——拦'
    if not wtq:
        note = sample_window_note(samples)
        if note:
            qiang_desc += '（%s）' % note
    if vetoed:
        qiang_desc += '；竞价下压否决：%s' % '、'.join(vetoed[:3])
    c3 = ('抢筹为术', qiang_pass, qiang_desc)
    # 助攻为器
    total_assist = sum(len(b['assist']) for b in boards)
    c4 = ('助攻为器', False,
          '各板块一字助攻合计%d只；助攻决定仓位但不单独放行，前三条拦下则仓位0' % total_assist)
    checks = [c1, c2, c3, c4]
    # 放行判定：情绪+主线+抢筹全过才有买点
    buy = emo_pass and mainline_pass and qiang_pass
    return checks, buy, total_assist


GATE_LEADER_PCT = 3.0    # 可交易备选龙头的最低开盘涨幅（高开强势）
GATE_CRASH_PCT = -5.0    # 原龙头断板大跌的线


def select_backup_boards(boards):
    """备选池筛选与排序（用户给定方法）。

    池子：昨日观察单板块。先过三道门槛，任一不过不选：
      1 有可交易备选龙头：高开强势且买得到；一字买不到的不作备选龙头（一字只定高度），
        板块内另有可交易高开梯队股时用它作备选龙头。
      2 板块没有崩塌：原龙头一字跌停 / 断板大跌 / 板块内成片一字跌停。
      3 梯队有跟随：除备选龙头外≥2只高开，且至少1只低位助攻跟随。
    排序四层：①龙头可交易性（开盘强势）②一字助攻个数与质量
              ③梯队完整度 ④离方法买点距离；同层接近看龙头开盘涨幅、高开家数、梯队高度。
    """
    passed, excluded = [], []
    for b in boards:
        stocks = b['stocks']
        orig = next((r for r in stocks if r['is_leader']), None)
        # 门槛1：可交易备选龙头
        if orig is None:
            excluded.append((b['sector'], '门槛1·无龙头'))
            continue
        alt_note = ''
        if orig['one_word']:
            alts = [r for r in stocks if not r['is_leader'] and not r['one_word']
                    and not r['one_word_down'] and (r['pct'] or 0) >= GATE_LEADER_PCT]
            alts.sort(key=lambda r: (-(r['lbc'] or 0), -(r['pct'] or 0)))
            if not alts:
                excluded.append((b['sector'], '门槛1·龙头%s一字买不到，板块无其他可交易高开梯队股' % orig['name']))
                continue
            bl = alts[0]
            alt_note = '原龙头%s一字买不到只定高度，备选龙头改用%s' % (orig['name'], bl['name'])
        elif (orig['pct'] if orig['pct'] is not None else -99) < GATE_LEADER_PCT:
            excluded.append((b['sector'], '门槛1·龙头%s开%s，未达可交易高开强势' % (orig['name'], fmt_pct(orig['pct']))))
            continue
        else:
            bl = orig
        # 门槛2：板块没有崩塌
        downs = [r for r in stocks if r['one_word_down']]
        if orig['one_word_down']:
            excluded.append((b['sector'], '门槛2·原龙头%s一字跌停，板块崩塌' % orig['name']))
            continue
        if orig['broken'] and (orig['pct'] or 0) <= GATE_CRASH_PCT:
            excluded.append((b['sector'], '门槛2·原龙头%s断板大跌%s，板块崩塌' % (orig['name'], fmt_pct(orig['pct']))))
            continue
        if len(downs) >= 2:
            excluded.append((b['sector'], '门槛2·板块内成片一字跌停%d只（%s）' % (
                len(downs), '、'.join(r['name'] for r in downs[:3]))))
            continue
        # 门槛3：梯队有跟随
        others = [r for r in stocks if r is not bl and not r['one_word_down']]
        up = [r for r in others if (r['pct'] or 0) > 0]
        low_up = [r for r in up if (r['lbc'] or 1) <= 1]
        if len(up) < 2 or len(low_up) < 1:
            excluded.append((b['sector'], '门槛3·除备选龙头外仅%d只高开、低位助攻%d只，梯队未整体跟随' % (
                len(up), len(low_up))))
            continue
        passed.append({'b': b, 'leader': bl, 'orig_leader': orig, 'alt_note': alt_note,
                       'up_cnt': len(up) + 1, 'low_up': len(low_up)})

    def _bd(x):
        bd = x[1]
        if '首板' in bd:
            return 1
        return int(bd.replace('板', '')) if bd[:-1].isdigit() else 1

    def sort_key(c):
        b, bl = c['b'], c['leader']
        assist_n = len(b['assist'])
        assist_max = max([_bd(x) for x in b['assist']], default=0)
        assist_first = sum(1 for x in b['assist'] if '首板' in x[1])
        total = max(len(b['stocks']), 1)
        up_ratio = c['up_cnt'] / total
        mid_up = sum(1 for r in b['stocks'] if (r['lbc'] or 0) >= 2 and not r['one_word_down'] and (r['pct'] or 0) > 0)
        down_cnt = sum(1 for r in b['stocks'] if r['one_word_down'])
        d = b.get('prior_detail') or {}
        hits = sum([bool((d.get('最大5日涨幅') or 0) >= 50),
                    bool((d.get('首板助攻') or 0) >= 2),
                    bool((d.get('最高连板') or 0) >= 3)])
        jump_ok = 1 if any(r['jump'] and r['jump'] >= 5 for r in b['stocks']) else 0
        return (-(bl['pct'] or 0),                 # ① 龙头可交易性/开盘强势
                -assist_n, -assist_max, -assist_first,  # ② 一字助攻个数与质量
                -up_ratio, -mid_up, down_cnt,      # ③ 梯队完整度（跌停分化靠后）
                -hits, -jump_ok,                   # ④ 离方法买点距离
                -c['up_cnt'], -(d.get('最高连板') or 0))  # 同层接近兜底

    passed.sort(key=sort_key)
    return passed, excluded


def overnight_block(prep, boards, coll):
    """第五章隔夜要点展示 + 竞价兑现核对。"""
    notes = prep.get('overnight_notes') or []
    if not notes:
        return ['隔夜消息见预备文件 overnight_notes（未写入）。竞价新涨停已计入对应板块助攻；一字加速与盘中拉板不追。']
    L = []
    L.append('**隔夜要点（08:30隔夜简报，已写入预备文件 overnight_notes）：**')
    for n in notes[:10]:
        if isinstance(n, dict):
            title = n.get('title') or ''
            text = n.get('text') or ''
            link = n.get('link') or ''
            line = '- **%s** %s' % (title, text)
            if link:
                line += '（[来源](%s)）' % link
        else:
            line = '- ' + str(n)
        L.append(line)
    L.append('')
    # 竞价兑现核对
    stock_res = {}
    for b in boards:
        for r in b['stocks']:
            stock_res[r['name']] = (b['sector'], r)
    idx = coll.get('indices') or {}
    idx_txt = '、'.join('%s%s' % (k, fmt_pct(v.get('open_pct'))) for k, v in idx.items())
    vers = []
    for n in notes:
        if not isinstance(n, dict):
            continue
        typ, stock, sec = n.get('type'), n.get('stock'), n.get('sector')
        if stock and stock in stock_res:
            sector, r = stock_res[stock]
            vers.append('%s 竞价开%s（%s）' % (stock, fmt_pct(r.get('pct')), r.get('judge')))
        elif sec:
            b = next((x for x in boards if x['sector'] == sec), None)
            if b:
                up = sum(1 for r in b['stocks'] if (r.get('pct') or 0) > 0)
                vers.append('%s 板块高开%d/%d只、一字助攻%d只' % (sec, up, len(b['stocks']), len(b['assist'])))
        elif typ == '指数' and idx_txt:
            vers.append('A股指数竞价%s' % idx_txt)
    vers = list(dict.fromkeys(vers))
    if vers:
        L.append('**隔夜要点竞价兑现核对：** ' + '；'.join(vers[:10]) + '。')
    L.append('')
    L.append('竞价新涨停已计入对应板块助攻；一字加速与盘中拉板不追。')
    return L


def build_facts(date_str, prep, coll, samples):
    """竞价判据包：三档采样过程、指数开盘、逐板块逐股竞价事实、情绪家数，结论交模型。"""
    boards = []
    phase = ((prep.get('emotion') or {}).get('状态') or '')
    for g in prep['groups']:
        b = eval_board_for_report(g, coll, samples, phase)
        boards.append({
            'sector': b.get('sector'),
            'expect': g.get('expect') or g.get('预案') or g.get('note'),
            'leader': (g.get('leader') or (g.get('stocks') or [{}])[0]).get('name') if g.get('stocks') else None,
            'assist_names': [('%s(%s)' % (x[0], x[1])) if isinstance(x, (list, tuple)) else str(x)
                             for x in (b.get('assist') or [])],
            'one_word_names': [r.get('name') for r in (b.get('stocks') or []) if r.get('one_word')],
            'stocks': [{'name': r.get('name'), 'pct': r.get('pct'), 'jump': r.get('jump'),
                       'judge': r.get('judge'), 'amount': r.get('amount'),
                       'one_word': r.get('one_word'), 'is_leader': r.get('is_leader'),
                       'expect': r.get('expect'),
                       '竞价下压': r.get('peak_drop'), '下压定性': r.get('drop_flag'),
                       '天量评级': (r.get('tianliang_quality') or None)}
                      for r in (b.get('stocks') or [])],
        })
    _opens = coll.get('opens') or {}
    stages = {}
    for name, v in ((samples or {}).get('stages') or {}).items():
        stages[name] = {
            'scheduled': v.get('scheduled_time'), 'actual': v.get('actual_time'),
            'elapsed_sec': v.get('elapsed_sec'), 'source_counts': v.get('source_counts'),
            'modules': v.get('modules'),
            'prices': [{'code': c, 'name': d.get('name'), 'pct': d.get('indicative_pct'),
                        # 竞价匹配量统一折成「万股」再交给模型：同花顺/腾讯原始为手、新浪为股，
                        # 不折单位会差 100 倍，抢筹量能判断会被直接误导
                        'matched_wan_gu': (round(d['matched_volume'] / 1e4, 2)
                                           if d.get('matched_volume') is not None else None),
                        'unmatched_wan_gu': (round(d['unmatched_volume'] / 1e4, 2)
                                             if d.get('unmatched_volume') is not None else None),
                        'matched_amount_yuan': d.get('matched_amount'),
                        'volume_ratio': d.get('volume_ratio'),
                        # 竞价昨量比例＝竞价匹配量÷前一日全天量（倍数），与"量比"不同源，只并列不互套阈值
                        'prev_vol_ratio': (_opens.get(c) or {}).get('prev_vol_ratio'),
                        'prev_vol_band': (_opens.get(c) or {}).get('prev_vol_band'),
                        'open_is_limit': (_opens.get(c) or {}).get('open_is_limit'),
                        'source': d.get('source')}
                       for c, d in (v.get('data') or {}).items()],
        }
    return {
        'date': date_str,
        'captured_at': coll.get('captured_at'),
        '取数时刻': coll.get('timeline') or {},
        '指数开盘': coll.get('indices'),
        '三档采样': stages,
        '一字口径': {
            '规则': '一字＝09:25撮合价==涨停价（撮合价即开盘价，09:25—09:30不再变动）；'
                    'fbt≤092515 只算触板，撮合价低于涨停价记"竞价虚封"，不计一字助攻',
            '拆分': (coll.get('auction_seal_split') or {}).get('counts'),
            '一字股': [x.get('name') for x in ((coll.get('auction_seal_split') or {}).get('one_word') or [])],
            '虚封股': [{'name': x.get('name'), 'open': x.get('open'), 'limit': x.get('limit_price'),
                        'gap_pct': x.get('gap_pct')}
                       for x in ((coll.get('auction_seal_split') or {}).get('broken') or [])],
        },
        '情绪家数': {
            '竞价涨停': coll.get('auction_limit_up_total'),
            '竞价一字(撮合价口径)': ((coll.get('auction_seal_split') or {}).get('counts') or {}).get('一字'),
            '竞价虚封(触板未封死)': ((coll.get('auction_seal_split') or {}).get('counts') or {}).get('虚封'),
            '竞价涨停(含盘中)': coll.get('limit_up_total'),
            '炸板': coll.get('limit_break_total'),
            '跌停': coll.get('limit_down_total'),
            '竞价跌停股': [x.get('name') if isinstance(x, dict) else x for x in (coll.get('limit_down') or [])],
        },
        '昨日情绪状态': (prep.get('emotion') or {}).get('状态'),
        '开盘价来源': coll.get('open_check'),
        '板块': boards,
        '观察单外新方向': [x.get('name') for x in (coll.get('offlist') or []) if isinstance(x, dict)][:10],
        '取数错误': coll.get('_errors'),
        '方法口径': {
            '买点唯一': '只认09:25竞价天量龙头抢筹上跳弱转强，其余一律无买点',
            '三档用途': '09:20看方向、09:24看承接、09:24:30看最后一致性；三档价差反映抢筹还是撤退',
            '量能单位': '匹配量一律折成「万股」、竞价成交额「元」；原始手/股不直接给判断（三源单位不同，差100倍）',
            '一字': '一字开盘且封单厚=透支，不接力；一字打开则看承接',
            '纪律': '未核实明说，不把未核实写成0；不改昨日复盘结论',
        },
    }


def build_report(date_str, prep, coll, samples, verdict=None):
    boards = []
    phase = ((prep.get('emotion') or {}).get('状态') or '')
    for g in prep['groups']:
        boards.append(eval_board_for_report(g, coll, samples, phase))
    boards.sort(key=lambda b: (-len(b['assist']), -b['super_cnt']))
    # 概念边界核对（2026-12-21 落地）：助攻股与组内成员是否同一个题材概念。
    # 只核对、不改助攻计数（用户定：竞价只核助攻同板块边界，权重低）。
    _cb_boundary = {}
    try:
        import concept_boards as _cb
        if date_str < _cb.CONCEPT_RELEASE:      # 闸门：生效日之前不核概念边界
            raise StopIteration
        _assist_map = {}
        for _b in boards:
            _assist_map[_b.get('sector')] = [x[0] if isinstance(x, (list, tuple)) else str(x)
                                             for x in (_b.get('assist') or [])]
        _cb_boundary = _cb.assist_boundary(prep.get('groups') or [], _assist_map,
                                           coll.get('date') or date_str)
        _n_same = sum(v.get('同源') or 0 for v in _cb_boundary.values())
        _n_diff = sum(v.get('不同源') or 0 for v in _cb_boundary.values())
        print('[概念边界] 助攻同源 %d 只、不同源 %d 只' % (_n_same, _n_diff))
    except StopIteration:
        pass
    except Exception as _e:
        print('[概念边界] 核对失败（不阻塞）：%s' % _e)
    checks, buy, total_assist = four_checks(coll, boards, prep, samples)
    # 仓位
    if not buy:
        position = '0'
        first = '放弃，无买点，仓位0'
    else:
        n = max((len(b['assist']) for b in boards), default=0)
        position = POSITION_MAP.get(min(n, 3), '30%')
        first = '做，有买点，仓位%s' % position
    global GATE
    GATE = model_gate.Gate('auction', date_str)
    GATE.load()
    _oc = coll.get('open_check') or {}
    _ev = {'date': date_str, '取数时刻': coll.get('timeline') or {}, '开盘价来源': {'checked': _oc.get('checked'), 'match': _oc.get('match'),
                                          'fallback': _oc.get('fallback'),
                                          'fallback_pct': _oc.get('fallback_pct'),
                                          'large_fallback': _oc.get('large_fallback'),
                                          'note': _oc.get('note')},
           '指数开盘': {k: v.get('open_pct') for k, v in (coll.get('indices') or {}).items()},
           '竞价涨停': coll.get('auction_limit_up_total'), '涨停': coll.get('limit_up_total'),
           '炸板': coll.get('limit_break_total'), '跌停': coll.get('limit_down_total'),
           '结论': first}
    L = []
    L.append('# %s竞价结论：%s（09:25 撮合价口径）' % (date_str, first))
    L.append('')
    L.append('> 方法推演学习，不构成投资建议。')
    L.append('')
    L.append('**%s。** %s竞价结论（%s抓取）' % (first, date_str, coll.get('captured_at', '').split(' ')[-1] or '09:25:15'))
    L.append('')
    # 第一章
    L.append('## 竞价盘面')
    L.append('')
    # 取数时刻（2026-12-19 新增）：三池必须在 09:25:15 前落袋，否则首封判定口径被推迟
    _tl = coll.get('timeline') or {}
    if _tl:
        _start, _pool_t = _tl.get('起跑时刻'), _tl.get('三池完成时刻')
        _note = '' if str(_start or '').startswith('09:25') else \
            '（本次起跑不在 09:25 时段，属测试复跑，两个钟点只证明先后顺序，不代表实盘落袋时刻）'
        L.append('- 取数时刻：起跑 %s → 三池落袋 %s（用时 %s ms，其中读预备文件 %s ms）／开盘价取齐 %s ms%s。' % (
            _start or '未核实', _pool_t or '未核实', _tl.get('三池完成_ms'),
            _tl.get('读预备_ms'), _tl.get('开盘价批量完成_ms') or _tl.get('开盘价完成_ms'), _note))
        L.append('- 判定口径：竞价涨停＝首次封板时间不晚于 **09:25:15**（`fbt ≤ 092515`）；'
                 '三池越早落袋，刚封板的那几只越不容易漏。')
        _st = coll.get('scan_status')
        if _st == 'done':
            L.append('- 扫描补写：复盘外异动＋概念板块层已完成（%s，用时 %s ms），与三池落盘解耦。' % (
                coll.get('scan_at') or '时刻未记录', coll.get('scan_ms')))
        elif _st == 'pending':
            L.append('- 扫描补写：**后台未完成（本次未核实）**——复盘外异动与概念板块层两段留空，'
                     '三池/指数/开盘价不受影响。')
        elif _st == 'failed':
            L.append('- 扫描补写：**失败（未核实）**，原因见 prep/scan_*.log。')
        L.append('')
    idx_desc = []
    for name, v in coll.get('indices', {}).items():
        if v.get('open'):
            idx_desc.append('%s%.2f点开%s' % (name, v['open'], fmt_pct(v['open_pct'])))
        else:
            idx_desc.append('%s未核实' % name)
    lu_names = '、'.join('%s%d板' % (x['name'], x.get('lbc') or 1) for x in coll.get('auction_limit_up', [])[:8])
    ld_names = '、'.join(x['name'] for x in coll.get('limit_down', [])[:5])
    L.append('%s；竞价涨停%d只（%s），竞价一字跌停约%d只（%s）。封板率%.0f%%（涨停%d/炸板%d）。' % (
        '；'.join(idx_desc), coll.get('auction_limit_up_total', 0), lu_names or '未核实',
        coll.get('limit_down_total') or 0, ld_names or '未核实',
        (coll.get('limit_up_total', 0) / max(coll.get('limit_up_total', 0) + coll.get('limit_break_total', 0), 1)) * 100,
        coll.get('limit_up_total', 0), coll.get('limit_break_total', 0)))
    L.append('')
    L.append(GATE.ask('a1_盘面定性', '竞价盘面',
        '竞价盘面说明什么：指数与竞价涨停/跌停结构是修复还是退潮加剧，集合竞价的方向在哪',
        evidence=_ev, hint='只解读竞价时点的结构，不预测全天；数据未核实就说未核实'))
    L.append('')
    # 昨日情景预案（收盘第十四章写的 A/B/C）：竞价只做对号，不改写预案
    _sc = (prep.get('scenarios') or {})
    if _sc:
        L.append('## 昨日情景预案（收盘第十四章定稿·只对号不改写）')
        L.append('')
        for _k, _lab in (('A', '强化·情绪修复主线强化'), ('B', '分化·分化震荡'), ('C', '退潮·退潮走弱')):
            if _sc.get(_k):
                L.append('- **情景%s（%s）**：%s' % (_k, _lab, _sc[_k]))
        L.append('')
        L.append(GATE.ask('a2_情景对号', '昨日情景预案',
            '今天竞价实际落到哪个情景？对上几条触发条件、错在哪条',
            evidence=dict(_ev, 情景=_sc,
                          四条=[{'条': c[0], '过拦': c[1], '说明': c[2]} for c in checks]),
            hint='只对号不改写预案：先点名落到 A/B/C 哪个，再逐条对触发条件（情绪/主线/抢筹/一字助攻只数），'
                 '错在哪条要点名；预案失效就写"今日预案重写"，不硬套'))
        L.append('')
    # 第二章
    L.append('## 昨日观察单核对')
    L.append('')
    for bx in boards:
        assist_desc = '一字助攻%d只' % len(bx['assist'])
        if bx['assist']:
            assist_desc += '（%s）' % '、'.join('%s%s' % (n, bd) for n, bd in bx['assist'])
        segs = []
        for r in bx['stocks']:
            segs.append('%s%s元%s（%s）**%s**' % (
                r['name'], r['price'], fmt_pct(r['pct']), r['reason'], r['judge']))
        L.append('**%s：%s。** %s。%s' % (bx['title'], assist_desc, '；'.join(segs), '**%s。**' % bx['summary']))
        _bi = (_cb_boundary or {}).get(bx['title']) or {}
        if _bi.get('不同源'):
            _bad = '、'.join('%s（%s）' % (r['name'], '、'.join((r.get('概念') or [])[:3]) or '概念未核实')
                            for r in _bi['助攻'] if r.get('结论') == '不同源')
            L.append('   概念边界：**%s** 与组内成员不同概念（组内概念：%s）——助攻仍计数，但不计入主线同源，'
                     '只当资金beta看。' % (_bad, '、'.join((_bi.get('组内概念') or [])[:5]) or '未核实'))
        L.append('')
    L.append(GATE.ask('a2_核对解读', '昨日观察单核对',
        '逐板块给一句结论：该板块今天是延续、分化还是退，谁最值得跟、谁该放弃',
        evidence=dict(_ev, 概念边界核对=_cb_boundary,
                   板块=[{'板块': bx['title'], '一字助攻': len(bx['assist']),
                                '脚本小结': bx['summary'],
                                '个股': [{'name': r['name'], 'pct': r['pct'], 'judge': r['judge'],
                                          '下压': r.get('peak_drop')} for r in bx['stocks']][:10]}
                               for bx in boards]),
        hint='个股判定与过拦已由脚本给出，你只做板块级归纳与取舍'))
    L.append('')
    # 第三章（desc 已含"拦/过"结论，不重复拼接）
    L.append('## 四条核对')
    L.append('')
    for name, passed, desc in checks:
        L.append('**%s：** %s' % (name, desc))
        L.append('')
    L.append(GATE.ask('a3_四条解读', '四条核对',
        '把情绪/主线/抢筹/助攻四条串成一句：今天到底能不能做，卡在哪一条',
        evidence=dict(_ev, 四条=[{'条': c[0], '过拦': c[1], '说明': c[2]} for c in checks]),
        hint='过/拦与仓位由脚本算，你写卡点与理由；不得改仓位数字'))
    L.append('')
    # 第四章
    # 模型竞价评定
    if isinstance(verdict, dict):
        L.append('## 竞价评定（模型）')
        L.append('')
        if verdict.get('emotion'):
            L.append('**情绪定性**：%s' % verdict['emotion'])
        if verdict.get('checks'):
            L.append('**四条核对**：%s' % verdict['checks'])
        for vb in (verdict.get('boards') or []):
            L.append('- **%s**（%s）：%s' % (vb.get('sector'), vb.get('verdict'), vb.get('detail')))
        if verdict.get('first_risk'):
            L.append('**最大风险**：%s' % verdict['first_risk'])
        if verdict.get('advice'):
            L.append('**09:30后观察重点**：%s' % verdict['advice'])
        L.append('')
    L.append('## 竞价备选排序（只看竞价，最多3个）')
    L.append('')
    L.append('正式结论仍为%s。以下只是按竞价当时信息排出的优先备选，不等于方法内买点。' % first)
    L.append('')
    passed, excluded = select_backup_boards(boards)
    if buy:
        # 正式结论是买入：第1备选必须是实际买入的板块与龙头
        buy_boards = [c for c in passed if any(r['jump'] and r['jump'] >= 5 for r in c['b']['stocks'])]
        if buy_boards:
            c0 = buy_boards[0]
            passed = [c0] + [c for c in passed if c is not c0]
    ranked = passed[:3]
    if excluded:
        L.append('**未过门槛（不选）：** %s。' % '；'.join('%s——%s' % (s, r) for s, r in excluded))
        L.append('')
    if not ranked:
        L.append('无符合条件的备选。')
        L.append('')
    for i, c in enumerate(ranked, 1):
        bxb, bl = c['b'], c['leader']
        assist_desc = '%d只' % len(bxb['assist'])
        if bxb['assist']:
            assist_desc += '（%s）' % '、'.join('%s%s' % (n, bd) for n, bd in bxb['assist'])
        d = bxb.get('prior_detail') or {}
        hits = sum([bool((d.get('最大5日涨幅') or 0) >= 50),
                    bool((d.get('首板助攻') or 0) >= 2),
                    bool((d.get('最高连板') or 0) >= 3)])
        reason_in = '龙头%s可交易、开%s（%s）；一字助攻%s；板块高开%d/%d只（含低位助攻%d只）；主线三条过%d' % (
            bl['name'], fmt_pct(bl['pct']), bl['judge'], assist_desc,
            c['up_cnt'], len(bxb['stocks']), c['low_up'], hits)
        if c['alt_note']:
            reason_in = c['alt_note'] + '；' + reason_in
        miss = []
        for name, ok, desc in checks[:3]:
            if not ok:
                miss.append('%s拦' % name)
        if not any(r['jump'] and r['jump'] >= 5 for r in bxb['stocks']):
            miss.append('末段上跳未达5点/非天量龙头弱转强')
        else:
            pass
        reason_bad = '、'.join(miss) if miss else '四条核对全过'
        L.append('**第%d备选：%s**，备选龙头%s开%s元%s。入榜依据：%s。未买原因：%s。' % (
            i, bxb['sector'], bl['name'], bl['price'], fmt_pct(bl['pct']), reason_in, reason_bad))
        L.append('')
    # 第五章
    L.append(GATE.ask('a4_排序理由', '竞价备选排序',
        '给出备选排序的理由：为什么这个板块/这只股排前面，为什么不买',
        evidence=dict(_ev, 备选=[{'板块': c['b'].get('sector'), '龙头': (c.get('leader') or {}).get('name'),
                                '一字助攻': len(c['b'].get('assist') or []),
                                '超预期只数': c['b'].get('super_cnt'),
                                '不匹配只数': c['b'].get('super_nomatch'),
                                '个股': [{'name': r['name'], 'pct': r['pct'], 'judge': r['judge']}
                                       for r in (c['b'].get('stocks') or [])][:6]}
                               for c in (passed or [])][:3]),
        hint='排序按三门槛四层，不要凭感觉；不买的要写明缺哪一条'))
    L.append('')
    L.append('## 其他观察')
    L.append('')
    L.extend(overnight_block(prep, boards, coll))
    L.append('')
    off = coll.get('offlist') or {}
    off_items = off.get('items') or []
    if not off:
        L.append('**复盘外竞价异动扫描：未核实**（后台扫描未回写，本次不判定新方向，不作为遗漏处理）。')
        L.append('')
    # 复盘外新方向候选（动态视角：不只盯昨日复盘的板块）
    nds = off.get('new_dirs') or []
    if nds:
        segs = []
        for d in nds[:5]:
            bits = ['%d只' % d['cnt'], '最高%s %s' % (d['leader'], fmt_pct(d['max_pct']))]
            if d.get('yideng'):
                bits.append('含竞价一字%d只' % d['yideng'])
            if d.get('raw_industries'):
                bits.append('/'.join(d['raw_industries']))
            bits.append('昨日主线内扩散' if d.get('in_main') else '复盘外新方向')
            segs.append('**%s**（%s）' % (d['industry'], '，'.join(bits)))
        L.append('**复盘外新方向候选（同行业≥2只，且含竞价一字或高开≥5个点）：** '
                 + '；'.join(segs) + '。')
        L.append('')
        L.append('这是昨日复盘板块池之外的动态线索：只看竞价强度与板块聚集度，不进观察单、不给买点，次日复盘再定是否升格为正式板块。')
        L.append('')
    if off_items:
        segs = []
        for it in off_items[:8]:
            bits = [fmt_pct(it.get('open_pct'))]
            if it.get('y_text'):
                bits.append(it['y_text'])
            if it.get('concept'):
                bits.append(it['concept'] + '·主线内')
            elif it.get('industry'):
                bits.append(it['industry'] + '·复盘外')
            else:
                bits.append('行业未核实')
            segs.append('**%s** %s（%s）' % (it['name'], it['label'], '，'.join(bits)))
        L.append('**复盘外竞价异动（全市场扫描%s只，剔除昨日复盘名单后按知识规则筛出%d只）：** %s。' % (
            off.get('scanned'), len(off_items), '；'.join(segs)))
        L.append('')
        L.append('以上为复盘名单之外的竞价线索（非「昨日观察单」），未过四条核对，仅观察、不构成买点。')
        L.append('')
    # 概念板块层（东财板块列表 + 涨停股所属板块反查）
    bo = coll.get('boards') or {}
    if bo.get('ok'):
        lu_rank = bo.get('by_lu') or []
        pct_rank = bo.get('by_pct') or []
        # 旧落盘文件没有 source 字段：代码前缀兜底判定（gn_＝新浪集团板块，BK＝东财板块）
        _src = bo.get('source')
        if not _src:
            _codes = [str(x.get('code') or '') for x in (lu_rank + pct_rank)]
            _src = 'sina' if any(c.startswith('gn_') for c in _codes) else 'eastmoney'
        _lab = '东财概念板块' if _src == 'eastmoney' else '新浪板块·东财不可达兜底，非东财口径'
        if _src == 'eastmoney' and bo.get('via') == 'datacenter-web':
            _lab += '·datacenter-web 通道'
        if lu_rank:
            segs = []
            for x in lu_rank[:4]:
                bits = ['%d只涨停' % x['lu_cnt'], '最高%d板' % x['max_lbc']]
                if x.get('pct') is not None:
                    bits.append('板块%s' % fmt_pct(x['pct']))
                bits.append('新方向·观察单外' if x.get('new_direction') else '观察单内')
                segs.append('**%s**（%s）' % (x['name'], '，'.join(bits)))
            L.append('**概念板块涨停家数前列（%s）：** %s。' % (_lab, '；'.join(segs)))
            L.append('')
        if pct_rank:
            L.append('**板块涨幅前列（%s）：** %s。' % (_lab, '；'.join(
                '%s %s%s' % (b(x['name']), fmt_pct(x['pct']),
                             '（涨停%d只）' % x['lu_cnt'] if x.get('lu_cnt') else '')
                for x in pct_rank[:5])))
            L.append('')
        pool = bo.get('pool') or []
        if pool:
            L.append('**板块级备选（梯队证据齐：≥2只涨停且出现2板以上）：** %s。这类是板块层已成形、但今日竞价尚未给出个股买点的方向，列入备选观察。' % '；'.join(
                '%s%d只/最高%d板%s' % (b(x['name']), x['lu_cnt'], x['max_lbc'],
                                    '·观察单内' if x.get('in_watch') else '·观察单外新方向')
                for x in pool))
            L.append('')
        L.append('板块层口径：板块扫描只认东财概念榜（来源＝%s）；涨停家数由「当日竞价涨停股→所属板块」反查累计，'
                 '同一只票可计入多个概念板块，不做加总%s' % (
                     _lab, ('；本日 push2 被网关拦 503，改走 datacenter-web 同源报表，板块代码 BK 与涨跌幅同口径，'
                            '该通道无涨跌家数与领涨股，故榜单里领涨股一栏留空。')
                     if _src == 'eastmoney' and bo.get('via') == 'datacenter-web'
                     else ('' if _src == 'eastmoney' else '**本次为兜底源，板块名与家数不可与东财口径混用。**')))
        L.append('')
    # 第六章
    L.append(GATE.ask('a5_重点关注', '重点关注',
        '列出今天真正要盯的 2-3 只与放弃的，各给一句理由和触发条件',
        evidence=dict(_ev),
        hint='只写竞价可观测的触发条件（上跳点数/一字数/开盘第一笔）；竞价不引用百日新高池'))
    L.append('')
    L.append('## 重点关注')
    L.append('')
    vf = (verdict or {}).get('focus') if isinstance(verdict, dict) else None
    if isinstance(vf, dict) and (vf.get('board') or vf.get('stocks')):
        if vf.get('board'):
            L.append('**板块级**：%s' % vf['board'])
        if vf.get('stocks'):
            L.append('**个股级**：%s' % vf['stocks'])
        if vf.get('mainline'):
            L.append('**主线内与买点**：%s' % vf['mainline'])
        L.append('')
        L.append('---')
        L.append('')
        L.append('*方法推演学习，不构成投资建议。*')
        return '\n'.join(L)
    top = passed[0]['b'] if passed else None
    if top:
        L.append('**板块级：** %s（一字助攻%d只、超预期%d只）为竞价最强梯队，%s。' % (
            top['sector'], len(top['assist']), top['super_cnt'],
            '但需确认主线天量龙头弱转强' if not buy else '符合买点，重点执行'))
    sup = [(b['sector'], r['name'], r['jump']) for b in boards for r in b['stocks'] if r['judge'] == '超预期']
    if sup:
        L.append('**个股级：** %s，均需确认是否天量龙头弱转强后再定。' % '、'.join(
            '%s %s%s' % (name, '上跳%.1f点' % j if j else '', '') for _, name, j in sup[:5]))
    cau = [(b['sector'], r['name'], r['pct']) for b in boards for r in b['stocks'] if r['judge'] == '谨慎符合预期']
    if cau:
        L.append('**谨慎符合预期（2-3点诱多风险区）：** %s；不加仓，等开盘第一笔向上并拉升5个点再定，极限三成。' % '、'.join(
            '%s %s开%s' % (sec, name, fmt_pct(pct)) for sec, name, pct in cau[:5]))
    L.append('**主线内符合预期：** 见第二章「符合预期」标的；%s。' % ('无买点，休息等情绪与抢筹信号' if not buy else '按仓位执行'))
    L.append('')
    L.append('---')
    L.append('')
    L.append('*方法推演学习，不构成投资建议。*')
    return _finish(L)


def eval_board_for_report(g, coll, samples, phase=''):
    """复用 analyze_board（在 report 内部实现，避免循环依赖）。"""
    return analyze_board(g, coll, samples, phase)


# 把 analyze_board 定义在下面（report 内部）
def analyze_board(g, coll, samples, phase=''):
    sector = g['sector']
    opens = coll.get('opens', {})
    assist = []
    stock_results = []
    super_cnt = 0
    super_nomatch = 0
    stocks_sorted = sorted(g['stocks'], key=lambda s: -_prior.lianban(s.get('prior_state')))
    leader = stocks_sorted[0]['name'] if stocks_sorted else None
    idx_low = sum(1 for v in (coll.get('indices') or {}).values() if (v.get('open_pct') or 0) < 0)
    # 第一遍：判定一字涨停/一字跌停（先算全，供个股预期匹配度与备选排序使用）
    one_word_map = {}
    one_word_down_map = {}
    for s in stocks_sorted:
        ths = s.get('thscode') or ds.to_thscode(s['code'])
        o = opens.get(ths, {})
        price, prev = o.get('open'), (o.get('prev_close') or s.get('prior_close'))
        is_ow, is_dw = False, False
        if price and prev:
            limit_price = round(prev * (1 + s.get('limit_pct', 10) / 100.0), 2)
            limit_down_price = round(prev * (1 - s.get('limit_pct', 10) / 100.0), 2)
            is_ow = abs(price - limit_price) < 0.02
            is_dw = abs(price - limit_down_price) < 0.02
        one_word_map[ths] = is_ow
        one_word_down_map[ths] = is_dw
        if is_ow and s['name'] != leader:
            prior_lbc = _prior.lianban(s.get('prior_state'))
            bd = ('%d板' % (prior_lbc + 1)) if prior_lbc > 0 else '首板'
            assist.append((s['name'], bd))
    for s in stocks_sorted:
        name = s['name']
        ths = s.get('thscode') or ds.to_thscode(s['code'])
        o = opens.get(ths, {})
        open_pct = o.get('open_pct')
        price = o.get('open')
        one_word = one_word_map.get(ths, False)
        is_leader = (name == leader)
        jump, jsrc = calc_jump(samples, ths, open_pct)
        # 竞价下压：竞价窗口内最高指示价涨幅 − 最终开盘涨幅（≥3点=出货信号，一票否决）
        drop, peak, dnote = signals.peak_drop(samples, ths, open_pct)
        is_drop, dlabel = signals.peak_drop_flag(drop)
        judge, reason, matched = judge_stock(open_pct, jump, s.get('expectation', ''), one_word,
                                             _prior.as_dict(s.get('prior_state')), assist_cnt=len(assist), phase=phase)
        if is_drop:
            reason = '%s｜%s：%s' % (reason, dlabel, dnote)
        if judge == '超预期':
            if matched:
                super_cnt += 1
            else:
                super_nomatch += 1
        price_s = ('%.2f' % price) if price else '—'
        ps = _prior.as_dict(s.get('prior_state'))
        stock_results.append({
            'name': name, 'price': price_s, 'pct': open_pct,
            'judge': judge, 'reason': reason, 'jump': jump,
            'peak_drop': drop, 'drop_flag': dlabel, 'peak_pct': peak,
            'one_word': one_word, 'is_leader': is_leader, 'matched': matched,
            'lbc': ps.get('连板数') or 0, 'broken': bool(ps.get('断板')),
            'tianliang': bool(ps.get('天量')),
            'tianliang_quality': ps.get('天量评级'),
            'one_word_down': one_word_down_map.get(ths, False),
        })
    if super_cnt >= 2 and len(assist) >= 1:
        summary = '板块龙头、梯队、低位助攻一起强，超预期'
    elif super_cnt >= 1:
        summary = '个股超预期但板块联动不足'
    elif super_nomatch >= 1:
        summary = '个股超高开但助攻不匹配（防高开透支），板块联动不足'
    elif len(assist) >= 2:
        summary = '一字助攻充分但个股承接分化'
    else:
        low_cnt = sum(1 for r in stock_results if r['judge'] == '低于预期')
        summary = '全组普遍低于预期，梯队转弱' if low_cnt >= len(stock_results) * 0.6 else '梯队延续但无突出超预期'
    return {
        'sector': sector, 'title': g['title'], 'assist': assist,
        'stocks': stock_results, 'super_cnt': super_cnt, 'super_nomatch': super_nomatch,
        'summary': summary,
        'prior_detail': g.get('_detail', {}),
    }


def main():
    ap = argparse.ArgumentParser(description='生成竞价结论报告')
    ap.add_argument('--date', default=datetime.date.today().strftime('%Y-%m-%d'))
    ap.add_argument('--no-email', action='store_true', help='只生成报告不发邮件')
    ap.add_argument('--scan-wait', type=float, default=20.0,
                    help='等后台两处扫描补写的秒数，超时则该段写未核实（默认 20）')
    ap.add_argument('--facts-out', help='判据包输出路径')
    ap.add_argument('--verdict-json', help='模型竞价评定 JSON（旧接口，第四章用）')
    ap.add_argument('--verdict', help='模型判定闸门 JSON（判定请求单答案）')
    ap.add_argument('--out', help='输出路径（回测用，避免覆盖正式报告）')
    args = ap.parse_args()
    prep, coll, samples = load_inputs(args.date, scan_wait=args.scan_wait)
    if not coll:
        print('错误：缺少终态数据，请先运行 auction.py collect')
        sys.exit(1)
    missing = check_alignment(prep, coll)
    if missing:
        print('错误：预备文件有 %d 只股票不在终态抓取里（名单版本错位），报告会大量误报未核实。' % len(missing))
        print('  缺：%s' % '、'.join(missing[:10]))
        print('  请用当前预备文件重新运行：python3 auction.py collect --date %s' % args.date)
        sys.exit(1)
    facts = build_facts(args.date, prep, coll, samples)
    fp = args.facts_out or os.path.join(PREP_DIR, 'auction_facts_%s.json' % args.date)
    json.dump(facts, open(fp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('[判据包]', fp)
    verdict = None
    if args.verdict_json:
        verdict = json.load(open(args.verdict_json, encoding='utf-8'))
        print('[模型评定] 已注入', os.path.basename(args.verdict_json))
    if args.verdict:
        pass  # 闸门在 build_report 内已按默认路径加载，这里保留手工指定入口
    report = build_report(args.date, prep, coll, samples, verdict)
    # 判定没做完就发的这一版，明确标成"中间版"，避免和稍后的判定版混在一起（2026-12-21 用户反馈：早上收到两封分不清）
    _cover = {}
    try:
        _cover = GATE.summary() or {}
    except Exception:
        _cover = {}
    _pending = int(_cover.get('待判定') or 0)
    if _pending > 0:
        _banner = ('> ⚠️ **中间版（未经模型判定）**：判定 %s/%s，还差 %s 点。稍后会出判定版，**以判定版为准**，本版只当取数快照看。\n'
                   % (_cover.get('已由模型判定'), _cover.get('判定点'), _pending))
        _lines = report.split('\n')
        _lines.insert(1, '')
        _lines.insert(2, _banner)
        report = '\n'.join(_lines)
    jf, mf = GATE.save_request()
    if jf:
        print('[判定请求单]', mf)
        print('[判定覆盖]', GATE.summary())
    os.makedirs(REPORT_DIR, exist_ok=True)
    fp = args.out or os.path.join(REPORT_DIR, '%s竞价结论.md' % args.date)
    open(fp, 'w', encoding='utf-8').write(report)
    print('[报告生成]', fp)
    print(report.split('\n')[0])
    if not args.no_email and os.environ.get('JINGJIA_NO_EMAIL') != '1':
        try:
            from common import mailer
            terms = ['超预期', '符合预期', '低于预期', '未核实', '准主线观察', '放弃', '无买点']
            for g in prep.get('groups', []):
                terms.append(g.get('sector', ''))
                for st in g.get('stocks', []):
                    terms.append(st.get('name', ''))
            first_line = report.split('\n')[0].replace('# ', '').strip()
            if _pending > 0:
                first_line += '（中间版·待判定）'

            mailer.send_report_email(first_line or ('%s竞价结论' % args.date), report, bold_terms=terms)
        except Exception as e:
            print('[邮件] 跳过:', e)


if __name__ == '__main__':
    main()
