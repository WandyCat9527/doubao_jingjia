#!/usr/bin/env python3
"""百日新高池子独立脚本：腾讯快照筛候选+新浪日K核破100日高点进池，回撤>10%踢出，
近20日回溯建初始池，东财行业/概念。独立可跑，输出 new_high_pool.json 与邮件正文。
用法: python3 new_high_pool.py [--date YYYY-MM-DD] [--init] [--email-only]
邮件为 HTML 表格版 new_high_pool_email.html（只池子邮件用表格，正式股票报告邮件仍文字版）。"""
import argparse, html, json, os, time, urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
def _load_dotenv():
    try:
        for line in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"), encoding="utf-8"):
            line=line.strip()
            if line and not line.startswith("#") and "=" in line:
                k,v=line.split("=",1); os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass
_load_dotenv()
HERE = os.path.dirname(os.path.abspath(__file__))
POOL_FILE = os.path.join(HERE, "new_high_pool.json")
HDR = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
def get(url, timeout=25):
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")
def tencent_page(offset):
    u = ("https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
         f"?_appver=11.17.0&board_code=aStock&sort_type=price&direct=down&offset={offset}&count=200")
    for i in range(3):
        try:
            d = json.loads(get(u)); return d["data"]["rank_list"], d["data"].get("total", 0)
        except Exception:
            time.sleep(1 + i)
    return [], 0
def tencent_snapshot():
    first, total = tencent_page(0); total = total or 5600
    rows = {r["code"]: r for r in first}
    with ThreadPoolExecutor(10) as ex:
        for lst, _ in ex.map(tencent_page, list(range(160, total, 160))):
            for r in lst: rows[r["code"]] = r
    return list(rows.values())
def sina_kline(code):
    u = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         f"CN_MarketData.getKLineData?symbol={code}&scale=240&ma=no&datalen=140")
    for i in range(3):
        try: return json.loads(get(u))
        except Exception: time.sleep(0.5 + i)
    return []
def check_candidate(row, target, lookback=20):
    kl = [k for k in sina_kline(row["code"]) if k["day"] <= target]
    if len(kl) < 105 or kl[-1]["day"] != target: return None
    best = None
    for i in range(max(100, len(kl) - lookback), len(kl)):
        if float(kl[i]["high"]) > max(float(k["high"]) for k in kl[i-100:i]):
            best = (kl[i]["day"], float(kl[i]["high"]))
    if not best: return None
    close = float(kl[-1]["close"]); prev = float(kl[-2]["close"])
    dd = (best[1] - close) / best[1] * 100
    if dd > 10: return None
    return {"code": row["code"][2:], "symbol": row["code"], "name": row["name"],
            "entry_date": best[0], "new_high_date": best[0], "new_high_price": round(best[1], 3),
            "close": close, "change_pct": round((close/prev-1)*100, 2) if prev else None,
            "drawdown_pct": round(dd, 2)}
def eastmoney_boards(stocks):
    out = {}
    for i in range(0, len(stocks), 20):
        batch = stocks[i:i+20]
        secids = ",".join(("1." if s["symbol"].startswith("sh") else "0.") + s["code"] for s in batch)
        for host in ("82.push2", "48.push2", "push2", "17.push2", "80.push2", "19.push2"):
            try:
                u = f"https://{host}.eastmoney.com/api/qt/ulist.np/get?fltt=2&ut={os.environ.get("EASTMONEY_UT", "")}&secids={secids}&fields=f12,f14,f100,f103"
                d = json.loads(get(u, timeout=15))
                for it in (d.get("data") or {}).get("diff") or []:
                    out[it["f12"]] = (it.get("f100") or "未核实", it.get("f103") or "未核实")
                break
            except Exception: time.sleep(1); continue
    for s in stocks: s["industry"], s["concepts"] = out.get(s["code"], ("未核实", "未核实"))
    missing = [s for s in stocks if s["industry"] == "未核实"]
    if missing and getattr(eastmoney_boards, "_depth", 0) < 5:
        eastmoney_boards._depth = getattr(eastmoney_boards, "_depth", 0) + 1
        time.sleep(3); eastmoney_boards(missing); eastmoney_boards._depth = 0
    return stocks
def render_email_html(data, kicked=None):
    """池子邮件 HTML 表格版：一表含行业列（同行业 rowspan 合并），固定布局适配手机。"""
    stocks = data["stocks"]; target = data["updated_date"]
    ind = Counter(s["industry"] for s in stocks)
    groups = defaultdict(list)
    for s in stocks: groups[s["industry"]].append(s)
    esc = lambda v: html.escape(str(v if v is not None else "未核实"))
    pct = lambda v: f"{v:+.2f}%" if isinstance(v, (int, float)) else "未核实"
    num = lambda v: f"{v:.2f}" if isinstance(v, (int, float)) else "未核实"
    th = "border:1px solid #ccc;padding:4px 3px;background:#f0f0f0;text-align:center;word-break:break-all"
    td = "border:1px solid #ccc;padding:3px;word-break:break-all;vertical-align:top"
    tdc = td + ";text-align:center"
    widths = [11, 10, 11, 24, 8, 8, 8, 7, 13]  # 行业 代码 名称 概念 收盘 涨跌 新高价 回撤 进池
    head = "".join(f'<th style="{th};width:{w}%">{h}</th>' for h, w in
                   zip(["行业", "代码", "名称", "概念", "收盘价", "涨跌幅", "新高价", "回撤", "进池日期"], widths))
    rows = []
    for g in sorted(groups, key=lambda g: -len(groups[g])):
        grp = groups[g]
        for i, s in enumerate(grp):
            cells = []
            if i == 0:
                cells.append(f'<td rowspan="{len(grp)}" style="{td}"><b>{esc(g)}</b><br>{len(grp)}只</td>')
            name = esc(s["name"]) + ("<br><b>今日新增</b>" if s.get("is_new") else "")
            cells += [f'<td style="{tdc}">{esc(s["code"])}</td>',
                      f'<td style="{td}">{name}</td>',
                      f'<td style="{td}">{esc(s.get("concepts"))}</td>',
                      f'<td style="{tdc}">{num(s.get("close"))}</td>',
                      f'<td style="{tdc}">{pct(s.get("change_pct"))}</td>',
                      f'<td style="{tdc}">{num(s.get("new_high_price"))}</td>',
                      f'<td style="{tdc}">{num(s.get("drawdown_pct"))}%</td>',
                      f'<td style="{tdc}">{esc(s.get("entry_date"))}</td>']
            rows.append("<tr>" + "".join(cells) + "</tr>")
    kicked = kicked or []
    kicked_line = ("<p>今日踢出：" + "、".join(f"{esc(s['name'])}{esc(s['code'])}" for s in kicked) + "</p>") if kicked else ""
    return f"""<div style="font-family:sans-serif;font-size:13px;line-height:1.5">
<p><b>百日新高池子 {esc(target)}</b>：共{len(stocks)}只，今日新增{len(data.get('added_today') or [])}只，今日踢出{len(data.get('kicked_today') or [])}只。口径：破前100日高点进池、回撤&gt;10%踢出（自定口径，非开盘啦）。</p>
<p>行业分布：{'、'.join(f'{esc(k)}{v}只' for k, v in ind.most_common(12))}</p>
{kicked_line}
<table style="border-collapse:collapse;width:100%;table-layout:fixed;font-size:11px">
<thead><tr>{head}</tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
<p>方法推演学习，不构成投资建议。</p>
</div>"""
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--date", default=None); ap.add_argument("--init", action="store_true")
    ap.add_argument("--email-only", action="store_true", help="只从现有池子文件重渲染邮件HTML，不取数不更新池子")
    a = ap.parse_args(); t0 = time.time()
    if a.email_only:
        data = json.load(open(POOL_FILE))
        out = os.path.join(HERE, "new_high_pool_email.html")
        open(out, "w").write(render_email_html(data))
        print(f"邮件HTML已渲染 {out} 池子{data['updated_date']}共{data['total']}只")
        return
    snap = tencent_snapshot(); print(f"腾讯快照 {len(snap)} 只 {time.time()-t0:.0f}s", flush=True)
    target = a.date or sina_kline("sh600519")[-1]["day"]
    cand = [r for r in snap if (r.get("zdf_d60") or "-999").replace("-","").replace(".","").isdigit() and float(r["zdf_d60"]) >= -2]
    print(f"候选 {len(cand)} 只 目标日 {target}", flush=True)
    lookback = 20 if a.init or not os.path.exists(POOL_FILE) else 1
    with ThreadPoolExecutor(20) as ex:
        fresh = [r for r in ex.map(lambda r: check_candidate(r, target, lookback), cand) if r]
    print(f"破新高且回撤<=10% {len(fresh)} 只 {time.time()-t0:.0f}s", flush=True)
    old = {}
    if os.path.exists(POOL_FILE) and not a.init:
        try: old = {s["code"]: s for s in json.load(open(POOL_FILE))["stocks"]}
        except Exception: old = {}
    pool, kicked = {}, []
    snap_by = {r["code"][2:]: r for r in snap}
    for code, s in old.items():
        r = snap_by.get(code)
        if r:
            s["close"] = float(r["zxj"]); s["change_pct"] = float(r["zdf"]) if r.get("zdf") else None
            s["drawdown_pct"] = round((s["new_high_price"]-s["close"])/s["new_high_price"]*100, 2)
        if s["drawdown_pct"] > 10: kicked.append(s)
        else: s["is_new"] = False; pool[code] = s
    added = []
    for s in fresh:
        if s["code"] in pool:
            pool[s["code"]].update({k: s[k] for k in ("new_high_date","new_high_price","close","change_pct","drawdown_pct")})
        else:
            s["is_new"] = (s["entry_date"] == target); pool[s["code"]] = s; added.append(s)
    stocks = eastmoney_boards(list(pool.values()))
    stocks.sort(key=lambda s: (s["industry"], -(s["change_pct"] or 0)))
    data = {"updated_date": target, "total": len(stocks),
            "added_today": [s["code"] for s in added if s["entry_date"] == target],
            "kicked_today": [s["code"] for s in kicked],
            "rule": "破前100日高点进池回撤>10%踢出近20日回溯建初始池；腾讯快照筛候选新浪日K核东财行业概念",
            "stocks": stocks}
    json.dump(data, open(POOL_FILE, "w"), ensure_ascii=False, indent=1)
    ind = Counter(s["industry"] for s in stocks)
    lines = [f"百日新高池子 {target}：共{len(stocks)}只，今日新增{len(data['added_today'])}只，今日踢出{len(kicked)}只。口径：破前100日高点进池、回撤>10%踢出（自定口径，非开盘啦）。",
             "行业分布：" + "、".join(f"{k}{v}只" for k, v in ind.most_common(12)), ""]
    if kicked: lines.append("今日踢出：" + "、".join(f"{s['name']}{s['code']}" for s in kicked) + "\n")
    groups = defaultdict(list)
    for s in stocks: groups[s["industry"]].append(s)
    for g in sorted(groups, key=lambda g: -len(groups[g])):
        lines.append(f"【{g}】{len(groups[g])}只")
        for s in groups[g]:
            lines.append(f"{s['name']} {s['code']} 收盘{s['close']} 涨跌{s['change_pct']}% 新高{s['new_high_price']}({s['new_high_date']}) 回撤{s['drawdown_pct']}% 进池{s['entry_date']}{' 今日新增' if s.get('is_new') else ''} 概念:{s['concepts']}")
        lines.append("")
    txt = "\n".join(lines)
    open(os.path.join(HERE, "new_high_pool_email.txt"), "w").write(txt)
    open(os.path.join(HERE, "new_high_pool_email.html"), "w").write(render_email_html(data, kicked))
    print(txt[:2500]); print(f"池子 {POOL_FILE} 共{len(stocks)}只 总耗时{time.time()-t0:.0f}s")
if __name__ == "__main__": main()
