#!/bin/bash
# A股竞价系统 一键运行入口
# 用法：
#   bash run.sh review [YYYY-MM-DD]        # 复盘引擎（文档规格）：生成分析结果 + 实时预备文件（推荐）
#   bash run.sh review2 [YYYY-MM-DD]       # 同 review，保留别名兼容
#   bash run.sh review-report YYYY-MM-DD   # 生成文字收盘复盘报告（十二章口径：2026-12-18 定版十四章）
#   bash run.sh overnight [YYYY-MM-DD]     # 08:30 隔夜简报：美股/观察单公告/主线政策 -> 报告 + 写 overnight_notes
#   bash run.sh warm    [YYYY-MM-DD]       # 09:15 竞价预热：校验预备文件、探活数据源（只读不写报告）
#   bash run.sh watch   [YYYY-MM-DD]       # 竞价一键守时监控：09:20 第一档→09:24→09:24:30→09:25:15 collect→report
#   bash run.sh sample 0920|0924|092430 [YYYY-MM-DD]  # 竞价三档采样（单独用）
#   bash run.sh collect [YYYY-MM-DD]  # 09:25:15 抓终态（起跑定版）
#   bash run.sh report  [YYYY-MM-DD]  # 生成竞价结论报告
#   bash run.sh noon    YYYY-MM-DD [--replay]  # 中午复盘（11:31 推送）：--replay 用30分钟K还原11:30快照
#   bash run.sh judge   request|check|render <task> <date>  # 判定阶段：看请求单/校验覆盖/按判定重出报告
#   bash run.sh newhigh [YYYY-MM-DD] [--init]  # 百日新高池：破100日新高进池、回撤>10%踢出
set -e
cd "$(dirname "$0")"
ACTION=$1
DATE=${3:-$(date +%F)}

case "$ACTION" in
  review|review2)
    python3 review_engine.py --date "${2:-$(date +%F)}"
    ;;
  review-report)
    python3 review_report.py --date "${2:-$(date +%F)}"
    ;;
  overnight)
    python3 overnight.py --date "${2:-$(date +%F)}"
    ;;
  warm)
    python3 warm.py --date "${2:-$(date +%F)}"
    ;;
  watch)
    python3 auction_watch.py --date "${2:-$(date +%F)}"
    ;;
  sample)
    python3 auction.py sample --stage "$2" --date "${3:-$(date +%F)}" "${@:4}"
    ;;
  collect)
    python3 auction.py collect --date "${2:-$(date +%F)}" "${@:3}"
    ;;
  backfill)
    python3 auction.py backfill --date "${2:-$(date +%F)}"
    ;;
  report)
    python3 report.py --date "${2:-$(date +%F)}" "${@:3}"
    ;;
  noon)
    python3 noon_review.py --date "${2:-$(date +%F)}" ${3:-}
    ;;
  newhigh)
    shift 1
    python3 new_high_pool.py "$@"
    ;;
  judge)
    python3 judge.py "$2" "$3" "$4"
    ;;
  flow)
    shift 1
    python3 board_fund_flow.py "$@"
    ;;
  archive)
    python3 archive_old.py $2
    ;;
  *)
    echo "用法: bash run.sh {review|review2|review-report|overnight|warm|watch|sample|collect|report|noon|newhigh|judge|flow|archive} [参数] [YYYY-MM-DD]"
    exit 1
    ;;
esac
