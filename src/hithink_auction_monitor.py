#!/usr/bin/env python3
"""Hithink auction monitor: live volume/unmatched samples + 09:26 final cross-check.

Runs in background alongside fast_auction.py. Never blocks the verdict:
each call has a hard timeout and failures are recorded, not raised.
Usage: hithink_auction_monitor.py --prep next_auction_prep.json --out YYYY-MM-DD-hithink-auction.json
"""
import argparse, datetime as dt, json, subprocess, sys, time
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
HELPER = Path.home() / "workspace/custom-connectors/custom.hithink-finance/bin/hithink.py"
POINTS = [("092000", "09:20:00", "live"), ("092400", "09:24:00", "live"),
          ("092430", "09:24:30", "live"), ("092600", "09:26:00", "final")]

def thscode(code):
    code = str(code).zfill(6)
    if code[0] in "69":
        return code + ".SH"
    if code[0] in "48":
        return code + ".BJ"
    return code + ".SZ"

def now():
    return dt.datetime.now(TZ)

def fmt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prep", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    prep = json.loads(Path(args.prep).read_text(encoding="utf-8"))
    codes = []
    for g in prep.get("groups") or []:
        for s in g.get("stocks") or []:
            c = str(s["code"]).zfill(6)
            if c not in codes:
                codes.append(c)
    codes = codes[:100]
    thscodes = [thscode(c) for c in codes]
    out = {"date": now().strftime("%Y-%m-%d"), "codes": codes,
           "script_start": fmt(now()), "samples": []}
    out["limit_up_pool"] = []
    def fetch_pool(label, hms):
        target = dt.datetime.combine(now().date(), dt.time.fromisoformat(hms), tzinfo=TZ)
        if now() > target + dt.timedelta(seconds=20):
            out["limit_up_pool"].append({"label": label, "target": hms, "status": "missed", "checked_at": fmt(now())})
            return
        while now() < target:
            time.sleep(min((target - now()).total_seconds(), 2))
        start, t0 = now(), time.time()
        rec = {"label": label, "target": hms, "start": fmt(start)}
        try:
            ms = int(dt.datetime.combine(now().date(), dt.time(0,0), tzinfo=TZ).timestamp() * 1000)
            pr = subprocess.run([sys.executable, str(HELPER), "get",
                                "/api/a-share/special-data/limit-up-pool",
                                f"date_ms={ms}", "size=200",
                                "sort_field=limit_up_time", "sort_dir=asc"],
                               capture_output=True, text=True, timeout=15)
            body = json.loads(pr.stdout)
            data = body.get("data") or {}
            rec.update({"status": "sampled", "end": fmt(now()),
                        "elapsed_sec": round(time.time() - t0, 3),
                        "code": body.get("code"),
                        "rows": data.get("item") or []})
        except Exception as e:
            rec.update({"status": "error", "end": fmt(now()), "error": repr(e)})
        out["limit_up_pool"].append(rec)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    for label, hms, stage in POINTS:
        if label == "092600":
            fetch_pool("pool092510", "09:25:10")
        target = dt.datetime.combine(now().date(), dt.time.fromisoformat(hms), tzinfo=TZ)
        if now() > target + dt.timedelta(seconds=20):
            out["samples"].append({"label": label, "target": hms, "stage": stage,
                                   "status": "missed", "checked_at": fmt(now())})
            continue
        while now() < target:
            time.sleep(min((target - now()).total_seconds(), 2))
        start, t0 = now(), time.time()
        rec = {"label": label, "target": hms, "stage": stage, "start": fmt(start)}
        try:
            p = subprocess.run([sys.executable, str(HELPER), "get",
                                "/api/a-share/auction/snapshot",
                                "thscodes=" + ",".join(thscodes), f"stage={stage}"],
                               capture_output=True, text=True, timeout=15)
            body = json.loads(p.stdout)
            data = body.get("data") or {}
            rec.update({"status": "sampled", "end": fmt(now()),
                        "elapsed_sec": round(time.time() - t0, 3),
                        "code": body.get("code"),
                        "auction_phase": data.get("auction_phase"),
                        "data_status": data.get("data_status"),
                        "rows": data.get("item") or []})
        except Exception as e:
            rec.update({"status": "error", "end": fmt(now()), "error": repr(e)})
        out["samples"].append(rec)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    fetch_pool("pool092630", "09:26:30")
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"hithink monitor done: {[(s['label'], s['status']) for s in out['samples']]} pool={[(s['label'], s['status'], len(s.get('rows') or [])) for s in out['limit_up_pool']]}")

if __name__ == "__main__":
    main()
