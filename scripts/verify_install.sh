#!/bin/bash
# 一键验收：把"部署是否真的成功"压成一条命令，末尾给 通过/未通过。
#   只读：不发邮件、不写 data/reports、产物全落 data_test/。
#   判定标准与 DEPLOY.md「三·补」完全一致，改这里必须同步改文档。
set -u
cd "$(dirname "$0")/.."
ROOT=$(pwd)
FAIL=0
pass() { echo "  [PASS] $*"; }
fail() { echo "  [FAIL] $*"; FAIL=$((FAIL+1)); }

echo "== 验收开始：$ROOT"

echo
echo "== 1/3 环境自检（scripts/check_env.sh）"
ENVOUT=$(bash scripts/check_env.sh 2>&1)
ENVC=$?
echo "$ENVOUT" | grep -E '\[ERR\]|^== (自检|7\.)' | sed 's/^/    /'
if [ "$ENVC" = "0" ] && echo "$ENVOUT" | grep -q '== 自检通过'; then
  pass "环境自检无 ERROR"
else
  fail "环境自检未通过（见上面的 [ERR]；最常见：基线没还原，跑 bash scripts/restore_baseline.sh）"
fi

echo
echo "== 2/3 单元测试（pytest）"
PYOUT=$(python3 -m pytest tests/ -q 2>&1)
PYC=$?
echo "$PYOUT" | tail -2 | sed 's/^/    /'
if [ "$PYC" = "0" ]; then
  pass "单元测试全过"
else
  fail "单元测试有失败（标准是 failed=0）"
fi

echo
echo "== 3/3 冒烟验收（scripts/smoke_test.sh）"
SMOUT=$(timeout 900 bash scripts/smoke_test.sh 2>&1)
SMC=$?
echo "$SMOUT" | grep -E '判定点|\[章数\]|md5=|\[OK\]|\[WARN\]|\[ERROR\]|冒烟通过' | sed 's/^/    /'
[ "$(echo "$SMOUT" | grep -c '判定点 17，已填 17，缺 0')" -ge 1 ] \
  && pass "判定点 17/17" || fail "判定点未填满（多半是基线没还原）"
[ "$(echo "$SMOUT" | grep -c '\[章数\] 14')" -ge 1 ] \
  && pass "章数 14" || fail "章数不是 14"
echo "$SMOUT" | grep -q 'md5=7efd5aa840ebd5e8ab2f2170b4363a8e  bytes=66009' \
  && pass "md5 与字节数与基线一致（7efd5aa8… / 66009）" \
  || fail "md5 或字节数与基线不一致：先 diff，别当'差不多'（改口径需维护者确认）"
if echo "$SMOUT" | grep -q 'data/reports 与跑之前完全一致'; then
  pass "未污染正式目录 data/reports"
elif echo "$SMOUT" | grep -q '冒烟通过'; then
  fail "data/reports 被写入，检查沙箱参数是否漏传 --dry-run"
else
  echo "  [SKIP] 未走到第 4 步（冒烟在前面就失败了，先修上面的）"
fi
[ "$SMC" = "0" ] || fail "smoke_test.sh 退出码 $SMC"

echo
if [ "$FAIL" = "0" ]; then
  echo "== 验收通过（3/3 项；报告 md5 与 2026-12-18 定版基线逐字节一致）"
  echo "   下一步：填 mail_config.json 后单发一次自测邮件；crontab 先预览再 --apply"
  exit 0
else
  echo "== 验收未通过（$FAIL 项）。按上面 [FAIL] 逐条修，不要跳过继续部署"
  echo "   最常见：bash scripts/restore_baseline.sh（还原定版基线，幂等）"
  exit 1
fi
