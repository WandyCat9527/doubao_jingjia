"""股票名自动加粗：本地全市场名称缓存 + 邮件 HTML 里命中即加粗"""
from common import mailer, stock_names


def test_name_set_loaded():
    ns = stock_names.name_set()
    assert len(ns) > 3000          # 全市场几千只
    assert '国光电器' in ns
    assert '上证指数' not in ns     # 指数名不当股票名
    assert '东方财富' not in ns     # 数据源歧义词已排除


def test_bold_names_longest_match():
    ns = {'国光电器', '国光', '海能达'}
    out = stock_names.bold_names('国光电器回封，海能达一字，国光不用', ns)
    assert '<strong>国光电器</strong>' in out
    assert '<strong>海能达</strong>' in out
    assert '<strong>国光</strong>' in out


def test_mailer_auto_bold_stock_names():
    md = '国光电器 4板回封，海能达一字3板；指数上证指数不动。'
    h = mailer.md_to_html(md)
    assert '<strong>国光电器</strong>' in h
    assert '<strong>海能达</strong>' in h
    assert '<strong>上证指数</strong>' not in h


def test_mailer_no_nested_strong():
    md = '**国光电器** 已加粗'
    h = mailer.md_to_html(md)
    assert '<strong><strong>' not in h
