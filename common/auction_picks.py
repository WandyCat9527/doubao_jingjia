"""竞价备选候选（draft）生成器 —— 给收盘复盘第十二章结账用。

为什么要有它：第十二章验证的是**当日 09:25 竞价备选**，但原来没有任何脚本产出这份备选记录，
所以每个交易日收盘时这一章只能写"未核实"。12-18 是靠对端起点数据包补的，12-21 起必须由我方
自己产出，链路就是：竞价采集 collect_<date>.json → 本模块 → auction_picks_<date>.draft.json
→（模型定稿）auction_picks_<date>.json → 收盘第十二章读取结账。

分工：**脚本只出候选与硬指标，排序和"离买点最近"这类判断由模型定稿。**
本模块输出的 draft 里所有排序都带 eligible/blocked 标记和理由，模型可以改，但不能绕过硬规则。

硬规则（来自 12-18 三个备选全错的教训，用户已确认）：
  1. 一字助攻 **0 只 → 不进备选**（12-18 第 3 名房地产开发 0 只仍被排进来，收盘板块 4 只跌停）；
  2. 一字助攻 **1 只 → 只能标"观察"，不得称"离买点最近"**（第 1 名汽车零部件 1 只排第一，收盘 -2.95%）；
  3. 一字助攻 ≥2 只才允许排进"可看"档，且仍需满足龙头竞价可交易（未一字加速）。
排序：一字助攻只数 → 竞价涨停家数 → 最高板 → 板块竞价涨幅。
一字判定（2026-12-20 用户定版，见 common/volref.py）：
  - 必要条件：first_seal ≤ 092500（竞价就封死）；
  - 充分条件：**09:25 撮合价 == 涨停价**（撮合价即当日开盘价，09:25—09:30 不再变动）。
    触板但撮合价低于涨停价的记"竞价虚封"，**不计一字助攻**（学习资料 `595` 赣能 2022-07-04 就是这种）；
  - 缺开盘价/涨停价时按 fbt 计但标 `一字待核`，不装作已核实。
同高度不计助攻（对端口径：国光电器一字3板与龙头同高度，不计）。
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from common import sandbox  # noqa: E402
from common import volref  # noqa: E402

PREP_DIR = sandbox.redirect(os.path.join(HERE, 'data', 'prep'))
ONE_WORD_CUTOFF = 92500  # 竞价封死＝一字


def _load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _norm(code):
    return re.sub(r'\D', '', str(code or '')).zfill(6)[-6:]


def build(date_str, coll=None):
    cp = os.path.join(PREP_DIR, 'collect_%s.json' % date_str)
    if coll is None:
        if not os.path.exists(cp):
            return {'ok': False, 'date': date_str,
                    'note': '未找到竞价采集结果 %s（当日未跑竞价），无从生成备选候选' % cp}
        coll = _load(cp)

    lu = coll.get('auction_limit_up') or []
    opens = coll.get('opens') or {}
    boards = coll.get('boards') or {}

    # 个股 → 竞价一字？（fbt 触板 + 09:25 撮合价落在涨停价，两条都要）
    seal_stat = {'一字': 0, '虚封': 0, '未核实': 0}
    _kind_cache = {}    # 同一只票只判一次、只计一次，免得被助攻/龙头反复调用把统计放大

    def _kind_of(x):
        c = _norm(x.get('code'))
        if c in _kind_cache:
            return _kind_cache[c]
        op = _open_of(x.get('code'))
        kind = volref.classify_seal(op.get('open'), _limit_of(x), op.get('matched_volume'))
        if kind not in seal_stat:
            kind = '未核实'
        _kind_cache[c] = kind
        seal_stat[kind] += 1
        return kind

    def _open_of(code):
        """opens 的键是 thscode（300086.SZ）；池子给 6 位代码，两种写法都试。"""
        raw = str(code or '')
        c = _norm(raw)
        suffix = 'SH' if c.startswith(('6', '9')) else ('SZ' if c.startswith(('0', '2', '3')) else 'BJ')
        for k in (raw, c, '%s.%s' % (c, suffix)):
            v = opens.get(k)
            if v:
                return v
        return {}

    def _limit_of(x):
        op = _open_of(x.get('code'))
        return op.get('limit_price') or x.get('price')

    def is_one_word(x):
        try:
            if int(x.get('first_seal') or 999999) > ONE_WORD_CUTOFF:
                return False
        except Exception:
            return False
        return _kind_of(x) in ('一字', '未核实')   # 未核实的先计入，但在 draft 里标出来

    def is_broken_seal(x):
        """竞价触板但 09:25 撮合价没到涨停价 -> 虚封。"""
        try:
            if int(x.get('first_seal') or 999999) > ONE_WORD_CUTOFF:
                return False
        except Exception:
            return False
        return _kind_of(x) == '虚封'

    # 板块候选池：涨停家数榜 ∪ 梯队池（只认东财概念板块，scan_boards 已过滤噪声）
    cand = []
    seen = set()
    for key in ('by_lu', 'pool', 'by_pct'):
        for r in (boards.get(key) or []):
            nm = r.get('name')
            if not nm or nm in seen:
                continue
            if key == 'by_pct' and not (r.get('lu_cnt') or 0) >= 2:
                continue  # 涨幅榜里没涨停的板块不进备选（无梯队无从谈助攻）
            seen.add(nm)
            cand.append(r)

    # 涨停股按名称挂到板块（scan_boards 只存前 5 只名字，够做助攻计数）
    by_name = {str(x.get('name') or ''): x for x in lu}
    out = []
    for r in cand:
        nm = r.get('name')
        members = [by_name[n] for n in (r.get('stocks') or []) if n in by_name]
        if not members:
            continue
        lbcs = [int(x.get('lbc') or 1) for x in members]
        leader_lbc = max(lbcs) if lbcs else 1
        leaders = [x for x in members if int(x.get('lbc') or 1) == leader_lbc]
        leader = sorted(leaders, key=lambda x: -(x.get('amount') or 0))[0]
        # 一字助攻：竞价一字且板数低于龙头（同高度不计）
        assist = [x for x in members if is_one_word(x) and int(x.get('lbc') or 1) < leader_lbc]
        assist_same = [x for x in members if is_one_word(x) and int(x.get('lbc') or 1) == leader_lbc]
        lc = _norm(leader.get('code'))
        op = (opens.get(lc) or {}) if isinstance(opens, dict) else {}
        leader_open_pct = op.get('open_pct')
        if leader_open_pct is None:
            leader_open_pct = leader.get('open_pct')
        # 龙头自己是不是一字（一字加速，可交易性差）
        leader_one = is_one_word(leader)

        n_assist = len(assist)
        if n_assist == 0:
            tier, why = 'blocked', '一字助攻0只 → 按硬规则不进备选（12-18 第3名教训）'
        elif n_assist == 1:
            tier, why = 'watch', '一字助攻1只 → 只能标"观察"，不得称"离买点最近"（12-18 第1名教训）'
        else:
            tier, why = 'candidate', '一字助攻≥2只，可进"可看"档'
        if leader_one:
            tier = 'blocked' if tier == 'blocked' else 'watch'
            why += '；龙头自身竞价一字，属加速不可交易，降一档'

        out.append({
            'sector': nm,
            'sector_pct': r.get('pct'),
            'limit_up_cnt': r.get('lu_cnt') or len(members),
            'max_lbc': leader_lbc,
            'leader': leader.get('name'),
            'leader_code': leader.get('code'),
            'leader_lbc': leader_lbc,
            'leader_open_pct': leader_open_pct,
            'leader_one_word': leader_one,
            'one_word_assist': n_assist,
            'one_word_assist_stocks': [{'name': x.get('name'), 'lbc': x.get('lbc')} for x in assist],
            'one_word_same_height': [x.get('name') for x in assist_same],
            'in_watch': r.get('in_watch'),
            'new_direction': r.get('new_direction'),
            'five_day_pct': None,   # 5日涨幅另取（不在竞价采集里），模型定稿时补
            'tier': tier,
            'tier_note': why,
        })

    out.sort(key=lambda x: (-x['one_word_assist'], -x['limit_up_cnt'], -x['max_lbc'],
                            -(x['sector_pct'] or -99)))
    picks = [x for x in out if x['tier'] in ('candidate', 'watch')][:3]
    # 竞价虚封名单：触板但 09:25 撮合价没落在涨停价，按口径不算一字，不进助攻
    broken = []
    for x in lu:
        if is_broken_seal(x):
            op = _open_of(x.get('code'))
            broken.append({'name': x.get('name'), 'code': _norm(x.get('code')),
                           'open': op.get('open'), 'limit_price': _limit_of(x),
                           'gap_pct': op.get('virtual_gap_pct'),
                           'lbc': x.get('lbc')})
    return {
        'ok': True,
        'date': date_str,
        'kind': 'draft（脚本候选，待模型定稿）',
        'source': '竞价采集 collect_%s.json（东财三池＋东财概念板块榜＋同花顺/新浪开盘价）' % date_str,
        'rule': '一字助攻0只不进备选；1只只能标观察；≥2只才可看；龙头竞价一字降一档；'
                '排序＝助攻只数→竞价涨停家数→最高板→板块涨幅',
        'note': '本文件是候选草稿。模型定稿后写 auction_picks_%s.json（同结构、可改排序与理由），'
                '收盘复盘第十二章读定稿版结账；draft 不被报告直接引用。' % date_str,
        'one_word_rule': '一字=09:25撮合价==涨停价（fbt≤092500 只是触板）；撮合价低于涨停价记虚封，不计助攻',
        'seal_stat': {'一字': seal_stat['一字'], '虚封': seal_stat['虚封'], '未核实': seal_stat['未核实']},
        'seal_broken': broken,
        'picks': picks,
        'blocked': [x for x in out if x['tier'] == 'blocked'][:5],
    }


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('-')]
    date_str = args[0] if args else None
    if not date_str:
        print('用法: python3 -m common.auction_picks 2026-12-21')
        return 1
    doc = build(date_str)
    if not doc.get('ok'):
        print(doc.get('note'))
        return 2
    p = os.path.join(PREP_DIR, 'auction_picks_%s.draft.json' % date_str)
    json.dump(doc, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('[备选候选] %s → %s' % (date_str, p))
    for i, x in enumerate(doc['picks'], 1):
        print('  备选%d %s（%s）龙头%s 开%s 一字助攻%d只 %s' % (
            i, x['sector'], x['tier'], x['leader'],
            ('%.2f%%' % x['leader_open_pct']) if x.get('leader_open_pct') is not None else '未核实',
            x['one_word_assist'], x['tier_note']))
    if doc['blocked']:
        print('  被规则挡下：%s' % '、'.join('%s(助攻0)' % x['sector'] for x in doc['blocked']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
