#!/usr/bin/env python3
"""Eastmoney board fund flow: industry/concept, today/5d/10d main force.
Own implementation via clist (same endpoint as sector scan).
Usage: board_fund_flow.py [--kind industry|concept|both] [--top 20] [--names 海南自贸,通信设备]
Output JSON to stdout. Amounts in yuan; *_yi in 100M yuan.
"""
import argparse, json, os, pathlib, sys, time, urllib.parse, urllib.request
def _load_dotenv():
    try:
        for line in (pathlib.Path(__file__).with_name(".env")).read_text(encoding="utf-8").splitlines():
            line=line.strip()
            if line and not line.startswith("#") and "=" in line:
                k,v=line.split("=",1); os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass
_load_dotenv()


HOSTS = ("48.push2.eastmoney.com", "80.push2.eastmoney.com", "19.push2.eastmoney.com", "push2.eastmoney.com")
FIELDS = "f12,f14,f3,f6,f62,f184,f66,f72,f78,f84,f164,f165,f109,f174,f175,f160,f204,f104,f105,f128"
FS = {"industry": "m:90+t:2", "concept": "m:90+t:3"}

def fetch(kind, pz, pn=1):
    params = urllib.parse.urlencode({
        "ut": os.environ.get("EASTMONEY_UT", ""),
        "fltt": 2, "fs": FS[kind], "fields": FIELDS,
        "pn": pn, "pz": pz, "fid": "f62", "po": 1,
    })
    last = None
    for host in HOSTS:
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    f"https://{host}/api/qt/clist/get?{params}",
                    headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    obj = json.loads(r.read().decode("utf-8", "replace"))
                diff = (obj.get("data") or {}).get("diff") or []
                rows = list(diff.values()) if isinstance(diff, dict) else diff
                if rows:
                    return rows, host
                last = RuntimeError("empty")
            except Exception as e:
                last = e
            time.sleep(1.2)
    raise last

def yi(v):
    return round(v / 1e8, 2) if isinstance(v, (int, float)) else None

def norm(r, kind):
    return {
        "kind": kind, "board_code": r.get("f12"), "board": r.get("f14"),
        "pct": r.get("f3"), "amount_yi": yi(r.get("f6")),
        "up": r.get("f104"), "down": r.get("f105"), "leader": r.get("f128"),
        "today_main_yi": yi(r.get("f62")), "today_main_pct": r.get("f184"),
        "today_super_yi": yi(r.get("f66")), "today_big_yi": yi(r.get("f72")),
        "today_mid_yi": yi(r.get("f78")), "today_small_yi": yi(r.get("f84")),
        "d5_main_yi": yi(r.get("f164")), "d5_main_pct": r.get("f165"), "d5_pct": r.get("f109"),
        "d10_main_yi": yi(r.get("f174")), "d10_main_pct": r.get("f175"), "d10_pct": r.get("f160"),
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", default="both", choices=["industry", "concept", "both"])
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--names", default="", help="comma board names to also return even if outside top")
    a = ap.parse_args()
    kinds = ["industry", "concept"] if a.kind == "both" else [a.kind]
    names = [n.strip() for n in a.names.split(",") if n.strip()]
    out = {"source": "Eastmoney clist board fund flow", "boards": {}, "matched": []}
    for kind in kinds:
        # full list when names requested: paginate 200x3 (~496 boards)
        if names:
            rows, host = [], None
            for pn in range(1, 8):  # eastmoney caps pz at 100
                page, host = fetch(kind, 100, pn)
                rows += page
                if len(page) < 100:
                    break
                time.sleep(1.2)
        else:
            rows, host = fetch(kind, a.top)
        normed = [norm(r, kind) for r in rows]
        out["boards"][kind] = normed[:a.top]
        out.setdefault("hosts", {})[kind] = host
        out.setdefault("totals", {})[kind] = len(normed)
        for n in names:
            for b in normed:
                if n in (b["board"] or ""):
                    out["matched"].append(b)
        time.sleep(1.2)
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1)
    print()

if __name__ == "__main__":
    main()
