#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞价系统 · 云端状态同步（用 QQ 邮箱 IMAP 专属文件夹做私有中转）

背景：定时任务每次都在全新空容器里运行，容器工作目录不保留文件。
方案：把「工程代码 + 当日状态（data/prep、data/reports）」打包成 zip，
     以邮件形式追加到 QQ 邮箱的 budget-sys 文件夹；每次任务先 pull 再执行，跑完 push。
     本地部署（工程目录持久保留）时不需要本脚本。

命令：
  python3 wb_sync.py push             把当前工程+状态打包写回邮箱（保留最近3版）
  python3 wb_sync.py pull [--target 目录]   从邮箱取最新一版解压覆盖（默认本工程目录）
  python3 wb_sync.py selftest         检查 IMAP / SMTP 连通与文件夹状态
"""
import argparse
import datetime
import email
import imaplib
import io
import json
import os
import shutil
import smtplib
import ssl
import sys
import time
import zipfile
from email import encoders
from email.header import Header
from email.message import EmailMessage
from email.mime.base import MIMEBase
from email.utils import formatdate, make_msgid

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = 'budget-sys'
ATTACH = 'budget_backup.zip'
KEEP = 3


def cfg():
    return json.load(open(os.path.join(HERE, 'mail_config.json'), encoding='utf-8'))


def imap_conn():
    c = cfg()
    m = imaplib.IMAP4_SSL('imap.qq.com', 993, timeout=20)
    m.login(c['username'], c['password'])
    return m


def select_folder(m, create=True):
    typ, _ = m.select(FOLDER)
    if typ == 'OK':
        return
    if create:
        m.create(FOLDER)
    typ, _ = m.select(FOLDER)
    if typ != 'OK':
        raise RuntimeError('无法打开邮箱文件夹 %s' % FOLDER)


def build_zip():
    buf = io.BytesIO()
    root_parent = os.path.basename(HERE)  # 竞价系统
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(HERE):
            dirs[:] = sorted(d for d in dirs
                             if d != '__pycache__' and not d.startswith('backup_'))
            for f in sorted(files):
                if f.endswith(('.pyc', '.pyo', '.DS_Store')):
                    continue
                fp = os.path.join(base, f)
                rel = os.path.join(root_parent, os.path.relpath(fp, HERE))
                z.write(fp, rel)
    return buf.getvalue()


def _prune_folder(m):
    select_folder(m)
    typ, d = m.search(None, 'ALL')
    ids = (d[0].split() if d and d[0] else [])
    if len(ids) > KEEP:
        for i in ids[:-KEEP]:
            m.store(i, '+FLAGS', '\\Deleted')
        m.expunge()
    return min(len(ids), KEEP)


def push():
    """把状态包通过 SMTP 发给本邮箱，再移动到 budget-sys 文件夹（标准收件邮件，附件在QQ邮箱正常显示）。"""
    data = build_zip()
    c = cfg()
    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    mid = make_msgid(domain='qq.com')
    msg = EmailMessage()
    msg['From'] = c['username']
    msg['To'] = c['username']
    msg['Subject'] = '[JJSYS-STATE] 竞价系统状态 %s' % ts
    msg['Date'] = formatdate(localtime=True)
    msg['Message-ID'] = mid
    msg.set_content('竞价系统状态包 %s，%.1f KB；附件为 %s' % (ts, len(data) / 1024.0, ATTACH))
    msg.add_attachment(data, maintype='application', subtype='zip', filename=ATTACH)

    filed = False
    try:
        ctx = ssl.create_default_context()
        s = smtplib.SMTP_SSL(c['smtp_host'], c['smtp_port'], context=ctx, timeout=30)
        s.login(c['username'], c['password'])
        s.send_message(msg, c['username'], c['username'])
        s.quit()

        # 等邮件投递进收件箱，按主题标记 JJSYS-STATE 找到最新一封后移入 budget-sys
        m = imap_conn()
        for _ in range(12):
            time.sleep(2)
            m.select('INBOX')
            typ, d = m.search(None, 'ALL')
            ids = (d[0].split() if d and d[0] else [])
            target = None
            for seq in reversed(ids[-30:]):
                typ, dd = m.fetch(seq, '(BODY.PEEK[HEADER.FIELDS (SUBJECT)])')
                raw = b''.join(x[1] for x in dd if isinstance(x, tuple))
                if b'JJSYS-STATE' in raw:
                    target = seq
                    break
            if target:
                m.copy(target, FOLDER)
                m.store(target, '+FLAGS', '\\Deleted')
                m.expunge()
                filed = True
                break
        kept = _prune_folder(m)
        m.logout()
    except Exception as e:
        print('[sync] SMTP 投递失败，回退为直接写入文件夹：%s' % e)
        kept = 0

    if not filed:
        # 回退：直接 append（程序可读，但部分客户端可能不展示附件）
        m = imap_conn()
        select_folder(m)
        m.append(FOLDER, '\\Seen', imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        kept = _prune_folder(m)
        m.logout()
    print('[sync] push OK：%.1f KB，邮箱保留 %d 版，附件 %s' % (len(data) / 1024.0, kept, '已投递' if filed else '已写入（回退）'))


def _extract_from_latest(target):
    m = imap_conn()
    select_folder(m)
    typ, d = m.search(None, 'ALL')
    ids = (d[0].split() if d and d[0] else [])
    if not ids:
        m.logout()
        raise RuntimeError('邮箱 %s 文件夹为空，没有状态包' % FOLDER)
    for seq in reversed(ids):
        typ, dd = m.fetch(seq, '(RFC822)')
        if typ != 'OK' or not dd or not isinstance(dd[0], tuple):
            continue
        msg = email.message_from_bytes(dd[0][1])
        for p in msg.walk():
            if p.get_filename() == ATTACH:
                data = p.get_payload(decode=True)
                z = zipfile.ZipFile(io.BytesIO(data))
                proj_dir = os.path.join(target, '竞价系统')
                if os.path.isdir(proj_dir):
                    shutil.rmtree(proj_dir)
                z.extractall(target)
                m.logout()
                print('[sync] pull OK：%.1f KB，%d 个文件 -> %s' % (
                    len(data) / 1024.0, len(z.namelist()), proj_dir))
                return
    m.logout()
    raise RuntimeError('最新几封状态邮件里没有找到附件 %s' % ATTACH)


def pull(target):
    # QQ 邮箱默认 imap 行为：select 后 fetch 最新；如果最新没有附件再往前找
    _extract_from_latest(target)


def selftest():
    ok = True
    try:
        m = imap_conn()
        select_folder(m)
        typ, d = m.search(None, 'ALL')
        n = len(d[0].split()) if d and d[0] else 0
        m.logout()
        print('[selftest] IMAP OK，文件夹 %s 有 %d 版' % (FOLDER, n))
    except Exception as e:
        ok = False
        print('[selftest] IMAP FAIL:', e)
    try:
        c = cfg()
        ctx = ssl.create_default_context()
        s = smtplib.SMTP_SSL(c['smtp_host'], c['smtp_port'], context=ctx, timeout=20)
        s.login(c['username'], c['password'])
        s.quit()
        print('[selftest] SMTP OK（登录成功，%s:%s）' % (c['smtp_host'], c['smtp_port']))
    except Exception as e:
        ok = False
        print('[selftest] SMTP FAIL:', e)
    print('[selftest] 结论：', '通过' if ok else '有失败项')
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd')
    sub.add_parser('push')
    pp = sub.add_parser('pull')
    pp.add_argument('--target', default=HERE, help='解压目标目录，默认本工程所在目录')
    sub.add_parser('selftest')
    a = ap.parse_args()
    if a.cmd == 'push':
        push()
    elif a.cmd == 'pull':
        pull(a.target)
    elif a.cmd == 'selftest':
        sys.exit(selftest())
    else:
        ap.print_help()


if __name__ == '__main__':
    main()
