# 验证记录（各站汇总统计与差损联算）

日期：2026-11-30。环境：Python 3.11 + NumPy 2 + PostgreSQL 15（本机临时实例，监听 55432），FastAPI TestClient 端到端。Redis 由内存替身承担限流与唤醒；数据规则全部经真实 PostgreSQL 验证。

## 运行

```bash
# 需要可清空的 PostgreSQL 库；每个用例开始前 TRUNCATE 业务表
TEST_DATABASE_URL='postgresql://lab@127.0.0.1:55432/app_test' \
  python3 -m pytest backend/tests -q
```

未设置 `TEST_DATABASE_URL`（回退 `DATABASE_URL`）时数据库用例整体跳过，不影响纯领域函数检查。

## 覆盖与实测

| 要求 | 用例 |
|---|---|
| 各站只交样本数、各列和与交叉积 | `test_stations_submit_only_sufficient_statistics`：请求与响应仅含 `count`/`sums`/`cross`，无原始观测 |
| 差损组照原方差膨胀规则联算 | `test_pooled_diagnostic_matches_row_based_algorithm`、`test_pooled_statistics_reproduce_row_based_result`：联算结果与逐行 `algorithm.evaluate` 逐字段一致 |
| 汇总与拆分无关 | `test_pooled_statistics_are_split_invariant`、`test_merge_matches_single_block`：不同站数/切分得到同一诊断 |
| 晚到更正只认各站同批最高版本 | `test_late_lower_version_is_ignored_higher_version_wins`、`test_first_version_may_arrive_out_of_order` |
| 重试不重复入算 | `test_retry_with_same_key_is_not_counted_twice`：同 `Idempotency-Key` 回读原行，不新增记录；`test_same_key_with_different_payload_conflicts` |
| 三站切分仍逐位一致 | `test_three_station_split_matches_single_block` |
| 已发诊断原样回读 | `test_issuing_diagnostic_freezes_it_for_verbatim_readback`：更正后按版本读回不变 |
| 更正后列全保留则照常取 | `test_live_combination_keeps_serving_when_all_columns_remain` |
| 少一列就停取、等重算获批再接 | `test_dropped_column_suspends_until_approved_recompute`、`test_suspended_combination_reconnects_under_approved_recompute` |
| 并发按取数确认前生效版本判定 | `test_concurrent_fetch_and_correction_follow_lock_order`、`test_fetch_after_correction_uses_new_versions`、`test_fetch_receipt_freezes_pre_confirmation_versions` |
| 取数重试回放回执 | `test_fetch_retry_with_same_key_replays_receipt` |
| 角色与门槛 | `test_role_guards`、`test_combination_requires_approved_diagnostic`、`test_rejected_diagnostic_cannot_activate_a_combination`、`test_unknown_or_unretained_channel_is_refused` |

共 27 项，全部通过（`27 passed`）。

## 口径说明

- **充分统计量联算**：由 `n`、各列和 `s` 与交叉积 `XᵀX` 直接还原相关系数矩阵，再跑原 `algorithm.evaluate_correlation`。数值上与逐行 `algorithm.evaluate` 完全一致；`makeup_pct` 等常数通道仍按原规则归入 `constant_channels` 而不参与回归。
- **最高版本生效**：每站每批按 `version` 只保留最高版本为 `effective`；迟到的低版本入库留痕但不参与合并，重复请求键回读原记录。
- **诊断冻结**：签发时把合并后的充分统计量、各站版本与算法结果一并落库，之后任何更正都不改写；按 `version` 原样回读。
- **差损取数**：模型的在用列组合只要当前有效汇总仍全部保留即照常取；少任一列即把组合置 `suspended` 并在拒绝前提交，之后取数一律停。重算要**后于该组合**签发且经审核 `approve`、且保留组合全部列时，下一次取数才重新接上。
- **并发判定**：取数与更正在批次行锁上串行。取数在锁内读当前 `revision` 与各站 `effective` 版本，回执冻结这些值，因此按“取数确认前生效的批次版本”判定，事后更正不改写回执。
