#!/bin/bash
# 生成/安装 5 条定时任务
#   默认只打印将写入的内容（预览），加 --apply 才真正写入，并先备份旧 crontab
#   用法：bash scripts/install_cron.sh [--apply] [--with-watch]
#     --with-watch  额外写入 09:18 watch（仅当手机面板上没有同一条时使用，否则会双发竞价邮件）
set -e
cd "$(dirname "$0")/.."
ROOT=$(pwd)
APPLY=0; WITH_WATCH=0
for a in "$@"; do
  [ "$a" = "--apply" ] && APPLY=1
  [ "$a" = "--with-watch" ] && WITH_WATCH=1
done

TMP=$(mktemp)
cat > "$TMP" <<EOT
# ==== A股复盘系统（doubao_jingjia）定时 ====
# 顺序硬约束：15:33 newhigh < 17:43 close；11:38 noon < 17:43 close
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin:/bin
25 8 * * 1-5  cd $ROOT && bash run.sh overnight >> logs/cron_overnight.log 2>&1
38 11 * * 1-5 cd $ROOT && bash run.sh noon >> logs/cron_noon.log 2>&1
33 15 * * 1-5 cd $ROOT && bash run.sh newhigh >> logs/cron_newhigh.log 2>&1
43 17 * * 1-5 cd $ROOT && bash run.sh close >> logs/cron_close.log 2>&1
EOT
if [ "$WITH_WATCH" = "1" ]; then
  echo "18 9 * * 1-5  cd $ROOT && bash run.sh watch >> logs/cron_watch.log 2>&1" >> "$TMP"
fi
echo "# ==== 结束 ====" >> "$TMP"

echo "== 将写入以下定时（项目目录 $ROOT）："
cat "$TMP"
echo

if [ "$WITH_WATCH" != "1" ]; then
  echo "[提示] 未包含 09:18 watch：假设它已配在手机面板定时里。"
  echo "       若本机也没有，请加 --with-watch，否则竞价链路不会自动跑。"
  echo
fi

if [ "$APPLY" != "1" ]; then
  echo "[预览模式] 未做任何修改。确认无误后执行：bash scripts/install_cron.sh --apply $([ "$WITH_WATCH" = "1" ] && echo --with-watch)"
  rm -f "$TMP"; exit 0
fi

mkdir -p logs
BAK="crontab.bak.$(date +%Y%m%d%H%M%S)"
crontab -l > "$BAK" 2>/dev/null && echo "== 旧 crontab 已备份：$BAK" || { : > "$BAK"; echo "== 原本无 crontab（已建空备份 $BAK）"; }

# 幂等：先剔除本系统的旧块，再追加新块
{ crontab -l 2>/dev/null | sed '/# ==== A股复盘系统/,/# ==== 结束 ====/d'; cat "$TMP"; } | crontab -
rm -f "$TMP"
echo "== 已写入。当前 crontab："
crontab -l
echo
echo "== 提醒：watch 只跑一处；若手机面板已有 09:18 竞价任务，请勿再在本机装 --with-watch。"
