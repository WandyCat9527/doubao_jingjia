#!/bin/bash
# A股竞价系统 一键运行入口
# 用法：
#   bash run.sh intraday 1030|1400|manual [选项]  # 盘中观察（攒证据不定买点；--render-only 按判定重出）
#   bash run.sh close  [YYYY-MM-DD]        # 17:43 收盘复盘一键：引擎取数 → 出十四章报告并发邮件（定时用这条）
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
_date_now() { date '+%Y-%m-%d %H:%M:%S'; }
_baseline_gate() {  # $1=日期；返回 0=可以跑，3=该日有定版基线但 data/ 里没有
  set +e
  python3 -c "import sys;from common import baseline_guard as b;ok,msg=b.check(sys.argv[1]);print(msg if not ok else '',end='');sys.exit(0 if ok else 3)" "$1"
  _b=$?
  set -e
  return $_b
}
_gate() {  # $1=日期 $2=pre|post；返回 0=跑，3=非交易日跳过
  set +e
  if [ "$2" = "post" ]; then python3 -m common.close_guard "$1" --post; else python3 -m common.close_guard "$1"; fi
  _g=$?
  set -e
  return $_g
}
ACTION=$1
DATE=${3:-$(date +%F)}

case "$ACTION" in
  close)
    # 收盘复盘一键（用户 2026-12-19 定版 17:43 跑）：引擎先取数出 analysis/prep，再出报告并发邮件。
    # 为什么定 17:43：龙虎榜 17:00 才全量发布，15:05 跑只能拿到部分榜单（12-18 实测 50/30 条，全量 83/48）。
    # 参数解析：close [日期] [--dry-run|--test] [--test-tag TAG]
    # 沙箱参数必须原样转发给引擎与报告脚本，否则"以为在试跑、实际在正式跑并发邮件"。
    shift                                  # 去掉 close 本身，剩下 [日期] [沙箱参数]
    _d=""; _extra=()
    while [ $# -gt 0 ]; do
      case "$1" in
        --test-tag) _extra+=("--test-tag"); if [ $# -ge 2 ]; then _extra+=("$2"); shift; fi;;
        --dry-run|--test|--no-email) _extra+=("$1");;
        *) if [ -z "$_d" ]; then _d="$1"; else _extra+=("$1"); fi;;
      esac
      shift
    done
    _d="${_d:-$(date +%F)}"
    if printf '%s' "${_extra[*]:-}" | grep -qE -- '--dry-run|--test'; then
      _sandbox=1; echo "[close] $(_date_now) 沙箱试跑（产物落 data_test/，不发邮件、不归档、不查交易日）"
    else
      _sandbox=0
    fi
    echo "[close] $(_date_now) 开始 日期=$_d 附加参数=${_extra[*]:-无}"
    if [ "$_sandbox" = "0" ] && ! _gate "$_d" post; then echo "[close] $(_date_now) 非交易日，跳过"; exit 0; fi
    if ! _baseline_gate "$_d"; then exit 3; fi
    # 收盘档盘中观察：17:43 取的是收盘定格（分时已走完），只为第十一章多一档"收盘时点的承接/形态"，
    # 不单独发信；失败不阻断收盘复盘（第十一章会写"未采集"，不补跑）。
    echo "[close] $(_date_now) 前置盘中观察（档=close，不发信）..."
    python3 intraday.py --date "$_d" --stage manual --label close --no-email "${_extra[@]}" || \
      echo "[close] 盘中观察前置失败：收盘复盘照跑，第十一章 close 档会写「未采集」，不补跑"
    # 引擎只认 --date / --force-rebuild；--no-email 是报告段参数，不能透传给引擎，
    # 否则 review_engine.py 报 unrecognized arguments: --no-email。
    _eng_extra=()
    for _a in "${_extra[@]}"; do [ "$_a" = "--no-email" ] || _eng_extra+=("$_a"); done
    python3 review_engine.py --date "$_d" "${_eng_extra[@]}"
    echo "[close] $(_date_now) 引擎完成，出报告"
    python3 review_report.py --date "$_d" "${_extra[@]}"
    echo "[close] $(_date_now) 报告完成"
    if [ "$_sandbox" = "1" ]; then echo "[close] $(_date_now) 沙箱态：跳过网盘归档"; exit 0; fi
    echo "[close] $(_date_now) 开始网盘归档"
    # 网盘归档（用户 2026-12-19 定：百度网盘 /jingjia/<M月D日>/，统一打成一个压缩包上传）
    # 缺 rclone/BaiduPCS-Go 则跳过、不影响收盘结果
    set +e
    python3 hidden_files/baidu_archive.py --date "$_d" --zip --upload
    echo "[close] $(_date_now) 归档步骤结束（失败不影响复盘交付）"
    set -e
    echo "[close] $(_date_now) 全部完成"
    ;;
  review|review2)
    _rd="${2:-$(date +%F)}"
    if ! _baseline_gate "$_rd"; then exit 3; fi
    python3 review_engine.py --date "$_rd"
    ;;
  review-report)
    _rd="${2:-$(date +%F)}"
    python3 review_report.py --date "$_rd"
    ;;
  overnight)
    # 08:25 隔夜消息：周末/休市日跳过（早盘拿不到当日日K，只按周末+休市日历判）
    _od="${2:-$(date +%F)}"
    if ! _gate "$_od" pre; then echo "[overnight] $(_date_now) 非交易日，跳过"; exit 0; fi
    echo "[overnight] $(_date_now) 开始 日期=$_od"
    python3 overnight.py --date "$_od"
    echo "[overnight] $(_date_now) 完成"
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
  intraday)
    # 盘中观察：bash run.sh intraday 1030|1400|manual [--no-email] [--render-only]
    _st="${2:-manual}"
    shift 2 2>/dev/null || shift
    python3 intraday.py --date "${_st_date:-$(date +%F)}" --stage "$_st" "$@"
    ;;
  noon)
    # 11:38 午间复盘：周末/休市日跳过；中午日K只有半天，仍按周末+休市日历判
    # 顺序：先跑一次盘中观察（档=noon，不单独发信，只落快照供第四章引用）→ 再出午间复盘
    _nd="${2:-$(date +%F)}"
    if ! _gate "$_nd" pre; then echo "[noon] $(_date_now) 非交易日，跳过"; exit 0; fi
    echo "[noon] $(_date_now) 开始 日期=$_nd"
    echo "[noon] 前置盘中观察（档=noon，不发信）..."
    python3 intraday.py --date "$_nd" --stage manual --label noon --no-email || \
      echo "[noon] 盘中观察前置失败：午间复盘照跑，第四章会写「未采集」，不补跑"
    python3 noon_review.py --date "$_nd" ${3:-}
    echo "[noon] $(_date_now) 完成"
    ;;
  newhigh)
    # 15:33 百日新高池：必须先于 17:43 收盘复盘跑完（第八章只读池子文件，不现算）
    shift 1
    _hd="$(date +%F)"
    _prev=""
    for _a in "$@"; do
      case "$_prev" in --date) _hd="$_a";; esac
      _prev="$_a"
    done
    if ! _gate "$_hd" post; then echo "[newhigh] $(_date_now) 非交易日，跳过"; exit 0; fi
    echo "[newhigh] $(_date_now) 开始 日期=$_hd"
    python3 new_high_pool.py "$@"
    echo "[newhigh] $(_date_now) 完成"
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
    echo "用法: bash run.sh {close|review|review2|review-report|overnight|warm|watch|sample|collect|report|noon|newhigh|judge|flow|archive} [参数] [YYYY-MM-DD]"
    exit 1
    ;;
esac
