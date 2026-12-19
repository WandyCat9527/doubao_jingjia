#!/bin/bash
# 把 _起点数据 还原进 data/（新机器部署后第一次必跑）
#   已存在的文件默认跳过；--force 才覆盖（会先备份到 data/prep/_bak_<时间戳>/）
set -e
cd "$(dirname "$0")/.."
ROOT=$(pwd)
FORCE=0
[ "$1" = "--force" ] && FORCE=1
mkdir -p data/prep data/reports data/cache logs

BK="data/prep/_bak_$(date +%Y%m%d%H%M%S)"
copy() {  # $1=源 $2=目标目录
  local f
  for f in "$1"/*; do
    [ -f "$f" ] || continue
    local t="$2/$(basename "$f")"
    if [ -f "$t" ]; then
      if [ "$FORCE" = "1" ]; then
        mkdir -p "$BK"; cp -n "$t" "$BK/" 2>/dev/null || true
        cp "$f" "$t"; echo "  [覆盖] $(basename "$f")"
      else
        echo "  [跳过] $(basename "$f") 已存在"
      fi
    else
      cp "$f" "$t"; echo "  [还原] $(basename "$f")"
    fi
  done
}

echo "== 1. 中间件基线 → data/prep/"
copy "_起点数据/prep_20261218" "data/prep"

echo "== 2. 对端数据包 → data/reports/ 与池子"
mkdir -p "data/reports"
for f in "_起点数据/20261218"/*.md; do
  t="data/reports/$(basename "$f")"
  [ -f "$t" ] && [ "$FORCE" != "1" ] && { echo "  [跳过] $(basename "$f")"; continue; }
  cp "$f" "$t"; echo "  [还原] $(basename "$f")"
done
if [ -f "_起点数据/20261218/new_high_pool.json" ]; then
  if [ -f data/new_high_pool.json ] && [ "$FORCE" != "1" ]; then
    echo "  [跳过] new_high_pool.json 已存在（当前池子，不覆盖）"
  else
    [ -f data/new_high_pool.json ] && { mkdir -p "$BK"; cp -n data/new_high_pool.json "$BK/"; }
    cp "_起点数据/20261218/new_high_pool.json" data/new_high_pool.json
    echo "  [还原] new_high_pool.json → data/"
  fi
fi
if [ -f "_起点数据/20261218/next_auction_prep.json" ]; then
  t="data/prep/next_auction_prep_2026-12-21.json"
  if [ -f "$t" ] && [ "$FORCE" != "1" ]; then echo "  [跳过] next_auction_prep_2026-12-21.json 已存在"
  else cp "_起点数据/20261218/next_auction_prep.json" "$t"; echo "  [还原] next_auction_prep → $t"; fi
fi

echo "== 3. 交易日历"
if [ -f data/trade_calendar.json ]; then echo "  [跳过] data/trade_calendar.json 已存在"
elif [ -f data_template/trade_calendar.json ]; then
  cp data_template/trade_calendar.json data/trade_calendar.json
  echo "  [还原] 日历模板 → data/trade_calendar.json（holidays 空，需按公告补录）"
else echo "  [提示] 无日历：闸门只挡周末，节假日需按交易所公告补录"; fi

echo
echo "== 还原完成。下一步：bash scripts/smoke_test.sh"
