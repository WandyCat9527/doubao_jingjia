"""模型判定闸门（2026-12-19 按用户要求新增）。

规则：**数据由脚本采集，判定由大模型做。**

工作方式：
  1. 报告脚本照常取数、算指标，凡是"结论/定性/排序理由/情景"这种判断句，
     不再由代码硬写，而是在原位调用 `g.ask(key, ...)`，留下占位符 `〔判定:key〕`。
  2. 脚本跑完会落两份"判定请求单"：
       data/prep/judge_request_<task>_<date>.json   —— 给程序读
       data/prep/judge_request_<task>_<date>.md     —— 给模型读（含证据、问题、期望格式）
  3. 模型读请求单，把判定写成 verdict JSON（键 = key，值 = Markdown 片段），存到
       data/prep/verdict_<task>_<date>.json
  4. 重跑脚本（或带 --verdict 直接渲染），占位符被替换成模型判定。
     没有 verdict 时，占位符渲染为"待模型判定"并指向请求单路径 —— 不编造、不拿规则冒充判断。

用法：
    from common import model_gate
    g = model_gate.Gate('review', date_str)
    L.append(g.ask('ch5_证据', '第五章 综合证据', '给出支持与反证，并说明情绪阶段是否成立',
                   evidence={'涨停': 50, '炸板': 17}))
    ...
    report = g.fill('\\n'.join(L))      # 替换占位符
    g.save_request()                    # 落判定请求单
"""

import json
import os

TASKS = {'review': '收盘复盘', 'auction': '竞价结论', 'noon': '中午复盘',
         'overnight': '隔夜简报', 'intraday': '盘中观察'}

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from common import sandbox
PREP_DIR = sandbox.redirect(os.path.join(_HERE, 'data', 'prep'))

PENDING_TMPL = '**待模型判定**（请求单：`%s`）'


class Gate(object):
    def __init__(self, task, date_str, prep_dir=None, suffix=''):
        if task not in TASKS:
            raise ValueError('未知任务：%s' % task)
        self.task = task
        self.date = date_str
        self.prep_dir = prep_dir or PREP_DIR
        # suffix：同一天要跑多份判定时区分（盘中观察 1030 / 1400 / noon / manual-1325 各一份 verdict）
        self.suffix = str(suffix or '')
        self.items = []          # [{key, chapter, question, evidence, hint}]
        self.judgments = {}      # 模型判定
        self.source = None       # verdict 文件路径
        self._keys = set()

    # ---------- 登记判定点 ----------
    def ask(self, key, chapter, question, evidence=None, hint=None):
        """登记一个需要模型判定的点，返回占位符（后面统一 fill）。"""
        if key not in self._keys:
            self._keys.add(key)
            self.items.append({'key': key, 'chapter': chapter, 'question': question,
                               'evidence': evidence, 'hint': hint})
        return '〔判定:%s〕' % key

    # ---------- 路径 ----------
    def _stem(self, kind, ext):
        """verdict_intraday_2026-12-21_noon.json / judge_request_intraday_2026-12-21_noon.md"""
        tail = ('_' + self.suffix) if self.suffix else ''
        return os.path.join(self.prep_dir, '%s_%s_%s%s.%s' % (kind, self.task, self.date, tail, ext))

    # ---------- 载入模型判定 ----------
    def load(self, path=None):
        fp = path or self._stem('verdict', 'json')
        if not os.path.exists(fp):
            return False
        try:
            d = json.load(open(fp, encoding='utf-8'))
        except Exception:
            return False
        j = d.get('judgments') or d.get('判定') or {}
        self.judgments = {str(k): v for k, v in j.items() if isinstance(v, (str, int, float))}
        self.source = fp
        return True

    # ---------- 渲染 ----------
    def _value(self, key):
        v = self.judgments.get(key)
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v if isinstance(v, str) else str(v)

    def fill(self, text):
        import re
        req_fp = self._stem('judge_request', 'md')
        missing = []

        def _rep(m):
            key = m.group(1)
            v = self._value(key)
            if v is None:
                if key not in missing:
                    missing.append(key)
                return PENDING_TMPL % req_fp
            return v

        out = re.sub(r'〔判定:([^〕]+)〕', _rep, text)
        # 排版收口：判定块与前后列表/标题之间保持一个空行
        out = re.sub(r'\n{3,}', '\n\n', out)
        out = re.sub(r'(?<!\n)\n(#{1,6} )', r'\n\n\1', out)
        out = re.sub(r'\n(\*\*待模型判定\*\*)', r'\n\n\1', out)
        self.missing = missing
        return out

    # ---------- 落请求单 ----------
    def save_request(self):
        if not self.items:
            return None, None
        os.makedirs(self.prep_dir, exist_ok=True)
        jf = self._stem('judge_request', 'json')
        mf = self._stem('judge_request', 'md')
        payload = {
            'task': self.task, 'task_cn': TASKS[self.task], 'date': self.date,
            'how_to': {
                '填法': '把每个 key 的判定写成 Markdown 片段，存成 %s' % os.path.basename(self._stem('verdict', 'json')),
                '格式': '{"task":"%s","date":"%s","judgments":{"key":"Markdown 判定"}}' % (self.task, self.date),
                '纪律': '只写判定，不重复抄数据；数据缺失就写未核实并说明原因；不得编造数字',
                '已填项': 'fill 时按 key 替换，缺项显示"待模型判定"',
            },
            'items': self.items,
        }
        json.dump(payload, open(jf, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

        L = ['# %s 判定请求单（%s）' % (TASKS[self.task], self.date), '',
             '> 数据由脚本采集，判定由大模型给出。逐项按 key 写判定，存到 `%s`。'
             % os.path.basename(self._stem('verdict', 'json')), '',
             '> 纪律：只写判定，不抄数据；缺数据写"未核实"并说明原因；不编造数字；'
             '判定不改变脚本算出的过/拦与仓位映射。', '', '---', '']
        for it in self.items:
            L.append('## %s' % it['chapter'])
            L.append('')
            L.append('**key：** `%s`' % it['key'])
            L.append('')
            L.append('**要判定：** %s' % it['question'])
            if it.get('hint'):
                L.append('')
                L.append('**判定要点：** %s' % it['hint'])
            ev = it.get('evidence')
            if ev:
                L.append('')
                L.append('**证据（脚本取到的数据）：**')
                L.append('')
                L.append('```json')
                L.append(json.dumps(ev, ensure_ascii=False, indent=1)[:6000])
                L.append('```')
            L.append('')
        open(mf, 'w', encoding='utf-8').write('\n'.join(L))
        return jf, mf

    # ---------- 状态摘要 ----------
    def summary(self):
        total = len(self.items)
        filled = sum(1 for it in self.items if self._value(it['key']) is not None)
        return {'判定点': total, '已由模型判定': filled, '待判定': total - filled,
                'verdict来源': self.source}
