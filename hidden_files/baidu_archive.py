#!/usr/bin/env python3
"""百度网盘归档（本机执行，rclone / BaiduPCS-Go 二选一）。

为什么不是走对话侧的网盘 MCP：MCP 的 file_upload_by_url 拉不到 aka 短链（errno 1003），
file_upload_by_content 又限制单文件 2 万字符——当天的收盘复盘就 2.8 万字符、池子 16.6 万、
review_analysis 31.6 万，全部超限。所以**全量归档只能在本机用命令行工具做**，
MCP 只适合偶尔传一两个小文本。

目录约定（用户 2026-12-19 定）：网盘 `/jingjia/<M月D日>/`，例如 `/jingjia/12月18日/`。

用法：
    python3 hidden_files/baidu_archive.py                  # 归档今天
    python3 hidden_files/baidu_archive.py --date 2026-12-18
    python3 hidden_files/baidu_archive.py --dry-run        # 只列清单不上传
    python3 hidden_files/baidu_archive.py --with-baseline  # 连 _起点数据/<date> 基线原件一起归档

配置：改下面 BASE_REMOTE_DIR 两处即可；工具不在 PATH 时**不报错、跳过**，不影响收盘任务。
"""
import argparse
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

BASE_REMOTE_DIR = '/jingjia'      # 网盘里的归档根目录
RCLONE_REMOTE = ''                # 留空=自动探测（listremotes 里含 baidu 的；再不行取第一个）
CONFLICT = 'ignore'               # ignore=同名保留网盘旧版；overwrite=本地覆盖网盘


def _md(date_str):
    d = datetime.date(*[int(x) for x in date_str.split('-')])
    return '%d月%d日' % (d.month, d.day)


def collect(date_str):
    """当日要归档的文件清单：(本地绝对路径, 网盘内相对名)。"""
    label = _md(date_str)
    items = []
    for name in ('%s收盘复盘.md' % label, '%s中午复盘.md' % label):
        p = os.path.join(HERE, 'data', 'reports', name)
        if os.path.exists(p):
            items.append((p, 'reports/' + name))
    # 盘前那份：08:25 隔夜简报。文件名带的是「竞价日」（下一交易日），不是生成日，
    # 所以按 mtime 落在当天来收——2026-12-21 查出的漏收就是这一类：以前一份都没进过包。
    for p in sorted(glob.glob(os.path.join(HERE, 'data', 'reports', '*竞价前隔夜消息.md'))):
        if datetime.date.fromtimestamp(os.path.getmtime(p)).strftime('%Y-%m-%d') == date_str:
            items.append((p, 'reports/' + os.path.basename(p)))
    # 当日竞价/判定/取数落到 prep 的文件
    for pat in ('*_%s.json' % date_str, '*_%s.md' % date_str, '*_%s.txt' % date_str):
        for p in sorted(glob.glob(os.path.join(HERE, 'data', 'prep', pat))):
            if os.path.basename(p).startswith('archive_manifest'):
                continue   # 清单本身不进包，包里统一由 MANIFEST.json 承载
            items.append((p, 'prep/' + os.path.basename(p)))
    # 次日预备文件：文件名里是"下一交易日"，比 date_str 晚；补跑历史时 mtime 会落在今天，
    # 所以按"文件名日期 ∈ [date_str, date_str+7天]"挑，不按 mtime（否则补跑会漏，正是 12-18 的情况）
    _d0 = datetime.date(*[int(x) for x in date_str.split('-')])
    for p in sorted(glob.glob(os.path.join(HERE, 'data', 'prep', 'next_auction_prep_*.json'))):
        m = re.search(r'(\d{4})-(\d{2})-(\d{2})', os.path.basename(p))
        if not m:
            continue
        fd = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if 0 <= (fd - _d0).days <= 7:
            items.append((p, 'prep/' + os.path.basename(p)))
    # 当日的竞价结论报告（命名是 <下一交易日>竞价结论.md）
    for p in sorted(glob.glob(os.path.join(HERE, 'data', 'reports', '*竞价结论.md'))):
        if datetime.date.fromtimestamp(os.path.getmtime(p)).strftime('%Y-%m-%d') == date_str:
            items.append((p, 'reports/' + os.path.basename(p)))
    # 盘中观察（10:30 / 14:00 / 手动）的 text 与邮件 html
    for p in sorted(glob.glob(os.path.join(HERE, 'data', 'reports', '%s-intraday-observation-*' % date_str))):
        items.append((p, 'reports/' + os.path.basename(p)))
    # 池子主文件（每日覆盖，归档当日版本）
    p = os.path.join(HERE, 'data', 'new_high_pool.json')
    if os.path.exists(p):
        items.append((p, 'new_high_pool.json'))
    seen = set()
    uniq = []
    for src, rel in items:
        if rel in seen:
            continue
        seen.add(rel)
        uniq.append((src, rel))
    items = uniq
    # 当日日志片段
    for p in sorted(glob.glob(os.path.join(HERE, 'logs', '*.log'))):
        if datetime.date.fromtimestamp(os.path.getmtime(p)).strftime('%Y-%m-%d') == date_str:
            items.append((p, 'logs/' + os.path.basename(p)))
    return items


def baseline(date_str):
    """起点数据（只读基线）原件，--with-baseline 时才归档。"""
    d = date_str.replace('-', '')
    root = os.path.join(HERE, '_起点数据', d)
    out = []
    if os.path.isdir(root):
        for p in sorted(glob.glob(os.path.join(root, '*'))):
            out.append((p, 'baseline/' + os.path.basename(p)))
    return out


def find_rclone():
    exe = shutil.which('rclone')
    if not exe:
        return None, None
    remote = RCLONE_REMOTE
    if not remote:
        try:
            out = subprocess.run([exe, 'listremotes'], capture_output=True, text=True, timeout=20).stdout
            names = [x.strip().rstrip(':') for x in out.splitlines() if x.strip()]
            cand = [n for n in names if 'baidu' in n.lower() or 'pan' in n.lower()]
            remote = (cand or names or [''])[0]
        except Exception:
            remote = ''
    return (exe, remote) if remote else (exe, None)


def upload(items, date_str, dry=False):
    """返回 (方式, 成功数, 失败列表, 说明)。"""
    if not items:
        return None, 0, [], '当日没有可归档文件'
    label = _md(date_str)
    target_rel = '%s/%s' % (BASE_REMOTE_DIR.strip('/'), label)

    exe, remote = find_rclone()
    if exe and remote:
        if dry:
            return 'rclone', 0, [], 'dry-run：将上传 %d 个文件到 %s:%s' % (len(items), remote, target_rel)
        fails = []
        tmp = os.path.join(HERE, 'data', 'prep', '.archive_stage')
        os.makedirs(tmp, exist_ok=True)
        # 先按网盘结构在本地铺一份软链目录，再整目录 copy，减少调用次数
        for src, rel in items:
            dst = os.path.join(tmp, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.lexists(dst):
                os.remove(dst)
            os.symlink(src, dst)
        cmd = [exe, 'copy', tmp, '%s:%s' % (remote, target_rel), '--transfers', '4']
        if CONFLICT == 'ignore':
            cmd.append('--ignore-existing')
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
            if r.returncode != 0:
                fails.append('rclone: %s' % (r.stderr or r.stdout)[-500:])
        except Exception as e:
            fails.append('rclone 异常: %s' % e)
        shutil.rmtree(tmp, ignore_errors=True)
        return 'rclone', len(items) - len(fails), fails, '%s:%s' % (remote, target_rel)

    for exe_name in ('BaiduPCS-Go', 'baidupcs-go'):
        exe2 = shutil.which(exe_name)
        if exe2:
            if dry:
                return exe_name, 0, [], 'dry-run：将上传 %d 个文件到 %s' % (len(items), target_rel)
            fails = []
            for src, rel in items:
                try:
                    r = subprocess.run([exe2, 'upload', src, '%s/%s' % ('/' + target_rel, os.path.dirname(rel))],
                                       capture_output=True, text=True, timeout=600)
                    if r.returncode != 0:
                        fails.append('%s: %s' % (rel, (r.stderr or r.stdout)[-200:]))
                except Exception as e:
                    fails.append('%s: %s' % (rel, e))
            return exe_name, len(items) - len(fails), fails, '/' + target_rel

    return None, 0, [], ('本机没有 rclone / BaiduPCS-Go，跳过归档（装好其中之一并完成授权后自动生效；'
                         '不影响收盘复盘与邮件）')


def build_zip(date_str, with_baseline=True, out_dir=None):
    """把当日归档数据打成一个 zip（用户 2026-12-19 定：统一一个包更省事）。

    包里结构：reports/、prep/、baseline/、logs/，外加 MANIFEST.json（路径、字节数、sha256 前16位）。
    26 个文件 2.2MB → 压缩后约 0.41MB，一次上传就完，失败重试也简单。
    """
    import hashlib
    import zipfile
    items = collect(date_str)
    if with_baseline:
        items += baseline(date_str)
    if not items:
        return None, {'ok': False, 'note': '当日没有可归档文件'}
    out_dir = out_dir or os.path.join(HERE, 'data', 'prep')
    os.makedirs(out_dir, exist_ok=True)
    zp = os.path.join(out_dir, '%s-数据归档.zip' % _md(date_str))

    def _sha(p, chunk=1 << 20):
        h = hashlib.sha256()
        with open(p, 'rb') as f:
            for b in iter(lambda: f.read(chunk), b''):
                h.update(b)
        return h.hexdigest()

    manifest = {'date': date_str, 'files': [], 'total_bytes': 0}
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for src, rel in items:
            z.write(src, rel)
            sz = os.path.getsize(src)
            manifest['files'].append({'path': rel, 'bytes': sz, 'sha256': _sha(src)[:16]})
            manifest['total_bytes'] += sz
        z.writestr('MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=1))
    manifest['zip_bytes'] = os.path.getsize(zp)
    return zp, {'ok': True, 'manifest': manifest}


def resolve_direct_url(url, timeout=20):
    """把 aka 短链换成百度网盘能拉的直链。

    为什么必须换：aka.doubaocdn.com/s/xxx 是 **302 跳转**（HEAD 一律 404），
    百度侧不跟随跳转 → file_upload_by_url 报 errno 1003。
    跳转后的 p6-flow-sign.byteimg.com 签名直链 HEAD 200、带 content-type，
    直接把它交给 file_upload_by_url 就成（2026-12-19 实测通过，426KB zip 一次成功）。
    """
    import subprocess
    def _head_ok(u):
        try:
            r = subprocess.run(['curl', '-sI', '-m', '15', u], capture_output=True, text=True, timeout=20)
            return r.stdout.startswith('HTTP/1.1 200') or r.stdout.startswith('HTTP/2 200')
        except Exception:
            return False

    if _head_ok(url):
        return url, '原链接 HEAD 200，可直接用'
    try:
        r = subprocess.run(['curl', '-s', '-o', '/dev/null', '-m', str(timeout), '-w', '%{redirect_url}', url],
                           capture_output=True, text=True, timeout=timeout + 5)
        loc = (r.stdout or '').strip()
    except Exception as e:
        return None, '取跳转失败: %s' % e
    if not loc:
        return None, '没有拿到 302 跳转目标（该链接可能不是短链，或短链失效）'
    if not _head_ok(loc):
        return loc, '拿到跳转地址但 HEAD 非 200，交上去可能仍失败（先试）'
    return loc, '已换成签名直链（HEAD 200）'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=datetime.date.today().strftime('%Y-%m-%d'))
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--with-baseline', action='store_true')
    ap.add_argument('--zip', action='store_true', help='打成一个压缩包再传（推荐，定时默认走这个）')
    ap.add_argument('--upload', action='store_true', help='配合 --zip：打包后上传，缺工具则跳过')
    ap.add_argument('--resolve-url', help='把 aka 短链换成网盘可拉的直链后打印（供 file_upload_by_url 用）')
    a = ap.parse_args()

    if a.resolve_url:
        u, why = resolve_direct_url(a.resolve_url)
        print('[解析] %s' % why)
        print(u or '')
        return 0 if u else 1

    if a.zip:
        zp, info = build_zip(a.date, with_baseline=(a.with_baseline or True))
        if not info.get('ok'):
            print('[打包] %s' % info.get('note'))
            return 2
        m = info['manifest']
        print('[打包] %s' % zp)
        print('       文件 %d 个，原始 %.2f MB → 压缩 %.2f MB' % (
            len(m['files']), m['total_bytes'] / 1048576.0, m['zip_bytes'] / 1048576.0))
        if a.upload:
            way, ok, fails, note = upload([(zp, os.path.basename(zp))], a.date)
            print('[上传] 方式=%s 成功=%d 说明=%s' % (way or '无', ok, note))
            if fails:
                print('[上传] 失败：%s' % fails[:2])
                return 1
        return 0

    items = collect(a.date)
    if a.with_baseline:
        items += baseline(a.date)

    manifest = {
        'date': a.date,
        'archive_dir': '%s/%s' % (BASE_REMOTE_DIR.strip('/'), _md(a.date)),
        'files': [{'local': s, 'remote': r, 'size': os.path.getsize(s)} for s, r in items],
        'total_bytes': sum(os.path.getsize(s) for s, _ in items),
    }
    mp = os.path.join(HERE, 'data', 'prep', 'archive_manifest_%s.json' % a.date)
    if items:
        json.dump(manifest, open(mp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        items.append((mp, 'archive_manifest.json'))

    way, ok, fails, note = upload(items, a.date, dry=a.dry_run)
    print('[归档] %s 文件 %d 个 / %.1f MB → %s' % (
        a.date, len(items), manifest['total_bytes'] / 1048576.0, manifest['archive_dir']))
    for s, r in items:
        print('   - %s  (%d B)' % (r, os.path.getsize(s)))
    print('[归档] 方式=%s 成功=%d 说明=%s' % (way or '无', ok, note))
    if fails:
        print('[归档] 失败 %d 项：%s' % (len(fails), fails[:3]))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
