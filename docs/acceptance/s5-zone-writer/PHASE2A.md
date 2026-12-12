# PHASE2A：10 UT 连续验收

## 5 UT

| 运行 | total_echoes | reconnects |
|---|---:|---:|
| 1 | 29060 | 0 |
| 2 | 29052 | 0 |
| clean commit | 29046 | 0 |

## 10 UT

| 运行 | total_echoes | reconnects | all_attached | max_consecutive_timeouts |
|---|---:|---:|---|---:|
| 1 | 58552 | 0 | true | 1 |
| 2 | 58552 | 0 | true | 1 |
| 3 | 58562 | 0 | true | 1 |
| clean commit | 58518 | 0 | true | 1 |

四次全部 0 reconnect；三次 WIP + 一次干净 commit 复核均稳定在 58.5k 附近。

## 第三次逐 UT

| UT | echoes | reconnects |
|---|---:|---:|
| ut1 | 5953 | 0 |
| ut2 | 5951 | 0 |
| ut3 | 5803 | 0 |
| ut4 | 5701 | 0 |
| ut5 | 5700 | 0 |
| ut6 | 5951 | 0 |
| ut7 | 5951 | 0 |
| ut8 | 5901 | 0 |
| ut9 | 5700 | 0 |
| ut10 | 5951 | 0 |

## 结构性特征

ut4/ut5/ut9（zone-b18-c016，anchor 0665ab63790d）稳定在 5700 附近，比同 anchor 其他 zone 低约 4.2%。三次一致，属于同 zone 共享 access/NAT 路径的结构性吞吐开销。

`max_consecutive_timeouts = 1` 与 5 UT 基线一致，为已知基线值，不是残留断连。

## 归因

地址池修复（6406861）后：

- 2 UT：11403 / 0
- 5 UT：29060 / 29052 / 29046 / 0
- 10 UT：58552 / 58552 / 58562 / 58518 / 0

此前 22/63 次 reconnect 的主因是 GS 地址池把同 zone 第二、第三个 UT 分配到第一个 UT 的 /24，导致 NAT/回程归属错乱，不是同 zone 并发写。

Zone writer 新定位：不作为 reconnect 修复，仅作为更大规模下优化同 zone 4% 吞吐的可选加固；WIP 保留不接线。

## 提交

- 1e8505a zone schedule 数据层
- 6406861 per-UT 静态地址
- c5149eb replay + readiness
- 846e84e idempotent retire
- 干净 commit 复核：10 UT 58518 / 0
