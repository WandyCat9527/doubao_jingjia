#!/usr/bin/env python3
"""Fast A-share call-auction snapshot for the 09:25 verdict.

Reads a prepared watchlist JSON, waits until the auction result is available,
then fetches Sina batch quotes and Eastmoney limit pools in parallel.
Output is compact JSON plus a markdown table for the verdict agent.
"""

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
UA = "Mozilla/5.0 (compatible; MangoAuction/1.0)"
def _load_dotenv():
    env_file = Path(__file__).with_name(".env")
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


_load_dotenv()
EASTMONEY_UT = os.environ.get("EASTMONEY_UT", "")  # supplied via environment; no token in repo


def request_bytes(url, referer, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    started = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    return data, round(time.time() - started, 3)


def symbol(code):
    code = str(code).zfill(6)
    if code.startswith("920"):
        return "bj" + code
    if code.startswith(("6", "9")):
        return "sh" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sz" + code


def limit_price(prev_close, limit_pct, direction):
    if prev_close is None or limit_pct is None:
        return None
    factor = Decimal("1") + (Decimal(str(limit_pct)) / Decimal("100") * direction)
    return float((Decimal(str(prev_close)) * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def fetch_sina(symbols):
    url = "https://hq.sinajs.cn/list=" + ",".join(symbols)
    raw, elapsed = request_bytes(url, "https://finance.sina.com.cn/", timeout=8)
    text = raw.decode("gbk", "replace")
    quotes = {}
    for sym, payload in re.findall(r'var hq_str_([a-z]{2}\d{6})="([^"]*)";', text):
        fields = payload.split(",")
        if len(fields) < 32 or not fields[0]:
            continue
        def num(i):
            try:
                return float(fields[i])
            except Exception:
                return None
        quotes[sym] = {
            "name": fields[0],
            "open": num(1),
            "prev_close": num(2),
            "current": num(3),
            "high": num(4),
            "low": num(5),
            "bid": num(6),
            "ask": num(7),
            "volume_shares": num(8),
            "amount_yuan": num(9),
            "date": fields[30],
            "time": fields[31],
        }
    return {"quotes": quotes, "elapsed_sec": elapsed, "source": "Sina hq.sinajs.cn"}


def fetch_tencent(symbols):
    """Tencent batch quotes; used only for auction sampling fallback.

    On 2026-12-07 Sina's current-price field stayed 0 through the whole
    call auction, so samples were invalid. Tencent's current/bid fields
    are sampled in parallel and merged in enrich(); whichever source
    supplied the indicative price is recorded per sample.
    """
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    raw, elapsed = request_bytes(url, "https://gu.qq.com/", timeout=6)
    text = raw.decode("gbk", "replace")
    quotes = {}
    for sym, payload in re.findall(r'v_([a-z]{2}\d{6})="([^"]*)";', text):
        fields = payload.split("~")
        if len(fields) < 31 or not fields[1]:
            continue
        def num(i):
            try:
                return float(fields[i])
            except Exception:
                return None
        stamp = fields[30] or ""
        quotes[sym] = {
            "name": fields[1],
            "current": num(3),
            "prev_close": num(4),
            "open": num(5),
            # Tencent volume is in lots (hands); convert to shares.
            "volume_shares": (num(6) * 100 if num(6) is not None else None),
            "bid": num(9),
            "ask": num(19),
            "date": (f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}" if len(stamp) >= 14 else None),
            "time": (f"{stamp[8:10]}:{stamp[10:12]}:{stamp[12:14]}" if len(stamp) >= 14 else None),
        }
    return {"quotes": quotes, "elapsed_sec": elapsed, "source": "Tencent qt.gtimg.cn"}


def thscode(code):
    code = str(code).zfill(6)
    if code.startswith("920") or code[0] in "48":
        return code + ".BJ"
    if code[0] in "69":
        return code + ".SH"
    return code + ".SZ"


def fetch_hithink(codes, stage):
    """Hithink auction snapshot; live=3-stage sampling, final=open price."""
    helper = Path(__file__).with_name("hithink_client.py")
    started = time.time()
    rows = {}
    uniq = list(dict.fromkeys(str(c).zfill(6) for c in codes))[:100]
    proc = subprocess.run(
        [sys.executable, str(helper), "get", "/api/a-share/auction/snapshot",
         "thscodes=" + ",".join(thscode(c) for c in uniq), f"stage={stage}"],
        capture_output=True, text=True, timeout=15)
    body = json.loads(proc.stdout)
    if body.get("code") != 0:
        raise RuntimeError(f"hithink code={body.get('code')} {body.get('message')}")
    for r in (body.get("data") or {}).get("item") or []:
        rows[str(r.get("ticker", "")).zfill(6)] = r
    return {"rows": rows, "elapsed_sec": round(time.time() - started, 3),
            "source": f"Hithink auction/snapshot stage={stage}"}


def fetch_hithink_live(codes):
    """Hithink live auction snapshot: primary 3-stage sampling source
    (user decided 2026-12-18, verified reliable; Sina/Tencent fallback)."""
    helper = Path(__file__).with_name("hithink_client.py")
    started = time.time()
    rows = {}
    uniq = list(dict.fromkeys(str(c).zfill(6) for c in codes))[:100]
    proc = subprocess.run(
        [sys.executable, str(helper), "get", "/api/a-share/auction/snapshot",
         "thscodes=" + ",".join(thscode(c) for c in uniq), "stage=live"],
        capture_output=True, text=True, timeout=15)
    body = json.loads(proc.stdout)
    if body.get("code") != 0:
        raise RuntimeError(f"hithink code={body.get('code')} {body.get('message')}")
    for r in (body.get("data") or {}).get("item") or []:
        rows[str(r.get("ticker", "")).zfill(6)] = r
    return {"rows": rows, "elapsed_sec": round(time.time() - started, 3),
            "source": "Hithink auction/snapshot stage=live"}


def fetch_sector_scan(pz=10):
    """Eastmoney concept-board ranking for new-sector detection
    (user approved 2026-12-18, trial from 2026-12-21)."""
    params = urllib.parse.urlencode({
        "ut": EASTMONEY_UT, "fltt": 2,
        "fs": "m:90+t:3",
        "fields": "f12,f14,f3,f6,f104,f105,f106,f128,f136,f140",
        "pn": 1, "pz": pz, "fid": "f3", "po": 1,
    })
    last = None
    for host in ("48.push2.eastmoney.com", "80.push2.eastmoney.com",
                 "19.push2.eastmoney.com"):
        try:
            raw, elapsed = request_bytes(
                f"https://{host}/api/qt/clist/get?{params}",
                "https://quote.eastmoney.com/", timeout=6)
            obj = json.loads(raw.decode("utf-8", "replace"))
            diff = (obj.get("data") or {}).get("diff") or {}
            rows = list(diff.values()) if isinstance(diff, dict) else diff
            if not rows:
                raise RuntimeError("empty sector scan")
            return {"rows": [{
                "board_code": r.get("f12"), "board": r.get("f14"),
                "pct": r.get("f3"), "amount": r.get("f6"),
                "up": r.get("f104"), "down": r.get("f105"), "flat": r.get("f106"),
                "leader": r.get("f128"), "leader_pct": r.get("f136"),
                "leader_code": r.get("f140"),
            } for r in rows], "elapsed_sec": elapsed, "host": host}
        except Exception as exc:
            last = exc
    raise last


def fetch_pool(endpoint, date_yyyymmdd, sort, timeout=4):
    params = urllib.parse.urlencode({
        "ut": EASTMONEY_UT,
        "dpt": "wz.ztzt",
        "Pageindex": 0,
        "pagesize": 300,
        "sort": sort,
        "date": date_yyyymmdd,
    })
    url = f"https://push2ex.eastmoney.com/{endpoint}?{params}"
    raw, elapsed = request_bytes(url, "https://quote.eastmoney.com/", timeout=timeout)
    obj = json.loads(raw.decode("utf-8", "replace"))
    data = obj.get("data") or {}
    return {
        "total": data.get("tc"),
        "qdate": data.get("qdate"),
        "pool": data.get("pool") or [],
        "elapsed_sec": elapsed,
        "source": f"Eastmoney {endpoint}",
    }


def pool_item(item):
    return {
        "code": str(item.get("c", "")).zfill(6),
        "name": item.get("n"),
        "price": (item.get("p") / 1000 if isinstance(item.get("p"), (int, float)) else None),
        "pct": item.get("zdp"),
        "boards": item.get("lbc"),
        "first_seal": item.get("fbt"),
        "last_seal": item.get("lbt"),
        "breaks": item.get("zbc"),
        "industry": item.get("hybk"),
        "zt_stat": item.get("zttj"),
    }


def wait_until(target):
    while True:
        now = dt.datetime.now(TZ)
        remaining = (target - now).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 5))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prep", required=True)
    parser.add_argument("--date", help="Trading date YYYY-MM-DD; default today Asia/Shanghai")
    parser.add_argument("--wait-until", help="HH:MM:SS Asia/Shanghai; wait before fetching")
    parser.add_argument("--out", help="Write JSON result to this path")
    parser.add_argument("--json", action="store_true", help="Also print full JSON to stdout")
    args = parser.parse_args()

    prep_path = Path(args.prep).expanduser()
    prep = json.loads(prep_path.read_text(encoding="utf-8"))
    trade_date = args.date or dt.datetime.now(TZ).strftime("%Y-%m-%d")
    date_yyyymmdd = trade_date.replace("-", "")

    indices = prep.get("indices") or [
        {"name": "上证指数", "code": "000001", "symbol": "sh000001"},
        {"name": "深证成指", "code": "399001", "symbol": "sz399001"},
        {"name": "创业板指", "code": "399006", "symbol": "sz399006"},
    ]
    groups = prep.get("groups") or []
    stocks = []
    for group in groups:
        for stock in group.get("stocks") or []:
            item = dict(stock)
            item["group"] = group.get("title")
            item["sector"] = stock.get("sector") or group.get("sector")
            item["symbol"] = stock.get("symbol") or symbol(stock["code"])
            stocks.append(item)

    symbols = []
    for item in indices + stocks:
        sym = item.get("symbol") or symbol(item["code"])
        if sym not in symbols:
            symbols.append(sym)

    auction_samples = []
    sample_errors = {}
    if args.wait_until:
        hh, mm, ss = [int(x) for x in args.wait_until.split(":")]
        target = dt.datetime.combine(dt.date.fromisoformat(trade_date), dt.time(hh, mm, ss), TZ)
        # Sample indicative auction price/volume late in the auction so the
        # verdict can distinguish a genuine last-minute jump from a merely
        # high open. Samples are evidence only; missing/stale samples must be
        # reported as unverified rather than inferred from the open.
        # Each sample has a latest-useful time. The job starts at 09:19 so
        # the agent can launch this script before 09:20, but if launch slips
        # a little, sample immediately and keep the true sampled_at instead
        # of silently dropping the 09:20 evidence.
        sample_specs = (
            (dt.time(9, 20, 0), dt.time(9, 22, 0)),
            (dt.time(9, 24, 0), dt.time(9, 24, 20)),
            (dt.time(9, 24, 30), dt.time(9, 24, 50)),
        )
        for sample_time, latest_time in sample_specs:
            sample_target = dt.datetime.combine(dt.date.fromisoformat(trade_date), sample_time, TZ)
            latest_target = dt.datetime.combine(dt.date.fromisoformat(trade_date), latest_time, TZ)
            label = sample_time.strftime("%H:%M:%S")
            if dt.datetime.now(TZ) <= latest_target and sample_target < target:
                wait_until(sample_target)
                sampled_at = dt.datetime.now(TZ).isoformat(timespec="seconds")
                sample_quotes = {}
                sample_elapsed = {}
                stock_codes = [it["code"] for it in stocks]
                # Tencent dropped 2026-12-18 (user: unstable); Sina fallback only.
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    futs = {pool.submit(fetch_hithink_live, stock_codes): "hithink",
                            pool.submit(fetch_sina, symbols): "sina"}
                    for fut in concurrent.futures.as_completed(futs):
                        src = futs[fut]
                        try:
                            got = fut.result()
                            sample_quotes[src] = got.get("quotes") or got.get("rows") or {}
                            sample_elapsed[src] = got["elapsed_sec"]
                        except Exception as exc:
                            sample_errors[f"{label}:{src}"] = repr(exc)
                if sample_quotes:
                    auction_samples.append({
                        "sampled_at": sampled_at,
                        "label": label,
                        "quotes": sample_quotes.get("sina") or {},
                        "tencent_quotes": {},
                        "hithink_rows": sample_quotes.get("hithink") or {},
                        "elapsed_sec": sample_elapsed,
                    })
            elif sample_target < target:
                sample_errors[label] = (
                    f"missed: script reached sampling at "
                    f"{dt.datetime.now(TZ).isoformat(timespec='seconds')}, "
                    f"after latest useful {latest_time.strftime('%H:%M:%S')}"
                )
        wait_until(target)

    started = time.time()
    fetched_at = dt.datetime.now(TZ).isoformat(timespec="seconds")
    errors = {}
    results = {}
    jobs = {
        "sector_scan": lambda: fetch_sector_scan(),
        "zt": lambda: fetch_pool("getTopicZTPool", date_yyyymmdd, "fbt:asc"),
        "zb": lambda: fetch_pool("getTopicZBPool", date_yyyymmdd, "fbt:asc"),
        "dt": lambda: fetch_pool("getTopicDTPool", date_yyyymmdd, "fund:asc"),
    }
    # Sina opens and Eastmoney pools both fetch at 09:25:10 (user decided
    # 2026-12-18) for reliability: the pool lagged at 09:25:03 that day
    # (only 1 of 3 auction limit-ups returned).
    if args.wait_until:
        pool_target = dt.datetime.combine(
            dt.datetime.now(TZ).date(), dt.time(9, 25, 10), tzinfo=TZ)
        wait_until(pool_target)
    fetched_at = dt.datetime.now(TZ).isoformat(timespec="seconds")
    try:
        results["sina"] = fetch_sina(symbols)
    except Exception as exc:
        errors["sina"] = repr(exc)
    # Open price primary source: Hithink final (user decided 2026-12-18).
    # Sina remains fallback per stock and the index source. Final values
    # count only when open_price is populated; unsettled rows fall back.
    hithink_final = {}
    try:
        got = fetch_hithink([it["code"] for it in stocks], "final")
        hithink_final = got["rows"]
        results["hithink_final_elapsed_sec"] = got["elapsed_sec"]
    except Exception as exc:
        errors["hithink_final"] = repr(exc)
    pool_fetched_at = dt.datetime.now(TZ).isoformat(timespec="seconds")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        future_map = {executor.submit(fn): key for key, fn in jobs.items()}
        for future in concurrent.futures.as_completed(future_map):
            key = future_map[future]
            try:
                results[key] = future.result()
            except Exception as exc:
                errors[key] = repr(exc)

    # Eastmoney pools timed out at 09:25 on 2026-12-07 but answered in
    # ~2.5s minutes later; retry failed pools once (4s cap each, parallel)
    # so total wait stays within the old single 8s timeout budget.
    failed_pools = [k for k in ("zt", "zb", "dt") if k in errors]
    if failed_pools:
        retry_jobs = {k: jobs[k] for k in failed_pools}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            future_map = {executor.submit(fn): key for key, fn in retry_jobs.items()}
            for future in concurrent.futures.as_completed(future_map):
                key = future_map[future]
                try:
                    results[key] = future.result()
                    errors.pop(key, None)
                except Exception as exc:
                    errors[key] = repr(exc) + " (after retry)"

    quotes = (results.get("sina") or {}).get("quotes") or {}

    def enrich(item, is_index=False):
        sym = item.get("symbol") or symbol(item["code"])
        quote = quotes.get(sym) or {}
        open_price = quote.get("open")
        open_source = "sina" if open_price else None
        if not is_index:
            hr = hithink_final.get(str(item.get("code", "")).zfill(6)) or {}
            if hr.get("open_price"):
                open_price = hr["open_price"]
                open_source = "hithink_final"
        prev_close = quote.get("prev_close") or item.get("prior_close")
        open_pct = None
        if open_price is not None and prev_close:
            open_pct = round((open_price / prev_close - 1) * 100, 2)
        limit_pct = item.get("limit_pct")
        up = None if is_index else limit_price(prev_close, limit_pct, 1)
        down = None if is_index else limit_price(prev_close, limit_pct, -1)
        samples = []
        for sample in auction_samples:
            sq = (sample.get("quotes") or {}).get(sym) or {}
            tq = (sample.get("tencent_quotes") or {}).get(sym) or {}
            hq = (sample.get("hithink_rows") or {}).get(str(item.get("code", "")).zfill(6)) or {}
            # Hithink live is the primary sampling source (2026-12-18);
            # Sina/Tencent are fallback only. Record the source.
            indicative, source = None, None
            for cand, src in ((hq.get("auction_price"), "hithink_live"),
                              (sq.get("current"), "sina_current"),
                              (sq.get("bid"), "sina_bid"),
                              (sq.get("ask"), "sina_ask"),
                              (tq.get("current"), "tencent_current"),
                              (tq.get("bid"), "tencent_bid"),
                              (tq.get("ask"), "tencent_ask")):
                if cand:
                    indicative, source = cand, src
                    break
            matched = hq.get("auction_volume") or sq.get("volume_shares") or tq.get("volume_shares")
            samples.append({
                "label": sample.get("label"),
                "sampled_at": sample.get("sampled_at"),
                "indicative_price": indicative,
                "indicative_source": source,
                "indicative_pct": (round((indicative / prev_close - 1) * 100, 2)
                                   if indicative and prev_close else None),
                "matched_volume_shares": matched,
                "unmatched_volume": hq.get("auction_unmatched"),
                "quote_date": (trade_date if source == "hithink_live"
                               else sq.get("date") or tq.get("date")),
                "quote_time": sq.get("time") or tq.get("time"),
            })
        valid_samples = [s for s in samples
                         if s["indicative_price"] and s["quote_date"] == trade_date]
        last_sample = valid_samples[-1] if valid_samples else None
        auction_jump_pct = None
        auction_jump_points = None
        auction_volume_ratio = None
        if last_sample and open_price:
            auction_jump_pct = round((open_price / last_sample["indicative_price"] - 1) * 100, 2)
            # The method's threshold is >=5 points, i.e. percentage points
            # versus prev_close, not a 5% relative move from the indicative
            # price (the two differ when the indicative price is already up).
            if open_pct is not None and last_sample["indicative_pct"] is not None:
                auction_jump_points = round(open_pct - last_sample["indicative_pct"], 2)
            if quote.get("volume_shares") and last_sample["matched_volume_shares"]:
                auction_volume_ratio = round(
                    quote["volume_shares"] / last_sample["matched_volume_shares"], 2)
        return {
            "name": item.get("name"),
            "code": str(item.get("code", "")).zfill(6),
            "symbol": sym,
            "sector": item.get("sector"),
            "group": item.get("group"),
            "expectation": item.get("expectation"),
            "prior_state": item.get("prior_state"),
            "quote_name": quote.get("name"),
            "open": open_price,
            "open_source": open_source,
            "prev_close": prev_close,
            "open_pct": open_pct,
            "current": quote.get("current"),
            "limit_up_price": up,
            "limit_down_price": down,
            "one_word_limit_up": bool(open_price is not None and up is not None and open_price >= up - 0.001),
            "one_word_limit_down": bool(open_price is not None and down is not None and open_price <= down + 0.001),
            "quote_date": quote.get("date"),
            "quote_time": quote.get("time"),
            "auction_samples": samples,
            "auction_jump_pct_from_last_sample": auction_jump_pct,
            "auction_jump_points_from_last_sample": auction_jump_points,
            "auction_volume_ratio_from_last_sample": auction_volume_ratio,
            "missing": sym not in quotes,
            "name_mismatch": bool(quote.get("name") and quote.get("name").replace(" ", "").replace("Ａ", "A") != str(item.get("name", "")).replace(" ", "").replace("Ａ", "A")),
        }

    index_rows = [enrich(item, True) for item in indices]
    stock_rows = [enrich(item) for item in stocks]

    def filtered_pool(key, field, max_time=92505):
        pool = (results.get(key) or {}).get("pool") or []
        rows = []
        for item in pool:
            seal_time = item.get(field)
            if isinstance(seal_time, int) and seal_time <= max_time:
                rows.append(pool_item(item))
        return rows

    auction_zt = filtered_pool("zt", "fbt")
    auction_zb = filtered_pool("zb", "fbt")
    auction_dt_candidates = filtered_pool("dt", "lbt")
    auction_limit_up_all = auction_zt + auction_zb
    # Deduplicate by code while preserving order.
    seen = set()
    deduped = []
    for row in auction_limit_up_all:
        if row["code"] not in seen:
            seen.add(row["code"])
            deduped.append(row)
    auction_limit_up_all = deduped

    result = {
        "trade_date": trade_date,
        "fetched_at": fetched_at,
        "pool_fetched_at": pool_fetched_at,
        "elapsed_sec": round(time.time() - started, 3),
        "prep": {
            "path": str(prep_path),
            "for_date": prep.get("for_date"),
            "based_on_review_date": prep.get("based_on_review_date"),
            "correction_applied": prep.get("correction_applied"),
            "emotion": prep.get("emotion"),
            "mainline": prep.get("mainline"),
            "echelons": prep.get("echelons"),
            "overnight_notes": prep.get("overnight_notes") or [],
        },
        "indices": index_rows,
        "groups": groups,
        "stocks": stock_rows,
        "auction_limit_up": auction_limit_up_all,
        "auction_limit_up_sealed_pool": auction_zt,
        "auction_limit_up_later_broken_pool": auction_zb,
        "auction_limit_down_candidates": auction_dt_candidates,
        "limit_down_pool_at_fetch": [pool_item(x) for x in ((results.get("dt") or {}).get("pool") or [])],
        "sector_scan_top": (results.get("sector_scan") or {}).get("rows") or [],
        "sector_scan_error": errors.get("sector_scan"),
        "pool_totals_at_fetch": {
            key: (results.get(key) or {}).get("total") for key in ("zt", "zb", "dt")
        },
        "source_elapsed_sec": {
            key: (results.get(key) or {}).get("elapsed_sec") for key in ("sina", "zt", "zb", "dt")
        },
        "auction_sample_labels": [s.get("label") for s in auction_samples],
        "auction_sample_errors": sample_errors,
        "errors": errors,
    }

    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print("FAST_AUCTION_JSON_BEGIN")
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        print("FAST_AUCTION_JSON_END")
        print()
    print(f"竞价快照 {trade_date} fetched_at={fetched_at} elapsed={result['elapsed_sec']}s errors={errors}")
    print(f"竞价末段采样：{result['auction_sample_labels'] or '无'} sample_errors={sample_errors}（无有效采样时，09:24-09:25抢筹上跳未核实）")
    print("指数：" + "；".join(
        f"{r['name']} open={r['open']} pct={r['open_pct']}%" for r in index_rows
    ))
    print(f"竞价涨停（首封<=09:25:05，涨停池+炸板池去重）：{len(auction_limit_up_all)}家")
    for row in auction_limit_up_all:
        print(f"- {row['name']} {row['code']} boards={row['boards']} first_seal={row['first_seal']} industry={row['industry']}")
    print(f"竞价跌停候选（跌停池last_seal<=09:25:05，需结合开盘价确认）：{len(auction_dt_candidates)}家")
    for row in auction_dt_candidates:
        print(f"- {row['name']} {row['code']} last_seal={row['last_seal']} industry={row['industry']}")
    dt_at_fetch = result["limit_down_pool_at_fetch"]
    print(f"跌停池抓取时总数：{len(dt_at_fetch)}家（若抓取时间<=09:26:30，可作为竞价一字跌停口径；之后只能作候选）")
    for row in dt_at_fetch[:20]:
        print(f"- {row['name']} {row['code']} last_seal={row['last_seal']} industry={row['industry']}")
    current_group = None
    for row in stock_rows:
        if row["group"] != current_group:
            current_group = row["group"]
            print(f"[{current_group}]")
        flags = []
        if row["one_word_limit_up"]:
            flags.append("一字涨停")
        if row["one_word_limit_down"]:
            flags.append("一字跌停")
        if row["missing"]:
            flags.append("行情缺失")
        if row["name_mismatch"]:
            flags.append(f"名称不符:{row['quote_name']}")
        jump_points = row["auction_jump_points_from_last_sample"]
        if jump_points is not None and jump_points >= 5 and (row["open_pct"] or 0) > 0 and not row["one_word_limit_up"]:
            flags.append(
                f"末段上跳候选 jump_points={jump_points} "
                f"jump_pct={row['auction_jump_pct_from_last_sample']}% "
                f"vol_ratio={row['auction_volume_ratio_from_last_sample']}")
        print(
            f"- {row['name']} {row['code']} open={row['open']} prev={row['prev_close']} "
            f"open_pct={row['open_pct']}% {' '.join(flags)} expectation={row['expectation']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
