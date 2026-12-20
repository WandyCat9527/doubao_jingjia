#!/bin/bash
# 首次部署初始化：只做"建目录 + 生成配置骨架 + 跑测试"，不碰 crontab、不发邮件、不改业务数据
set -e
cd "$(dirname "$0")/.."
ROOT=$(pwd)
echo "== 部署开始：$ROOT"

# 1) Python 版本
PY=$(command -v python3 || true)
[ -z "$PY" ] && { echo "[ERROR] 找不到 python3"; exit 1; }
VER=$($PY -c 'import sys;print("%d.%d"%sys.version_info[:2])')
echo "== python3 $VER"
$PY -c 'import sys;sys.exit(0 if sys.version_info>=(3,9) else 1)' || { echo "[ERROR] 需要 Python 3.9+"; exit 1; }

# 2) 目录
mkdir -p data/prep data/reports data/cache logs
echo "== 目录就绪：data/{prep,reports,cache} logs"

# 3) 配置骨架（不覆盖已有）
[ -f .env ] || { cp .env.example .env; echo "== 已生成 .env（同花顺 Key 可留空）"; }
if [ ! -f data/trade_calendar.json ] && [ -f data_template/trade_calendar.json ]; then
  cp data_template/trade_calendar.json data/trade_calendar.json
  echo "== 已放入休市日历模板 data/trade_calendar.json（holidays 为空，请按交易所公告逐年补录）"
fi
[ -f data/trade_calendar.json ] || echo "[WARN] 缺 data/trade_calendar.json（休市日历），闸门会退化为只看周末"
if [ ! -f mail_config.json ]; then
  cp mail_config.example.json mail_config.json
  echo "== 已生成 mail_config.json —— 请填 SMTP 授权码；不填则所有任务都要带 --no-email"
fi

# 4) 基线数据：直接还原进 data/（幂等，已存在的文件跳过，不覆盖你跑出来的数据）
if [ -d "_起点数据/20261218" ]; then
  echo "== 基线数据在位：_起点数据/20261218（只读，任何脚本都不应写入）"
else
  echo "[WARN] 未见 _起点数据/20261218，冒烟跑历史日期会缺输入"
fi
echo "== 还原 12-18 基线到 data/（已存在的跳过；要覆盖加 --force）"
bash scripts/restore_baseline.sh || echo "[WARN] 基线还原未完成，跑历史日期前请手动执行 bash scripts/restore_baseline.sh"

# 5) 单元测试（有 pytest 才跑，运行时不需要第三方依赖）
if $PY -c 'import pytest' 2>/dev/null; then
  echo "== 跑单元测试"
  $PY -m pytest tests/ -q || { echo "[ERROR] 测试未通过，先修再上线"; exit 1; }
else
  echo "[SKIP] 未安装 pytest，跳过测试（可用 pip install pytest 后自行跑）"
fi

cat <<'EOT'

== 初始化完成。下一步：
   1) 填 mail_config.json（SMTP 授权码）；不填则任务都要带 --no-email
   2) bash scripts/check_env.sh           # 环境自检（只读，不打印密钥；会检查基线是否已还原）
   3) bash scripts/restore_baseline.sh    # 还原 2026-12-18 只读基线（上面已自动跑过一次，幂等）
   4) bash scripts/smoke_test.sh          # 验收：判定 17/17、章数 14、md5 与基线一致
   5) bash scripts/install_cron.sh        # 只预览 5 条定时；确认后 --apply
EOT
