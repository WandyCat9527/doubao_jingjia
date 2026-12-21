# A股竞价与复盘自动化系统（doubao_jingjia）

一套跑在命令行里的 A 股短线盘中工作流：**隔夜消息 → 集合竞价三档采样 → 竞价结论 → 午间复盘 → 百日新高池 → 收盘复盘（十四章） → 次日预备文件 → 网盘归档**，全流程由脚本取数、由大模型判定、报告自动邮件推送。

规则体系来自「龙头战法」。程序**不含任何预置股票名单**，每天的观察板块与个股全部由当日盘面实时推导。**数据由脚本采，判定由大模型做**——脚本只负责取数、计算、校验；定性、归因、排序、情景推演这些判断由模型完成并落进判定文件。

> ⚠️ **免责声明**：本项目仅用于方法论学习与数据整理，不构成任何投资建议，不下单、不接券商。A 股短线风险极高，据此操作盈亏自负。

---

## 1. 每天跑什么（七条定时）

| 时间 | 命令 | 任务 | 产出 |
|---|---|---|---|
| 08:25 | `bash run.sh overnight` | 隔夜消息 | `data/reports/<M月D日>竞价前隔夜消息.md` |
| 09:18 | `bash run.sh watch` | 竞价全链路（内部自带预热） | 三档采样 → 09:25:15 抓终态 → 竞价结论 md |
| 10:30 | `bash run.sh intraday 1030` | 盘中观察（第一档） | `data/reports/<date>-intraday-observation-1030-text.md` |
| 11:38 | `bash run.sh noon` | 午间复盘（**内含盘中观察 noon 档**，不发信） | `data/reports/<M月D日>中午复盘.md` + `…-intraday-observation-noon-*` |
| 14:00 | `bash run.sh intraday 1400` | 盘中观察（第二档） | `data/reports/<date>-intraday-observation-1400-text.md` |
| 15:33 | `bash run.sh newhigh` | 百日新高池 | `data/new_high_pool.json` + 当日快照 |
| 17:43 | `bash run.sh close` | 收盘复盘（14 章，**内含百日新高检查 + 盘中观察 close 档 + 整包归档**） | 收盘复盘 md + `…-intraday-observation-close-*` + 次日预备 + `归档包/` |

顺序硬约束：**15:33 池子必须早于 17:43 收盘**（第八章只读池子文件，不现算）；**11:38 午间必须早于 17:43**（第十一章拿它对账）。

**两档内嵌子任务**（挂在父任务里按顺序跑，不单独发信，档位靠文件名后缀隔离）：

| 父任务 | 子任务 | 谁引用它 |
|---|---|---|
| 11:38 午间 | `intraday --label noon` → 填 `verdict_intraday_<date>_noon.json` | 午间复盘第四章（缺了才回退 10:30 档） |
| 17:43 收盘 | `intraday --label close`（收盘定格）→ 填 `verdict_intraday_<date>_close.json` | 收盘复盘第十一章（按 10:30 → 14:00 → 收盘 引用） |

**每条任务末尾都有备案步骤**：`python3 scripts/archive_now.py --date <今天> [--lean]` 出清单 → 逐件上传到网盘 `/jingjia/<M月D日>/` → 成功一件 `--mark`；收盘另打整包 `归档包/<M月D日>-数据归档.zip`。回执存 `data/prep/archive_receipt_<date>.json`，幂等不重传。

所有任务共用交易日闸门（`common/close_guard.py`）：

- **pre 模式**（08:25 / 11:38）：当日日K还没有或只有半天，只看“周末 + `data/trade_calendar.json` 休市日历”；
- **post 模式**（15:33 / 17:43）：再用上证日K最后一根日期＝当日做硬确认，能兜住日历漏录；
- 判不了（取不到日K）时**照跑并标未核实**，不静默漏跑。休市日历需每年按交易所公告补录。

### 竞价链路内部时序（09:18 一条命令全包）

```
09:18 启动 → 预热（校验预备文件、加载板块与观察单）→ 等时间
09:20:00 第一档采样 → 09:24:00 第二档 → 09:24:30 第三档
09:25:15 抓终态（collect 起跑，三池与开盘价落盘）→ 后台异步板块扫描 → 出竞价结论报告
```

**不需要另配 09:15 预热定时**：预热在 `watch` 内部第一阶段完成。`bash run.sh warm` 只用于手动调试。

---

## 2. 快速开始

**环境**：Python 3.9+（开发验证在 3.12），**零第三方运行时依赖**，全部标准库。能联网即可。

```bash
git clone https://github.com/WandyCat9527/doubao_jingjia.git
cd doubao_jingjia

bash scripts/setup.sh                          # 建目录、生成 .env、跑基础测试
bash scripts/restore_baseline.sh               # 还原 2026-12-18 基线（新机器第一次必跑）
bash scripts/verify_install.sh                 # 一键验收（自检+测试+冒烟，末尾给 通过/未通过）
bash scripts/smoke_test.sh                     # 单跑冒烟：重出 14 章报告，与基线逐字节一致
cp mail_config.example.json mail_config.json   # 填 SMTP（授权码，不是登录密码）
vi mail_config.json
```

详细步骤、AI 一键部署指令、验收清单见 **[DEPLOY.md](DEPLOY.md)**；给其他 AI 客户端的约束见 **[AGENTS.md](AGENTS.md)**。

---

## 3. 设计原则

1. **观察板块是算出来的**：前一日收盘按主线三条与梯队延续动态筛板块写进预备文件；竞价当天只逐板块逐股核对预期，不临时挑板块。
2. **零预置名单**：`config.json` 只有指数代码、阈值、概念命名这类规则。
3. **只用当时已知的信息**：竞价报告不用盘中/收盘结果倒推；采样缺失或超时一律标「未核实」，不编造。
4. **数据源分工固定**（2026-12-19 定版《数据源用途对照表》）：

| 用途 | 主源 | 回退 |
|---|---|---|
| 竞价三档采样、开盘价 | 同花顺 | 新浪 |
| 指数（收盘/成交额） | 新浪 | 腾讯指数快照 |
| 涨停/炸板/跌停三池 | 东财（push2ex） | — |
| 板块扫描（竞价） | 东财概念板块榜 | 无（失败写未核实） |
| 分时（反转核查、均价承接） | 东财 trends | 腾讯分时 |
| 日K / 5日涨幅 / 平台高点 | 新浪 | — |
| 市场宽度 | 东财指数涨跌平家数字段（上证+深证，不含北交所） | 东财涨跌分布（含北交所，需标注） |
| 龙虎榜 | 东财数据中心（分页取全） | — |
| 百日新高池 | 腾讯快照 + 新浪日K + 东财行业概念 | — |

5. **判定与取数分离**：`judge.py` 管判定闸门（请求单 → 模型判定 → 校验覆盖 → 重出报告），脚本不替模型下结论。

---

## 4. 目录结构

```
run.sh                 一键入口（close/overnight/watch/noon/newhigh/intraday/... 见 run.sh 头部注释）
intraday.py            盘中观察（10:30/14:00/手动）：攒证据、15 个判定点、只发本人
concept_boards.py      概念口径（2026-12-21）：批量查东财概念标签、按池聚合、名单外涨停补标（只给证据）
config.json            规则配置（无个股名单）
auction.py             竞价采样、抓终态、板块扫描
auction_watch.py       竞价守时监控（watch 的调度壳）
overnight.py           隔夜消息
noon_review.py         午间复盘
review_engine.py       收盘复盘引擎（取数 + 分析 + 预备文件）
review_report.py       收盘复盘报告排版（十四章）
review_extra.py        复盘补充取数（龙虎榜、宽度、备选验证等）
new_high_pool.py       百日新高池
judge.py               判定闸门（request/check/render）
report.py              竞价结论报告
common/
  datasource.py        所有数据源封装（东财/新浪/腾讯/同花顺）
  signals.py           四条信号
  model_gate.py        判定闸门
  reversal.py          日内反转形态候选
  volref.py            涨停价/涨跌幅上限/竞价昨量分档（竞价与盘中同源）
  forms_live.py        三梯队 11 类形态盘中量化筛（复用 volref/is_tianliang/signals/reversal）
  concept_filter.py    概念题材清洗
  auction_picks.py     竞价备选候选（draft，模型定稿）
  close_guard.py       交易日闸门
  sandbox.py           测试数据隔离（--dry-run/--test → data_test/）
  mailer.py            邮件（HTML + 纯文本，无附件；表格转 <table>、股票名自动加粗）
  stock_names.py       全市场股票名称字典（读 data/cache/em_industry_map_*.json，供邮件加粗）
data/                  运行数据（不入库）
  prep/                取数、判定、竞价备选、次日预备文件
  reports/             对外报告 md
  cache/               K线等缓存（可随时删，自动重建）
docs/                  设计文档与口径说明（见 docs/INDEX.md）
hidden_files/
  baidu_archive.py     网盘归档（打包 / 上传 / 短链转直链）
  面板提示词-收盘归档.txt  手机面板定时任务的提示词原文
data_template/         模板（休市日历等），setup 时复制进 data/
scripts/               部署与运维（setup / check_env / restore_baseline / verify_install / smoke_test / install_cron）
bash scripts/install_cron.sh --apply --failover   # 只装"兜底"七条（App 定时为主时用，当天已有产出就跳过）
tests/                 单元测试（pytest，非运行时依赖）
_起点数据/
  20261218/            对端起点数据包（只读，口径对齐基准）
  prep_20261218/       本系统 12-18 中间件（只读，部署自检基准）
local/                 早期"本机版"独立包（保留参考，非主线，无需部署）
```

部署后第一次务必先 `bash scripts/restore_baseline.sh` 把基线还原进 `data/`，再 `bash scripts/verify_install.sh` 验收
（等价于 check_env + pytest + smoke_test 三项，末尾直接给「== 验收通过」）。

---

## 5. 收盘复盘十四章（报告骨架）

开头结论（做/轻仓试/放弃 + 仓位）→ 一、市场宽度与量能 → 二、高标池与量价 → 三、板块强弱 → 四、生命周期 → 五、证据判定 → 六、龙虎榜及资金结构 → 七、产业逻辑与催化 → 八、百日新高互证 → 九、监管结论 → 十、形态候选 → 十一、午间判断验证 → 十二、当日竞价备选验证 → 十三、四条结论 → 十四、明日观察名单与情景预案。

- 判定点 17 个，全部由模型填写，缺一个 `judge.py check` 就报缺；
- 第十四章固定四类分组：**龙头 / 梯队股 / 低位助攻 / 风险股**，并写情景 A（强化）/ B（分化）/ C（退潮）的触发条件与动作，次日竞价对号入座、不临场改口径；
- 报告正文不用表格（邮件是文字版），表格只出现在池子邮件。

---

## 6. 数据与存储

| 内容 | 位置 | 保留 |
|---|---|---|
| 业务数据（报告/取数/判定/池子快照） | `data/` | 永久，约 1.8 MB/交易日，一年约 430 MB |
| K线缓存 | `data/cache/` | 可随时 `rm -rf`，自动重建 |
| 测试产物 | `data_test/<tag>/` | 隔离，实盘不读写 |
| 调试归档 | `data_test_archive/` | 可整目录删 |
| 每日备份包 | `data/prep/<M月D日>-数据归档.zip` | 约 0.4 MB/日 |
| 异地归档 | 网盘 `/jingjia/<M月D日>/` | 每日一个 zip |

**GitHub 存的是代码与文档，不是备份**：`data/`、`logs/`、`*.zip`、`mail_config.json`、`.env` 全部不入库。

---

## 7. 测试与安全

```bash
python3 -m pytest tests/ -q          # 单元测试（pytest 仅测试用，运行时不需要）
bash scripts/check_env.sh            # 环境自检（不打印密钥）
bash run.sh close --dry-run          # 沙箱跑，产物落 data_test/，不发邮件
```

- **正式跑不允许混测试数据**：`--dry-run/--test/--test-tag` 一律写 `data_test/`，且强制不发邮件；
- 密钥只在 `mail_config.json` / `.env`，两者都在 `.gitignore`；
- 网盘归档失败、邮件失败都**不影响**复盘结果落盘，只记日志。

---

## 8. 已知边界

1. 东财 `push2` 系列接口会整段 503，宽度/板块列表需走 datacenter 同源报表兜底，取不到时写未核实；
2. 龙虎榜 17:00 后才全量发布，所以收盘定在 17:43（15:05 跑只能拿到部分榜单）；
3. 竞价三档指示价轨迹无法历史回溯，回填模式下末段上跳恒为未核实；
4. 概念板块 5/10 日累计资金需脚本自算，东财只给当日档；
5. 网盘归档走对话侧工具时需“短链转直链”（aka 短链是 302、百度侧不跟随跳转）；本机 rclone 方式无此问题。

---

## 9. 文档

- [DEPLOY.md](DEPLOY.md) — 部署步骤、AI 一键指令、验收清单、故障排查
- [AGENTS.md](AGENTS.md) — 给其他 AI 客户端的执行约束
- [docs/定时任务与子任务-20261221.md](docs/定时任务与子任务-20261221.md) — 七条定时 + 两档内嵌子任务 + 备案时机（照这张表配 cron 即可）
- [docs/盘中观察落地说明-20261221.md](docs/盘中观察落地说明-20261221.md) — 盘中观察口径、形态筛复用、档位隔离、内嵌子任务、归档查错记录
- [docs/概念口径落地说明-20261221.md](docs/概念口径落地说明-20261221.md) — 概念口径：概念标签聚合、名单外补标、四处接入、取数回退与已知边界
- [docs/竞价一字口径-0925撮合价-20261220.md](docs/竞价一字口径-0925撮合价-20261220.md) — 一字用 09:25 撮合价判定
- [docs/INDEX.md](docs/INDEX.md) — 全部设计文档索引（数据源对照表、四任务分工、信号口径、池子规则、归档流程等）
- [docs/study/README.md](docs/study/README.md) — 龙头战法原始语料（978 篇）+ 8 份研读笔记（第三方原文，仅个人学习）

## 10. License

见 [LICENSE](LICENSE)。
