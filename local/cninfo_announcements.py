#!/usr/bin/env python3
"""Cninfo (巨潮) announcements per stock. Own implementation.
orgId mapping cached from cninfo szse_stock.json next to this script.
Usage: cninfo_announcements.py 600376 000586 [--days 3] [--page-size 10]
Output JSON. Only official cninfo endpoints, no key.
"""
import argparse, datetime, json, sys, time, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cninfo_orgid_cache.json"
MAP_URL = "http://www.cninfo.com.cn/new/data/szse_stock.json"
QUERY_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "http://www.cninfo.com.cn/new/index",
           "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}

def load_map(force=False):
    if CACHE.exists() and not force and time.time() - CACHE.stat().st_mtime < 7 * 86400:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    req = urllib.request.Request(MAP_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        obj = json.loads(r.read().decode("utf-8", "replace"))
    rows = obj.get("stockList") or obj.get("data") or []
    mapping = {str(x.get("code")).zfill(6): {"orgId": x.get("orgId"), "name": x.get("zwjc") or x.get("name")}
               for x in rows if x.get("code") and x.get("orgId")}
    if not mapping:
        raise RuntimeError(f"empty orgId map, keys={list(obj)[:5]}")
    CACHE.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    return mapping

def query(code, org_id, days, page_size):
    end = datetime.date.today()
    start = end - datetime.timedelta(days=days)
    form = {
        "pageNum": 1, "pageSize": page_size, "column": "szse", "tabName": "fulltext",
        "plate": "", "stock": f"{code},{org_id}", "searchkey": "", "secid": "",
        "category": "", "trade": "", "seDate": f"{start}~{end}",
        "sortName": "", "sortType": "", "isHLtitle": "true",
    }
    data = urllib.parse.urlencode(form).encode()
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(QUERY_URL, data=data, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as r:
                obj = json.loads(r.read().decode("utf-8", "replace"))
            break
        except Exception as e:
            last = e
            time.sleep(2)
    else:
        raise last
    out = []
    for a in obj.get("announcements") or []:
        ts = a.get("announcementTime")
        when = datetime.datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d %H:%M") if isinstance(ts, (int, float)) else None
        out.append({
            "code": code, "title": (a.get("announcementTitle") or "").replace("<em>", "").replace("</em>", ""),
            "type": a.get("announcementTypeName"), "time": when,
            "url": "http://www.cninfo.com.cn/new/disclosure/detail?annoId=" + str(a.get("announcementId") or ""),
        })
    return {"total": obj.get("totalAnnouncement"), "announcements": out}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="+")
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--page-size", type=int, default=10)
    a = ap.parse_args()
    mapping = load_map()
    result = {"source": "cninfo hisAnnouncement", "map_size": len(mapping), "stocks": {}}
    for raw in a.codes:
        code = str(raw).zfill(6)
        info = mapping.get(code)
        if not info:
            result["stocks"][code] = {"error": "orgId not in map"}
            continue
        try:
            r = query(code, info["orgId"], a.days, a.page_size)
            r["name"] = info.get("name")
            result["stocks"][code] = r
        except Exception as e:
            result["stocks"][code] = {"name": info.get("name"), "error": str(e)}
        time.sleep(0.6)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    print()

if __name__ == "__main__":
    main()
