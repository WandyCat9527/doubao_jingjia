"""纯计算信号层（2026-12-19 按学习笔记 08 的对账结论新增）。

四个信号全部是纯函数：不联网、不读盘、不依赖其它模块，可单独自检。
口径出处（学习笔记 04/03）：
  1) 一个合格一字助攻 ≈ 3 个点高开；高开越高需要的助攻越多，不足即"德不配位"。
  2) 竞价下压 = 竞价期间最高指示价涨幅 − 最终开盘涨幅；≥3 个点视为精锐出货信号。
  3) 天量评级：换手 ≥20% 为优质天量，<8% 说明死筹未出，质量打折。
  4) 逃逸缺口：昨日一字加速，今日只要不是一字，即为落袋信号。

设计原则：本模块只产出"标签 + 说明"，不改任何既有阈值与主口径；
调用方决定是否用它拦/加注。
"""


def assist_match(open_pct, assist_cnt, per_assist=3.0):
    """高开匹配度校验。

    参数
        open_pct    : 个股开盘涨幅（%）
        assist_cnt  : 该板块当日合格一字助攻数量（只）
        per_assist  : 一个助攻折算的高开点数（原文：一个助攻量化的威力大概 3 个点）

    返回 dict: level / need / ok / label / note
        level : '≥9点' '6-7点' '4-5点' '2-3点' '平开' '低开' '未核实'
        ok    : 高开是否被助攻数量支撑（None 表示该档无需助攻，不构成不匹配）
    """
    if open_pct is None:
        return {'level': '未核实', 'need': None, 'ok': None,
                'label': '未核实', 'note': '开盘价未取到，不做匹配度判定'}
    a = int(assist_cnt or 0)
    if open_pct >= 9:
        level, need = '≥9点', 3
    elif open_pct >= 6:
        level, need = '6-7点', 2
    elif open_pct >= 4:
        level, need = '4-5点', 1
    elif open_pct >= 2:
        level, need = '2-3点', 0
    elif open_pct >= 0:
        level, need = '平开', 0
    else:
        level, need = '低开', 0

    if need == 0:
        if level == '2-3点':
            return {'level': level, 'need': 0, 'ok': None, 'label': '无需助攻但警惕诱多',
                    'note': '2-3点无需助攻，需开盘第一笔向上且拉升5个点才确认'}
        if level == '平开':
            return {'level': level, 'need': 0, 'ok': None, 'label': '平开·不及预期',
                    'note': '核心龙头平开为严重不及预期'}
        return {'level': level, 'need': 0, 'ok': None, 'label': '低开·不及预期',
                'note': '低开不参与，持仓按止损处理'}

    if a >= need:
        return {'level': level, 'need': need, 'ok': True, 'label': '匹配',
                'note': '高开%.1f%%由%d只一字助攻支撑（需%d只）' % (open_pct, a, need)}
    lack = max(need - a, 0)
    return {'level': level, 'need': need, 'ok': False, 'label': '德不配位·卖点',
            'note': '高开%.1f%%需≥%d只一字助攻，实有%d只，缺%d只（折合约%.1f点）——竞价先砸一半'
                    % (open_pct, need, a, lack, lack * per_assist)}


def peak_drop(samples, thscode, open_pct, stages=('0920', '0924', '092430')):
    """竞价下压幅度 = 竞价窗口内最高指示价涨幅 − 最终开盘涨幅。

    只认真实发生在竞价窗口（09:15~09:25）的档位；盘中补采的档位一律作废，
    宁可不判定也不编造竞价轨迹。

    返回 (drop, peak_pct, note)；无法判定时 (None, None, 原因)。
    """
    if open_pct is None:
        return None, None, '开盘涨幅未取到'
    if not isinstance(samples, dict):
        return None, None, '无三档采样'
    peak, used = None, []
    for st_key in stages:
        st = ((samples.get('stages') or {}).get(st_key) or {})
        d = (st.get('data') or {}).get(thscode) or {}
        if not d:
            continue
        actual = st.get('actual_time') or ''
        try:
            t = actual.split(' ')[1]
            hh, mm = int(t.split(':')[0]), int(t.split(':')[1])
            in_window = (hh == 9 and mm <= 25)
        except Exception:
            in_window = False
        if not in_window:
            continue
        p = d.get('indicative_pct')
        if p is None:
            continue
        used.append('%s档%.1f' % (st_key, p))
        if peak is None or p > peak:
            peak = p
    if peak is None:
        return None, None, '竞价窗口内无有效档位（盘中补采作废）'
    return round(peak - open_pct, 2), round(peak, 2), '竞价最高%s%%，开盘%s%%，轨迹：%s' % (
        peak, open_pct, '、'.join(used))


def peak_drop_flag(drop, threshold=3.0):
    """下压是否达到一票否决线。返回 (is_drop, label)。"""
    if drop is None:
        return None, '未核实'
    if drop >= threshold:
        return True, '竞价下压·出货信号'
    if drop >= 1.5:
        return False, '竞价小幅回落·观察'
    return False, '竞价无下压'


def tianliang_grade(vol_ratio5, turnover=None, vol_ratio_prev=None,
                    tianliang_ratio=1.5, beitianliang_ratio=1.9,
                    turnover_good=20.0, turnover_poor=8.0):
    """天量评级：把"是不是天量"升级成"天量质量如何"。

    参数
        vol_ratio5     : 当日量 / 前5日均量（≥tianliang_ratio 视为天量）
        turnover       : 当日换手率（%），来自涨停池 hs 字段，可缺
        vol_ratio_prev : 当日量 / 前一交易日量（≥beitianliang_ratio 视为倍天量）

    返回 dict: tianliang / beitianliang / quality / note
        quality: '优质天量' | '一般天量' | '天量打折(死筹未出)' | '倍天量' 组合在 note 里
    """
    is_tian = bool(vol_ratio5 is not None and vol_ratio5 >= tianliang_ratio)
    is_bei = bool(is_tian and vol_ratio_prev is not None and vol_ratio_prev >= beitianliang_ratio)
    if not is_tian:
        return {'tianliang': False, 'beitianliang': False, 'quality': None,
                'note': '非天量（量比5日%s）' % (vol_ratio5 if vol_ratio5 is not None else '未核实')}
    if turnover is None:
        quality, extra = '天量(换手未核实)', '换手未取到，质量待定'
    elif turnover >= turnover_good:
        quality, extra = '优质天量', '换手%.1f%%≥20%%，人气充分、筹码真换手' % turnover
    elif turnover >= turnover_poor:
        quality, extra = '一般天量', '换手%.1f%%在8%%~20%%，需看次日承接' % turnover
    else:
        quality, extra = '天量打折(死筹未出)', '换手仅%.1f%%<8%%，多为死筹，是悬在多头的利剑' % turnover
    if is_bei:
        extra += '；且为倍天量（量为此前一日%.2f倍），洗盘更充分' % vol_ratio_prev
    return {'tianliang': True, 'beitianliang': is_bei, 'quality': quality, 'note': extra}


def escape_gap(prior_one_word, today_one_word, prior_lbc=None):
    """逃逸缺口：昨日一字加速，今日只要不是一字 → 落袋为安。

    返回 (hit, note)
    """
    if not prior_one_word:
        return False, ''
    if today_one_word:
        return False, '昨日一字、今日仍一字，加速未完'
    lbc = ('%d板' % prior_lbc) if prior_lbc else '一字'
    return True, '昨日%s、今日非一字——逃逸缺口，落袋为安信号' % lbc


def diliang_flag(vol_ratio5, prior_one_word=False, one_word_today=False):
    """一字地量：连续缩量到极致的一字/连板，是按钮高发区（资料：坚决不接力）。

    只在"昨日一字 或 今日一字"且量比5日<1.0 时成立；返回 (hit, note)。
    """
    if not (prior_one_word or one_word_today):
        return False, ''
    if vol_ratio5 is None:
        return False, ''
    if vol_ratio5 < 1.0:
        return True, '一字地量（量比5日%.2f）·按钮高发区，坚决不接力' % vol_ratio5
    return False, ''
