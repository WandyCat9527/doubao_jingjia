#!/usr/bin/env python3
"""Direct Hithink Finance API client for local deployment.

Set environment variable HITHINK_API_KEY to your own API key.
Usage as CLI: python3 hithink_client.py get /api/a-share/auction/snapshot thscodes=600519.SH stage=live
"""
import json
import os
import sys
import urllib.parse
import urllib.request

HOST = "fuyao.aicubes.cn"


def _load_dotenv():
    env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    try:
        with open(env_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


def get(path, params=None, timeout=15):
    _load_dotenv()
    key = os.environ.get("HITHINK_API_KEY")
    if not key:
        raise RuntimeError("HITHINK_API_KEY env var not set")
    url = f"https://{HOST}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "Accept": "application/json", "X-api-key": key})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def main(argv):
    if len(argv) < 3 or argv[1] != "get":
        print(__doc__, file=sys.stderr)
        return 2
    params = {}
    for arg in argv[3:]:
        k, v = arg.split("=", 1)
        params[k] = v
    body = get(argv[2], params, timeout=30)
    print(json.dumps(body, ensure_ascii=False))
    return 0 if body.get("code") == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
