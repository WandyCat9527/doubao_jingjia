# 部署指南（DEPLOY）

本文件的目标：**换一台机器、换一个 AI 客户端（豆包 / WorkBuddy 等），只读这个仓库就能把它跑起来**，并且知道哪些必须人工配置、哪些跑不了要提前说清。

- 仓库：`https://github.com/WandyCat9527/doubao_jingjia`
- 运行环境：Linux（macOS 亦可）、Python 3.9+（开发验证 3.12）、**零第三方运行时依赖**
- 首次部署约 5 分钟；不需要数据库、不需要容器、不需要前端

---

## 一、给 AI 客户端的一键指令（复制即用）

> 请克隆 https://github.com/WandyCat9527/doubao_jingjia ，依次读 `README.md`、`DEPLOY.md`、`AGENTS.md`，然后在本机完成部署。
>
> 要求：
> 1. 先检查 `python3 --version`（≥3.9）与网络连通性，再执行 `bash scripts/setup.sh`；
> 2. 按 `mail_config.example.json` 生成 `mail_config.json`，**只填占位符，不要向我索要或输出任何真实密码/授权码**，我要自己填；
> 3. 执行 `bash scripts/check_env.sh` 与 `python3 -m pytest tests/ -q`，把结果贴给我；
> 4. 执行 `bash scripts/restore_baseline.sh` 还原 12-18 基线（`setup.sh` 已自动跑过一次，再跑是幂等的），再 `bash scripts/smoke_test.sh`，确认「判定点 17/17、章数 14、md5 与基线一致」三条全过；
> 5. **不要直接装 crontab**：先 `bash scripts/install_cron.sh`（默认只打印将写入的 5 条），我确认后再加 `--apply`；
> 6. 最后明确告诉我：哪些验证通过、哪些必须我人工配置（邮箱授权码、可选同花顺 Key、网盘归档）、哪些功能没有真实数据跑不了。

---

## 二、手动部署步骤

### 1. 环境检查

```bash
python3 --version          # 需 ≥3.9
git --version
curl -s -o /dev/null -w "%{http_code}\n" https://qt.gtimg.cn/q=sh000001   # 200 即可
```

### 2. 拉代码并初始化

```bash
git clone https://github.com/WandyCat9527/doubao_jingjia.git
cd doubao_jingjia
bash scripts/setup.sh
```

`setup.sh` 会做：校验 Python 版本 → 创建 `data/{prep,reports,cache}`、`logs/` → 从 `.env.example` 生成 `.env`（不存在时）→ 检查交易日历文件 → **自动跑一次 `restore_baseline.sh` 把 12-18 定版基线还原进 `data/`（幂等，已存在的跳过）** → 跑 `pytest`（装了 pytest 才跑）→ 打印后续步骤。**它不会装 crontab，也不会改你的邮箱配置，更不会碰任何真实密钥。**

### 2.5 为什么必须有"基线还原"这一步（不做会怎样）

仓库里 `data/` 是不入库的（数据和日志每天都在长），但**定版验收基线专门放在 `_起点数据/prep_20261218/`（1.8 MB，已入库）**，
所以 clone 下来就有，只需要一条命令还原：

```bash
bash scripts/restore_baseline.sh      # 幂等：data/ 里已有的文件一律跳过，要覆盖才加 --force
```

**不还原直接跑会怎样（2026-12-20 实测过，不是推测）：**

- `check_env.sh` 会报 **1 项 ERROR**（第 7 节：基线未还原），并直接给出上面这条命令；
- 硬跑 `bash run.sh review 2026-12-18` 或 `run.sh close 2026-12-18`，会被**基线闸门**挡下（退出码 3），
  打印"该日是定版基线日，但 data/prep 缺文件"与还原命令；
- 也就是说：**不会出现"静默跑出一份看着正常、其实数字全变了"的报告**。这正是加闸门的原因——
  旧版本没有这道闸时，`review_engine.py` 会用当天接口重抓 12-18，写出一份与验收基线不同的分析，
  不报错，只是 md5 从此对不上。

确实需要从接口重抓这一天（例如核对接口是否漂移），显式加 `--force-rebuild` 或 `JINGJIA_ALLOW_REBUILD=1`。

### 3. 配置邮件（唯一必须人工做的一步）

```bash
cp mail_config.example.json mail_config.json
```

填写：

| 字段 | 说明 |
|---|---|
| `smtp_host` / `smtp_port` / `use_ssl` | QQ 邮箱是 `smtp.qq.com` / `465` / `true` |
| `username` | 发件邮箱 |
| `password` | **SMTP 授权码**（不是登录密码，在邮箱设置里单独申请） |
| `to` | 收件人列表 |

不想发邮件也能跑：`run.sh` 各任务带 `--no-email`（`close` 支持 `--no-email`），报告照常落 `data/reports/`。

### 4. 可选：同花顺数据源

`.env` 里 `HITHINK_FINANCE_API_KEY` 留空也能跑——主链路自动走新浪/腾讯/东财免费源。填了则竞价采样与开盘价用同花顺为主源、新浪回退。

### 5. 还原基线 + 冒烟验证

```bash
bash scripts/restore_baseline.sh    # 把 _起点数据/ 还原进 data/（已存在则跳过）
bash scripts/smoke_test.sh          # 用 12-18 数据重出 14 章报告，产物落 data_test/
```

通过标准三条：`判定点 17/17 缺 0`、`章数 14`、报告 md5 `7efd5aa840ebd5e8ab2f2170b4363a8e` 与基线**逐字节一致**。
沙箱跑（`--dry-run`）不会写 `data/reports/`、不会发邮件；产出的报告在 `data_test/<tag>/reports/`，看完可整目录删。

`_起点数据/` 是**只读基线**，任何脚本都不应写入它。

### 6. 安装定时（先预览，后应用）

```bash
bash scripts/install_cron.sh            # 只打印 5 条，不写入
bash scripts/install_cron.sh --apply    # 备份现有 crontab 后写入
```

写入内容（时间段可自行改，但**顺序不能乱**）：

```
25 8  * * 1-5  bash run.sh overnight     # 隔夜消息
09:18          bash run.sh watch          # 竞价全链路（手机面板或 crontab 二选一，别都装）
38 11 * * 1-5  bash run.sh noon            # 午间复盘
33 15 * * 1-5  bash run.sh newhigh         # 百日新高池
43 17 * * 1-5  bash run.sh close           # 收盘复盘 + 归档
```

**去重提醒**：`watch` 如果已经配在手机面板的定时任务里，就不要再装进 crontab——两条都跑会**双发竞价邮件**。

### 7. 备案（归档）到网盘

**先说清楚一件事**：`hidden_files/baidu_archive.py` 的 CLI 上传依赖本机 `rclone` 或 `BaiduPCS-Go`；这台部署机上两者都可能没有，**没有时脚本走"缺工具就跳过"分支，不报错也不上传**——2026-12-21 之前的自动任务就是这样一份都没上去的。所以不要把"脚本没报错"当成"已经归档"。

三种通道，按你部署环境选一个（都失败不影响报告与邮件）：

- **本机工具（全自动，推荐）**：装 `BaiduPCS-Go` 并登录，`bash run.sh close` 末尾的 `baidu_archive.py --zip --upload` 就会真的传；rclone 亦可（需自行确认有百度网盘后端）。
- **对话侧工具（AI 客户端在跑任务时执行）**：本地文件 → 上传取链接 → `python3 hidden_files/baidu_archive.py --resolve-url "<链接>"` 换签名直链（aka 短链是 302，百度侧不跟随）→ 网盘 `file_upload_by_url`。清单由 `python3 scripts/archive_now.py --date <今天> --lean` 给出，每件传完 `--mark <remote>` 回填回执。
- **纯手工**：`python3 -m hidden_files.baidu_archive --date <今天> --zip` 打一个包，自己拖到网盘 `/jingjia/<M月D日>/`。

目录约定：`/jingjia/<M月D日>/{reports,prep,logs,归档包}/`。回执 `data/prep/archive_receipt_<date>.json` 保证幂等；`--mark-zip` 会读 zip 的 `MANIFEST.json`，**只标记包里真有的文件**（漏收项会继续留在待备案里）。

七个定时任务执行末尾都要做这一步，具体每步见 [docs/定时任务与子任务-20261221.md](docs/定时任务与子任务-20261221.md)。

---

## 三、验收清单

逐条勾，全部通过才算部署完成（**最快的路：`bash scripts/verify_install.sh`，末尾出现「== 验收通过」即 1–4 项全过**）：

- [ ] `python3 --version` ≥ 3.9
- [ ] `bash scripts/check_env.sh` 无 ERROR
- [ ] `python3 -m pytest tests/ -q` 全绿
- [ ] `python3 judge.py check review 2026-12-18` 输出「判定点 17，已填 17，缺 0」
- [ ] `python3 review_report.py --date 2026-12-18 --no-email` 出 14 章报告
- [ ] `bash run.sh close --dry-run` 产物落 `data_test/`，`data/reports/` 无新增，无邮件
- [ ] `git status` 干净：没有 `.env`、`mail_config.json`、`*.zip`、`logs/*.log`
- [ ] `git ls-files | grep -E '\.env$|mail_config\.json$|\.zip$|\.log$'` 无输出
- [ ] 邮件测试：只发给自己的小测试一次（真实报告先别群发）
- [ ] `python3 scripts/archive_now.py --date <今天> --lean` 能列出清单（无产物时提示"该任务今日还没有产物"）
- [ ] `python3 scripts/archive_now.py --date <今天> --mark <remote>` 能写回执，再跑一次该文件不再出现（幂等）
- [ ] crontab `crontab -l` 里 7 条时间与顺序正确，且 `watch` 未与面板重复；午间/收盘两条要带内嵌子任务（`run.sh noon` 已内置，收盘 `run.sh close` 已内置）
- [ ] 网盘（若启用）：单文件试传成功，再传一次完整 zip，`file_list` 里 size 与本地一致

### 三·补 验收通过的输出长什么样（照这个逐字比对，不要"感觉跑通了"）

一条命令跑完三项并给结论：

```bash
bash scripts/verify_install.sh      # 末尾出现「== 验收通过」才算部署完成
```

也可以分开跑，期望输出如下（**下面是 2026-12-20 在干净目录实测的原样输出，不是示意**）：

**1）`bash scripts/check_env.sh`** — 只看末尾，必须是：

```
== 7. 定版基线是否已还原进 data/（新机器最容易漏的一步）
  [OK]   仓库里有定版基线：_起点数据/prep_20261218
  [OK]   12-18 基线已在 data/prep（分析/判定都在位）
  [OK]   百日新高池 data/new_high_pool.json 在位
== 自检通过（无 ERROR）
```

`[WARN]` 允许出现且不影响部署：无 rclone、无 `.env`（同花顺 Key 空）、`mail_config.json` 仍是占位符、
休市日历 `holidays` 为空。**出现任何 `[ERR]` 都算没通过**，末尾会是「自检发现 N 项 ERROR，先修再上线」。

**2）`python3 -m pytest tests/ -q`** — 结论行形如：

```
18 passed in 1.03s
```

用例数会随开发增长（只增不减），**判定标准是 `failed` 必须为 0**；出现 `1 failed` 就停下查，不要继续往下部署。

**3）`bash scripts/smoke_test.sh`** — 四个数字必须完全对得上：

```
判定点 17，已填 17，缺 0
[章数] 14
  md5=7efd5aa840ebd5e8ab2f2170b4363a8e  bytes=66009
  [OK] 与基线报告完全一致
  [OK] data/reports 与跑之前完全一致

== 冒烟通过。
```

| 比对项 | 期望值 | 不匹配说明什么 |
|---|---|---|
| 判定点 | `17，已填 17，缺 0` | 判定文件没还原或被改过 → 重跑 `restore_baseline.sh` |
| 章数 | `14` | 报告模板/判定缺失 |
| md5 | `7efd5aa840ebd5e8ab2f2170b4363a8e` | 取数、判定或模板有变动 → 先 `diff` 再上线，别当成"差不多" |
| bytes | `66009` | 同上（md5 对上了 bytes 必然对得上，这条是给人看的） |

> 若 md5 不符但判定点/章数都对，多半是**取数口径被动过**（数据源回退、单位换算、时间窗），
> 这时不要重新生成基线，而是查 `docs/开发记录与验证.md` 最近改动，或问维护者。

**贴给维护者时可以说**：三项命令的完整输出。**不要贴**：`mail_config.json`、`.env` 的任何内容（含授权码、Key）。

---

## 四、故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 早上任务没跑 | 交易日闸门判非交易日 | 看日志 `[闸门]` 行；周末/节假日属正常跳过 |
| `[闸门] 交易日判不了` | 上证日K取不到（网络/接口） | 照跑并标未核实；恢复后自动正常 |
| 竞价报告全「未核实」 | 三池接口 503 或采样错过 | 看 `logs/cron_*.log`；三池恢复后重跑 `bash run.sh collect <date>` |
| 收盘报告第八章池子未核实 | 15:33 池子没跑成功 | 先 `bash run.sh newhigh` 再 `bash run.sh close` |
| 龙虎榜条数偏少 | 17:00 前拉取 | 17:43 后重跑 close；`em_lhb` 已分页取全 |
| 宽度数字与别处不一致 | 口径不同 | 本项目宽度＝东财指数家数（上证+深证，不含北交所）；含北交所的数字只作对照 |
| 归档 errno 1003 | 喂了 aka 短链（302） | 先 `--resolve-url` 转直链 |
| 建出名字是 `%2F...` 的目录 | path 被重复编码 | `make_dir` 传原始中文路径；错建的目录需手动删（网盘工具无删除接口） |
| 邮件发不出 | 授权码错/端口被封 | QQ 用 465+SSL；企业邮箱可能需 587+STARTTLS |

---

## 五、升级与回滚

```bash
git pull                       # 代码更新
bash scripts/check_env.sh      # 自检
python3 -m pytest tests/ -q    # 回归
```

- `data/` 不在版本库，`git pull` 不会覆盖你的历史数据；
- 定时任务改动前 `scripts/install_cron.sh --apply` 会先备份 `crontab.bak.*`；
- 想退回某个版本：`git log --oneline` 找到提交 → `git checkout <sha> -- <file>`（只回退单个文件更安全）。

---

## 六、明确不承诺的事

1. 不承诺任何收益，不含买卖点自动执行、不接券商接口；
2. 数据源是第三方公开接口，随时可能限流/改版，取不到一律「未核实」，不会用昨天的数据冒充今天；
3. 网盘/邮箱属外部服务，失败只记日志，不影响本地报告落盘；
4. 休市日历需每年按交易所公告维护，漏录会多跑一次（数据仍会标未核实）。
