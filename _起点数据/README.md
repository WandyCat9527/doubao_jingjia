# _起点数据 —— 只读基线（任何脚本都不应写入这里）

两个子目录分工不同，都在版本库里，**不要修改、不要删除**：

## `20261218/` 对端起点数据包（外部模型产出的对齐基准）

| 文件 | 内容 |
|---|---|
| `2026-12-18-call-auction-text.md` | 对端 12-18 竞价结论原文 |
| `2026-12-18-close-review-formal-text.md` | 对端 12-18 收盘复盘（正式版）原文 |
| `new_high_pool.json` | 对端百日新高池快照（用于双池对比） |
| `next_auction_prep.json` | 对端次日竞价预备文件 |
| `股票系统状态数据包-20261219.zip` | 上面四个文件的原始压缩包 |

用途：**口径对齐**。任何与本系统跑出来的数字不一致时，先对照这里，判断是取数差异还是判定差异。

## `prep_20261218/` 本系统 12-18 的中间件（自检基线）

`review_analysis / review_facts / verdict_review / auction_picks / noon / next_auction_prep / new_high_pool_2026-12-18 / reversal_candidates / pattern_facts / board_flow / judge_request / archive_manifest` 等 14 个文件。

用途：**部署验收**。新机器上执行

```bash
bash scripts/restore_baseline.sh       # 把这两份基线还原进 data/（已存在则跳过，--force 才覆盖）
bash scripts/smoke_test.sh             # 用 12-18 数据重出 14 章报告，产物落 data_test/，不发邮件
```

能复现出与 `data/reports/12月18日收盘复盘.md` **逐字节一致**（md5 `7efd5aa840ebd5e8ab2f2170b4363a8e`）的报告，说明取数→判定→排版三段链路完整可用。

## 规则

- 这两个目录是**起点**，不是备份：每日新数据写 `data/`，不写这里；
- 基线里的判定是当时模型的结论，**换机器不要重判**，否则自检失效；
- 12-18 之后的真实历史只在 `data/`（不入库），所以新部署的"昨天"就是 12-18。
