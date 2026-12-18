#!/usr/bin/env python3
"""归档报告/池子到 Google Drive JingjiaSys/<YYYY-MM-DD>/，同名文件更新不重复。"""
import argparse, json, os, subprocess, sys

ROOT_ID = "1LVSRB-e-tZy09XVNrn1WD5aS5403ORxM"  # JingjiaSys
CLI = "/opt/hatch/bin/hatch_gws_cli"

def run(args):
    r = subprocess.run([CLI, "drive"] + args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"drive {' '.join(args[:2])} failed: {r.stderr[:300]} {r.stdout[:300]}")
    return json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}

def list_children(parent):
    q = f"'{parent}' in parents and trashed=false"
    out = run(["files", "list", "--params", json.dumps({"q": q, "pageSize": 200, "fields": "files(id,name,mimeType,webViewLink)"})])
    return out.get("files", [])

def ensure_date_folder(date):
    for f in list_children(ROOT_ID):
        if f["name"] == date and "folder" in f.get("mimeType", ""):
            return f["id"]
    out = run(["files", "create", "--params", json.dumps({"ignoreDefaultVisibility": True}),
               "--json", json.dumps({"name": date, "mimeType": "application/vnd.google-apps.folder", "parents": [ROOT_ID]})])
    return out["id"]

def archive(date, paths):
    folder = ensure_date_folder(date)
    existing = {f["name"]: f["id"] for f in list_children(folder)}
    done = []
    for p in paths:
        p = os.path.expanduser(p)
        if not os.path.isfile(p):
            print(f"SKIP missing {p}"); continue
        name = os.path.basename(p)
        # 池子文件加日期前缀避免跨日混淆，其余报告名已含日期
        if name in ("new_high_pool.json", "new_high_pool_email.html", "next_auction_prep.json"):
            name = f"{date}-{name}"
        if name in existing:
            run(["files", "update", "--params", json.dumps({"fileId": existing[name]}), "--upload", os.path.abspath(p)])
            print(f"UPDATED {date}/{name}")
        else:
            run(["+upload", os.path.abspath(p), "--parent", folder, "--name", name])
            print(f"UPLOADED {date}/{name}")
        done.append(name)
    print(json.dumps({"folder_date": date, "files": done}, ensure_ascii=False))
    return done

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    archive(a.date, a.files)
