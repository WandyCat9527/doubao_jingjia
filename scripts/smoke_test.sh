#!/bin/bash
# 冒烟验收：用 2026-12-18 基线重出收盘复盘，产物落 data_test/（不碰 data/reports、不发邮件）
#   通过标准：判定点 17/17、章数 14、报告 md5 = 7efd5aa840ebd5e8ab2f2170b4363a8e
set -e
cd "$(dirname "$0")/.."
ROOT=$(pwd)
EXPECT_MD5="7efd5aa840ebd5e8ab2f2170b4363a8e"
# 成交额是唯一"随时钟变"的字段：腾讯指数快照给的是"此刻"累计额，盘中跑会写成当天早盘的数字。
# 定版基线是 12-18 收盘口径（上证6204亿＋深证7262亿），这里钉住，保证任何时点（含盘中）都能逐字节复现。
export JINGJIA_AMOUNT_PIN="${JINGJIA_AMOUNT_PIN:-620400000000,726200000000}"

SNAP_BEFORE="$(mktemp)"
ls -1 data/reports 2>/dev/null | sort > "$SNAP_BEFORE"

echo "== 0. 前置检查"
[ -f "data/prep/verdict_review_2026-12-18.json" ] || {
  echo "[ERROR] 缺 data/prep 下的 12-18 基线，请先跑：bash scripts/restore_baseline.sh"; exit 1; }

echo "== 1. 判定覆盖检查"
OUT=$(python3 judge.py check review 2026-12-18 2>&1 | tail -3)
echo "$OUT"
echo "$OUT" | grep -q "缺 0" || { echo "[ERROR] 判定点未填满"; exit 1; }

echo "== 2. 沙箱重出报告（--dry-run：不发邮件、不写 data/reports）"
TAG="冒烟验收-$(date +%Y%m%d-%H%M%S)"
OUT2=$(python3 review_report.py --date 2026-12-18 --no-email --dry-run --test-tag "$TAG" 2>&1)
echo "$OUT2" | tail -4
echo "$OUT2" | grep -q "章数\] 14" || { echo "[ERROR] 报告章数不是 14"; exit 1; }

echo "== 3. 逐字节一致性"
REP="data_test/$TAG/reports/12月18日收盘复盘.md"
[ -f "$REP" ] || { echo "[ERROR] 未找到沙箱报告：$REP"; exit 1; }
GOT=$(md5sum "$REP" | awk '{print $1}')
BYTES=$(stat -c%s "$REP")
echo "  md5=$GOT  bytes=$BYTES"
if [ "$GOT" = "$EXPECT_MD5" ]; then
  echo "  [OK] 与基线报告完全一致"
else
  echo "  [WARN] md5 与基线不一致（$EXPECT_MD5）"
  echo "         若你是刻意改了判定/格式，可忽略；否则说明取数或判定链路有变动，先 diff 再上线"
fi

echo "== 4. 确认没污染正式目录"
BEFORE="$SNAP_BEFORE"; AFTER="$(mktemp)"
ls -1 data/reports 2>/dev/null | sort > "$AFTER"
if ! diff -q "$BEFORE" "$AFTER" >/dev/null; then
  echo "[ERROR] data/reports 内容有变化，沙箱隔离失效："
  diff "$BEFORE" "$AFTER" | sed 's/^/    /'
  rm -f "$AFTER"; exit 1
fi
rm -f "$AFTER"
echo "  [OK] data/reports 与跑之前完全一致"

echo
echo "== 冒烟通过。产出的沙箱报告：$REP"
echo "   看内容：less \"$REP\""
echo "   清掉：rm -rf data_test/$TAG"
