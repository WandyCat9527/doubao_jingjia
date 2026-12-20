#!/bin/bash
# 环境自检：只读检查，不打印任何密钥内容，不上传、不发邮件
cd "$(dirname "$0")/.."
ROOT=$(pwd)
FAIL=0
ok()   { echo "  [OK]   $*"; }
warn() { echo "  [WARN] $*"; }
err()  { echo "  [ERR]  $*"; FAIL=$((FAIL+1)); }

echo "== 1. 基础环境"
PY=$(command -v python3 || true)
if [ -n "$PY" ]; then
  V=$($PY -c 'import sys;print("%d.%d.%d"%sys.version_info[:3])')
  $PY -c 'import sys;sys.exit(0 if sys.version_info>=(3,9) else 1)' \
    && ok "python3 $V" || err "python3 $V < 3.9"
else err "找不到 python3"; fi
command -v git >/dev/null && ok "git $(git --version | awk '{print $3}')" || warn "无 git（不影响运行）"

echo "== 2. 目录与关键文件"
for d in data data/prep data/reports logs; do
  [ -d "$d" ] && ok "目录 $d" || { mkdir -p "$d" && warn "目录 $d 缺失，已补建"; }
done
for f in run.sh config.json judge.py review_engine.py review_report.py common/datasource.py common/close_guard.py; do
  [ -f "$f" ] && ok "文件 $f" || err "缺文件 $f"
done
[ -f data/trade_calendar.json ] && ok "休市日历 data/trade_calendar.json" \
  || warn "缺休市日历，闸门只挡周末（节假日会多跑一次，数据仍写未核实）"

echo "== 3. 配置（只看是否存在与是否还是占位符，不打印内容）"
if [ -f mail_config.json ]; then
  if grep -q "你的发件邮箱\|SMTP授权码（不是登录密码）" mail_config.json 2>/dev/null; then
    warn "mail_config.json 仍是占位符 → 邮件任务需人工填授权码，或全部带 --no-email"
  else ok "mail_config.json 已填写（内容不显示）"; fi
else warn "无 mail_config.json → 邮件不可用，任务需带 --no-email"; fi
[ -f .env ] && ok ".env 存在（内容不显示）" || warn "无 .env（同花顺 Key 为空也能跑）"
grep -q "HITHINK_FINANCE_API_KEY=.\+" .env 2>/dev/null && ok "同花顺 Key 已配置" \
  || warn "同花顺 Key 为空 → 竞价采样自动走新浪回退"

echo "== 4. 网络与你依赖的数据源"
probe() {  # $1=名称 $2=url
  code=$(curl -s -o /dev/null -m 12 -w "%{http_code}" "$2" 2>/dev/null || echo 000)
  case "$code" in
    200|302) ok "$1 ($code)";;
    000) warn "$1 不可达（网络受限或接口变更）";;
    *) warn "$1 返回 $code（可能被限流，运行时会写未核实）";;
  esac
}
probe "腾讯行情 qt.gtimg.cn"        "https://qt.gtimg.cn/q=sh000001"
probe "新浪日K qq.sina"             "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData?symbol=sh000001&scale=240&ma=no&datalen=5"
probe "东财数据中心 datacenter-web" "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_CONCEPT_FUNDFLOW&columns=ALL&pageSize=1&pageNumber=1"
probe "东财三池 push2ex"            "https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0&pagesize=1&sort=fbt%3Aasc&date=20261218"

echo "== 5. 交易日闸门自测"
$PY -m common.close_guard 2026-12-19 >/dev/null 2>&1; c=$?
[ "$c" = "3" ] && ok "周六 2026-12-19 正确判为非交易日" || warn "周六判定异常（退出码 $c）"
$PY -m common.close_guard 2026-12-18 --post >/dev/null 2>&1; c=$?
[ "$c" = "0" ] && ok "交易日 2026-12-18 正确放行" || warn "交易日判定异常（退出码 $c，可能是日K不可达）"

echo "== 6. 归档工具（可选）"
if command -v rclone >/dev/null; then
  ok "rclone 已装：$(rclone listremotes 2>/dev/null | tr '\n' ' ')"
else warn "无 rclone：close 结尾的网盘归档会自动跳过，不影响复盘"; fi

echo "== 7. 定版基线是否已还原进 data/（新机器最容易漏的一步）"
BASE_PREP="_起点数据/prep_20261218"
if [ -d "$BASE_PREP" ]; then
  ok "仓库里有定版基线：$BASE_PREP"
  MISS=""
  for f in review_analysis_2026-12-18.json verdict_review_2026-12-18.json; do
    [ -f "data/prep/$f" ] || MISS="$MISS $f"
  done
  if [ -n "$MISS" ]; then
    err "基线未还原，data/prep 缺：$MISS"
    echo "         → 跑：bash scripts/restore_baseline.sh"
    echo "           不还原就开跑，会从接口重抓出一份与验收基线不一致的分析（不报错，只是数字变了）"
  else
    ok "12-18 基线已在 data/prep（分析/判定都在位）"
  fi
  [ -f data/new_high_pool.json ] && ok "百日新高池 data/new_high_pool.json 在位" \
    || warn "缺 data/new_high_pool.json（收盘第八章会写未核实；可跑 restore_baseline.sh 还原）"
else
  warn "仓库里没有 _起点数据/prep_20261218（若这是精简分发，请向维护者索取基线包）"
fi

echo
if [ "$FAIL" = "0" ]; then echo "== 自检通过（无 ERROR）"; else echo "== 自检发现 $FAIL 项 ERROR，先修再上线"; fi
exit $([ "$FAIL" = "0" ] && echo 0 || echo 1)
