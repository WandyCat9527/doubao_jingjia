# -*- coding: utf-8 -*-
"""邮件推送模块：把报告正文（不是附件）作为邮件正文发送。

正文为 HTML（富文本，支持加粗）+ 纯文本备份，无附件。
可对板块名称、板块评价、股票名称、预期判定等词自动加粗（bold_terms）。

配置读取顺序：环境变量 > /workspace/竞价系统/mail_config.json
  MAIL_SMTP_HOST / MAIL_SMTP_PORT / MAIL_USER / MAIL_PASSWORD / MAIL_TO / MAIL_FROM_NAME
"""
import os
import re
import ssl
import json
import html
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import Header
from email.utils import formataddr

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(HERE, 'mail_config.json')

# 股票名自动加粗总开关（环境变量 JINGJIA_BOLD_STOCKS=0 可关，测试对比用）
AUTO_BOLD_STOCKS = os.environ.get('JINGJIA_BOLD_STOCKS', '1') != '0'


def _stock_names():
    """延迟导入：避免 mailer 被单测导入时就去读 data/cache。"""
    try:
        from common import stock_names
        return stock_names
    except Exception:
        try:
            import stock_names  # 脚本在仓库根目录直接跑时
            return stock_names
        except Exception:
            return None


def load_config():
    """读取邮件配置；缺失字段返回 None。"""
    cfg = {
        'smtp_host': '', 'smtp_port': 465, 'use_ssl': True, 'starttls': False,
        'username': '', 'password': '', 'from_name': '', 'to': [],
        'subject_prefix': '【竞价系统】',
    }
    if os.path.exists(CONFIG_PATH):
        try:
            data = json.load(open(CONFIG_PATH, encoding='utf-8'))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if v is not None})
        except Exception as e:
            print('[邮件] 读取配置失败:', e)
    # 环境变量覆盖
    env_map = {
        'smtp_host': 'MAIL_SMTP_HOST', 'smtp_port': 'MAIL_SMTP_PORT',
        'username': 'MAIL_USER', 'password': 'MAIL_PASSWORD',
        'from_name': 'MAIL_FROM_NAME',
    }
    for k, env in env_map.items():
        if os.environ.get(env):
            cfg[k] = os.environ[env]
    if os.environ.get('MAIL_TO'):
        cfg['to'] = [x.strip() for x in os.environ['MAIL_TO'].split(',') if x.strip()]
    if isinstance(cfg.get('to'), str):
        cfg['to'] = [x.strip() for x in cfg['to'].split(',') if x.strip()]
    if not cfg.get('from_name'):
        cfg['from_name'] = cfg.get('username', '')
    return cfg


def is_configured(cfg=None):
    cfg = cfg or load_config()
    return bool(cfg.get('smtp_host') and cfg.get('username') and cfg.get('password') and cfg.get('to'))


def md_to_plain(md):
    """Markdown 报告 -> 纯文本（去 **、# 标记，保留链接文字与网址，保留换行）。"""
    s = md or ''
    # 图片/链接：[文字](url) -> 文字（url）
    s = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', r'\1', s)
    s = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1（\2）', s)
    # 代码块标记
    s = s.replace('```', '')
    # 行首标题标记
    s = re.sub(r'^#{1,6}\s*', '', s, flags=re.M)
    # 加粗/斜体标记
    s = s.replace('**', '').replace('__', '')
    s = re.sub(r'(?<!\w)\*([^*\n]+)\*(?!\w)', r'\1', s)
    # 引用符号
    s = re.sub(r'^>\s?', '', s, flags=re.M)
    # 表格分隔线（若有）
    s = re.sub(r'^\s*\|?[-\s|:]+\|?\s*$', '', s, flags=re.M)
    # 连续空行压成一行
    s = re.sub(r'\n{3,}', '\n\n', s)
    return s.strip()


def _inline_html(text, bold_terms=None):
    """单行 Markdown 行内元素 -> HTML（转义、链接、**加粗**、bold_terms 加粗、股票名自动加粗）。

    股票名加粗走 common/stock_names（本地全市场名称缓存，最长匹配），
    2026-12-21 加：此前只有个别任务传 bold_terms，盘中/竞价/新高池邮件里股票名全是素的。
    """
    t = html.escape(text)
    # 链接 [文字](url)
    def _a(m):
        return '<a href="%s" style="color:#1a66cc;text-decoration:underline;">%s</a>' % (
            m.group(2), m.group(1))
    t = re.sub(r'\[([^\]]+)\]\((https?://[^)\s]+)\)', _a, t)
    # **加粗**
    t = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', t)
    # 股票名自动加粗 + 额外指定词加粗（只在普通文本节点里，跳过 <a> 和已有 <strong>）
    _sn = _stock_names()
    names = _sn.name_set() if (AUTO_BOLD_STOCKS and _sn) else set()
    if names or bold_terms:
        terms = []
        if bold_terms:
            terms = sorted({x for x in bold_terms
                            if x and len(x) >= 2 and x not in names}, key=len, reverse=True)
        tokens = re.split(r'(<[^>]+>)', t)
        in_a = 0
        in_strong = 0
        for i, tok in enumerate(tokens):
            if not tok:
                continue
            if tok.startswith('<'):
                low = tok.lower()
                if low.startswith('<a '):
                    in_a += 1
                elif low == '</a>':
                    in_a = max(0, in_a - 1)
                elif low == '<strong>':
                    in_strong += 1
                elif low == '</strong>':
                    in_strong = max(0, in_strong - 1)
                continue
            if in_a or in_strong:
                continue
            if names:
                tok = _sn.bold_names(tok, names)
            for term in terms:
                if term in tok:
                    tok = tok.replace(term, '<strong>%s</strong>' % term)
            tokens[i] = tok
        t = ''.join(tokens)
    return t


_TABLE_SEP_RE = re.compile(r'^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$')


def _split_row(s):
    s = s.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    return [c.strip() for c in s.split('|')]


def _table_to_html(rows, bold_terms=None):
    """Markdown 表格行 -> HTML table（带边框、表头灰底）。"""
    head = rows[0]
    body = rows[2:]
    th = ''.join('<th style="border:1px solid #ddd;background:#f5f6f8;padding:6px 8px;'
                 'text-align:left;font-size:13px;">%s</th>' % _inline_html(c, bold_terms) for c in head)
    trs = []
    for r in body:
        tds = ''.join('<td style="border:1px solid #ddd;padding:6px 8px;font-size:13px;'
                      'vertical-align:top;">%s</td>' % _inline_html(c, bold_terms) for c in r)
        trs.append('<tr>%s</tr>' % tds)
    return ('<table style="border-collapse:collapse;width:100%%;margin:6px 0 14px 0;">'
            '<thead><tr>%s</tr></thead><tbody>%s</tbody></table>' % (th, ''.join(trs)))


def md_to_html(md, bold_terms=None, title=None):
    """Markdown 报告 -> 邮件 HTML 正文（正文内容、无附件、自动加粗指定词）。

    2026-12-21 修：原来不认 Markdown 表格，概念聚合表被当成一行竖线文本塞进段落，
    邮件里看到的是一串 `人工智能 | 30 | 1 | 29 | ...`，等于没渲染。现在表格转真 <table>。
    """
    raw_lines = (md or '').splitlines()
    lines = []
    tables = {}
    i = 0
    while i < len(raw_lines):
        s = raw_lines[i].strip()
        if s.startswith('|') and i + 1 < len(raw_lines) and _TABLE_SEP_RE.match(raw_lines[i + 1].strip()):
            rows = []
            j = i
            while j < len(raw_lines) and raw_lines[j].strip().startswith('|'):
                rows.append(_split_row(raw_lines[j]))
                j += 1
            key = '\x00TABLE%d\x00' % len(tables)
            tables[key] = _table_to_html(rows, bold_terms)
            lines.append(key)
            i = j
            continue
        lines.append(raw_lines[i])
        i += 1
    out = []
    para = []

    def flush():
        nonlocal para
        if para:
            out.append('<p style="margin:0 0 12px 0;">' + '<br>'.join(para) + '</p>')
            para = []

    for raw in lines:
        line = raw.rstrip()
        s = line.strip()
        if not s:
            flush()
            continue
        if s in tables:
            flush()
            out.append(tables[s])
            continue
        if re.match(r'^-{3,}$', s):
            flush()
            out.append('<hr style="border:none;border-top:1px solid #ddd;margin:14px 0;">')
            continue
        m = re.match(r'^(#{1,6})\s*(.+)$', s)
        if m:
            flush()
            lvl = len(m.group(1))
            tag = 'h1' if lvl == 1 else ('h2' if lvl == 2 else 'h3')
            size = {'h1': 20, 'h2': 16, 'h3': 15}[tag]
            out.append('<%s style="font-size:%dpx;margin:18px 0 8px 0;font-weight:bold;">%s</%s>' % (
                tag, size, _inline_html(m.group(2), bold_terms), tag))
            continue
        if re.match(r'^[一二三四五六七八九十]{1,3}、', s) and not s.endswith(('。', '；', '，')):
            flush()
            out.append('<p style="margin:16px 0 8px 0;font-weight:bold;font-size:16px;">%s</p>'
                       % _inline_html(s, bold_terms))
            continue
        if s.startswith('>'):
            flush()
            out.append('<div style="border-left:3px solid #ccc;padding-left:10px;color:#666;margin:0 0 12px 0;">%s</div>' % (
                _inline_html(s.lstrip('>').strip(), bold_terms)))
            continue
        para.append(_inline_html(s, bold_terms))
    flush()
    body = '\n'.join(out)
    head_title = html.escape(title or '')
    return ('<div style="font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',\'PingFang SC\','
            '\'Microsoft YaHei\',sans-serif;font-size:15px;line-height:1.75;color:#222;'
            'max-width:820px;margin:0 auto;">'
            '<title>%s</title>%s</div>') % (head_title, body)


def send_text(subject, body, to=None, cfg=None, dry_run=False, html_body=None):
    """发送邮件（正文=body，无附件）。html_body 有值时以 HTML 正文发送（带纯文本备份）。

    测试态硬闸：JINGJIA_NO_EMAIL=1 或 JINGJIA_DRY_RUN=1 时一律不真发（沙箱规则，任何调用方都绕不过）。
    """
    if os.environ.get('JINGJIA_NO_EMAIL') == '1' or os.environ.get('JINGJIA_DRY_RUN') == '1':
        print('[邮件] 测试态拦截（JINGJIA_NO_EMAIL/DRY_RUN）：不发送「%s」' % subject)
        return False
    cfg = cfg or load_config()
    to = to or cfg.get('to') or []
    if isinstance(to, str):
        to = [x.strip() for x in to.split(',') if x.strip()]
    if not is_configured(cfg) and not dry_run:
        print('[邮件] 未配置 SMTP（缺 mail_config.json 或 smtp_host/username/password/to），跳过发送')
        return False
    full_subject = (cfg.get('subject_prefix') or '') + subject
    if html_body:
        msg = MIMEMultipart('alternative')
        msg.attach(MIMEText(body, 'plain', 'utf-8'))
        msg.attach(MIMEText(html_body, 'html', 'utf-8'))
    else:
        msg = MIMEText(body, 'plain', 'utf-8')
    msg['Subject'] = Header(full_subject, 'utf-8')
    msg['From'] = formataddr((str(Header(cfg.get('from_name') or cfg.get('username') or '', 'utf-8')), cfg.get('username', '')))
    msg['To'] = ', '.join(to)
    if dry_run:
        print('[邮件-演练] 主题:', full_subject)
        print('[邮件-演练] 收件人:', to, '| 正文长度:', len(body), '字符 | HTML:', bool(html_body))
        return True
    host = cfg.get('smtp_host')
    port = int(cfg.get('smtp_port') or 465)
    try:
        if cfg.get('use_ssl', True) and port == 465:
            ctx = ssl.create_default_context()
            server = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            server.ehlo()
            if cfg.get('starttls', True):
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
        server.login(cfg['username'], cfg['password'])
        server.sendmail(cfg['username'], to, msg.as_string())
        server.quit()
        print('[邮件] 已发送：%s -> %s（正文 %d 字符，%s，无附件）' % (
            full_subject, ','.join(to), len(body), 'HTML富文本' if html_body else '纯文本'))
        return True
    except Exception as e:
        print('[邮件] 发送失败:', e)
        return False


def send_report_email(subject, report_md, bold_terms=None, dry_run=False):
    """把 markdown 报告作为邮件正文发送（HTML 富文本 + 纯文本备份，无附件）。

    bold_terms: 额外需要加粗的词（板块名、板块评价、股票名、预期判定等）。
    """
    plain = md_to_plain(report_md)
    if bold_terms:
        # 纯文本备份里无法表现加粗，保持一致内容即可
        pass
    html_body = md_to_html(report_md, bold_terms=bold_terms, title=subject)
    return send_text(subject, plain, html_body=html_body, dry_run=dry_run)


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='发送测试邮件（正文，无附件）')
    ap.add_argument('--subject', default='邮件推送测试')
    ap.add_argument('--body', default='这是一封测试邮件：正文内容，无附件。')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    ok = send_text(a.subject, a.body, dry_run=a.dry_run)
    raise SystemExit(0 if ok else 1)
