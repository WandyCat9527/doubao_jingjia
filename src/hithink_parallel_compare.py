#!/usr/bin/env python3
"""同花顺竞价live与新浪bid并行对比：完整率、09:24:30预测误差、final互校。
用法: python3 hithink_parallel_compare.py YYYY-MM-DD
结果写 YYYY-MM-DD-hithink-compare.json，并去重追加 hithink-parallel-test-log.jsonl
"""
import json, statistics, sys
from pathlib import Path

BASE = Path(__file__).parent
date = sys.argv[1] if len(sys.argv) > 1 else None
if not date:
    print("need date YYYY-MM-DD"); sys.exit(1)

fast = json.loads((BASE / f"{date}-fast-auction.json").read_text())
ths = json.loads((BASE / f"{date}-hithink-auction.json").read_text())
stocks = {s["code"]: s for s in fast["stocks"]}
codes = ths["codes"]

def med(xs): return round(statistics.median(xs), 4) if xs else None
def mean(xs): return round(statistics.mean(xs), 4) if xs else None

stages = {}
ths_by_label = {}
for s in ths["samples"]:
    rows = {r["ticker"]: r for r in (s.get("rows") or [])}
    ths_by_label[s["label"]] = rows
    label = s["target"]
    sina_ok = sina_vol = 0
    for c in codes:
        st = stocks.get(c) or {}
        for smp in st.get("auction_samples") or []:
            if smp["label"] == label:
                if smp.get("indicative_price"):
                    sina_ok += 1
                if smp.get("matched_volume_shares"):
                    sina_vol += 1
    stages[label] = {
        "ths_rows": len(rows),
        "ths_price_ok": sum(1 for r in rows.values() if r.get("auction_price")),
        "ths_unmatched_present": sum(1 for r in rows.values() if r.get("auction_unmatched") is not None),
        "ths_volume_present": sum(1 for r in rows.values() if r.get("auction_volume")),
        "ths_elapsed_sec": s.get("elapsed_sec"),
        "sina_indicative_ok": sina_ok,
        "sina_matched_volume_present": sina_vol,
    }

# 09:24:30 预测误差（指示涨幅 vs 开盘涨幅，百分点）
ths_err, sina_err, ths_exact, sina_exact, n = [], [], 0, 0, 0
for c in codes:
    st = stocks.get(c) or {}
    open_pct, open_price = st.get("open_pct"), st.get("open")
    if open_pct is None or not open_price:
        continue
    n += 1
    r = (ths_by_label.get("092430") or {}).get(c)
    if r and r.get("auction_pct") is not None:
        ths_err.append(abs(r["auction_pct"] - open_pct))
        if abs((r.get("auction_price") or 0) - open_price) < 0.005:
            ths_exact += 1
    for smp in st.get("auction_samples") or []:
        if smp["label"] == "09:24:30" and smp.get("indicative_pct") is not None:
            sina_err.append(abs(smp["indicative_pct"] - open_pct))
            if abs((smp.get("indicative_price") or 0) - open_price) < 0.005:
                sina_exact += 1

final_rows = ths_by_label.get("092600") or {}
final_match = final_total = 0
for c, r in final_rows.items():
    st = stocks.get(c) or {}
    if r.get("open_price") and st.get("open"):
        final_total += 1
        if abs(r["open_price"] - st["open"]) < 0.005:
            final_match += 1

# 涨停池完整度对比（2026-12-18用户批准加入并行测试）：同花顺09:25:10/09:26:30 vs 东财09:25:10抓取（2026-12-18用户定延迟至09:25:10）
pool_cmp = {}
for rec in ths.get("limit_up_pool") or []:
    rows = rec.get("rows") or []
    early = [r for r in rows if (r.get("limit_up_time") or "") <= "09:25"]
    pool_cmp[rec["label"]] = {
        "status": rec.get("status"), "elapsed_sec": rec.get("elapsed_sec"),
        "ths_pool_rows": len(rows),
        "ths_early_0925": len(early),
        "ths_early_0925_non_st": sum(1 for r in early if not r.get("is_st")),
        "ths_early_names": [r.get("name") for r in early],
    }
pool_cmp["eastmoney_at_fetch"] = {
    "pool_totals": fast.get("pool_totals_at_fetch"),
    "auction_limit_up_rows": len(fast.get("auction_limit_up") or []),
    "auction_limit_up_names": [r.get("name") for r in fast.get("auction_limit_up") or []],
}

result = {
    "date": date,
    "codes": len(codes),
    "stages": stages,
    "pred_092430": {
        "n": n,
        "ths_median_abs_err_points": med(ths_err),
        "ths_mean_abs_err_points": mean(ths_err),
        "ths_exact_price": ths_exact,
        "sina_median_abs_err_points": med(sina_err),
        "sina_mean_abs_err_points": mean(sina_err),
        "sina_exact_price": sina_exact,
    },
    "final_open_match": f"{final_match}/{final_total}",
    "limit_up_pool_compare": pool_cmp,
}
(BASE / f"{date}-hithink-compare.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))

log = BASE / "hithink-parallel-test-log.jsonl"
lines = []
if log.exists():
    lines = [l for l in log.read_text().splitlines() if l.strip() and json.loads(l).get("date") != date]
lines.append(json.dumps(result, ensure_ascii=False))
log.write_text("\n".join(lines) + "\n")
print(json.dumps(result, ensure_ascii=False))
