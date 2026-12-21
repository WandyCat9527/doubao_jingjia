"""邮件 HTML 渲染：Markdown 表格必须转成真 <table>（2026-12-21 概念表被渲染成竖线文本的回归）"""
from common import mailer


def test_table_rendered():
    md = (
        "## 二、新方向补充\n\n"
        "| 概念 | 涨停家数 | 名单外 |\n"
        "| --- | --- | --- |\n"
        "| 人工智能 | 30 | 29 |\n"
        "| 信创 | 26 | 25 |\n\n"
        "正文**加粗**段落。\n"
    )
    h = mailer.md_to_html(md, title='t')
    assert h.count('<table') == 1
    assert h.count('<th ') == 3
    assert h.count('<td ') == 6
    assert '人工智能' in h and '29' in h
    assert '| 人工智能' not in h  # 不能再留竖线原文
    assert '<strong>加粗</strong>' in h


def test_pipe_text_without_separator_untouched():
    md = "一行里有 | 但不是表格\n"
    h = mailer.md_to_html(md)
    assert '<table' not in h
    assert '| 但不是表格' in h
