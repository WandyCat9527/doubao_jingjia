#!/bin/bash
# 兜底执行器（配合 App 内的五条定时任务）
#
# 背景：App 定时任务负责"按点叫醒"，本机 crontab 只做"没叫醒就补跑"。
#   两边都直接跑同一任务 → 同一时点跑两遍、发两封邮件、写同一批文件。
#   所以本机这一层统一走本脚本：先看当天该任务有没有产出，有就跳过。
#
# 用法：bash scripts/cron_failover.sh <overnight|watch|noon|newhigh|close>
#   建议比 App 定时晚 20~25 分钟挂（见 scripts/install_cron.sh --failover）
set -e
cd "$(dirname "$0")/.."
ROOT=$(pwd)
TASK=${1:?用法: bash scripts/cron_failover.sh <overnight|watch|noon|newhigh|close>}
D=$(date +%F)
MM=$(date +%-m)
DD=$(date +%-d)

# 该任务"当天已产出"的判定文件
case "$TASK" in
  overnight) F="data/reports/${MM}月${DD}日竞价前隔夜消息.md" ;;
  watch)     F="data/reports/${D}竞价结论.md" ;;
  noon)      F="data/reports/${MM}月${DD}日中午复盘.md" ;;
  newhigh)   F="data/new_high_pool.json" ;;
  close)     F="data/reports/${MM}月${DD}日收盘复盘.md" ;;
  intraday1030) F="data/reports/${D}-intraday-observation-1030-text.md" ;;
  intraday1400) F="data/reports/${D}-intraday-observation-1400-text.md" ;;
  *) echo "[failover] 未知任务：$TASK"; exit 2 ;;
esac

if [ -f "$F" ] && [ "$(date -r "$F" +%F)" = "$D" ]; then
  echo "[failover $(date '+%F %T')] $TASK 今天已有产出（$F），App 定时应已执行，跳过，避免双发。"
  exit 0
fi

# 顺序硬约束：close 之前百日新高池必须是今天的（第十四章要引用当日新高池）
if [ "$TASK" = "close" ]; then
  if [ ! -f data/new_high_pool.json ] || [ "$(date -r data/new_high_pool.json +%F)" != "$D" ]; then
    echo "[failover $(date '+%F %T')] 百日新高池不是今天的，先补跑池子再收盘"
    python3 new_high_pool.py --date "$D" --no-email >> logs/cron_failover_newhigh.log 2>&1 || \
      echo "[failover] 新高池补跑失败，见 logs/cron_failover_newhigh.log；不阻断收盘"
  fi
fi

echo "[failover $(date '+%F %T')] $TASK 今天还没有产出（$F 不存在或不是今天的），补跑。"
case "$TASK" in
  watch)        exec bash run.sh watch ;;
  intraday1030) exec bash run.sh intraday 1030 ;;
  intraday1400) exec bash run.sh intraday 1400 ;;
  *)            exec bash run.sh "$TASK" ;;
esac
