# 同步 20 UT 数据解释

## 两次同步运行

| 运行 | total_echoes | reconnects | max_consecutive_timeouts | total timeouts |
|---|---:|---:|---:|---:|
| 1 | 128126 | 0 | 1 | 40 |
| 2 | 128077 | 0 | 1 | 40 |

逐 UT 均为单调梯度：

```text
ut1  7112 / 7107
...
ut20 5696 / 5695
```

两次几乎完全复现。

## 梯度来源：echo 有效窗口长度，不是路径质量

同步运行的 echo 首包都是启动后约 2.0s，但 20 个 echo 客户端是串行启动的：

```text
ut1  echo start 3370.9
ut2  echo start 3378.5  (+7.6s)
...
ut20 echo start 3512.3  (+141s)
```

每个 UT 的 echo 计数与有效窗口长度严格成比例：

```text
ut1  echo 7112, duration 711.2s
ut20 echo 5696, duration 570.0s
全组: echoes / duration = 9.996 /s
```

所以：

```text
ut1→ut20 的 1416 差异 = echo 启动时间差异
不是 ut20 路径更差，也不是 NAT/表项顺序导致
```

## 128k vs 错相 114k 的来源

错相 20 UT 的每个 UT echo 有效窗口都约：

```text
570.4s
```

同步 20 UT 的平均有效窗口：

```text
640.9s
```

比例：

```text
640.9 / 570.4 ≈ 1.1235
```

和总数比例一致：

```text
128126 / 114050 ≈ 1.1234
```

而两组 echoes/duration 都约：

```text
10.0 /s
```

所以 12% 不是“同步路径更快”，而是 **同步运行的 echo 生命周期/采集窗口更长**。  
错相运行的每个 echo 都在约 570s 结束；同步运行中早期 UT 的 echo 延续到约 711s，拉高了总数。

比较 v9.1/v9.2 时必须用：

```text
echoes / 有效窗口时长
```

而不是直接比 total_echoes。

## 关键口径：schedule_attach 对齐 ≠ echo 观测窗口对齐

同步运行中：

```text
20 个 UT 的 schedule_attach 最大相位差约 49ms
每个 UT 的 schedule_attach 总数 = 26（加初始 attach 共 27 个切换点）
echo 首发时间都在启动后约 2s
```

但 echo 客户端串行启动，ut1 到 ut20 的 echo start 差约 141s，因此每个 UT 的 echo 窗口覆盖不同阶段：

```text
ut1: echo 先启动，第一个被观测到的 schedule_attach 在 echo start +151s
ut20: echo 后启动，第一个被观测到的 schedule_attach 在 echo start +10s
```

实际统计（sync 第 2 次）：

```text
每个 UT 的 echo 窗口观测到 25 个 schedule_attach
（26 个 scheduled attach 中最后边界差 1 个）
schedule_attach 本身覆盖 26 个，加初始 attach = 27 个切换点
```

所以不能把：

```text
"schedule_attach 覆盖 27 个切换点"
```

误写成：

```text
"20 个 UT 的 echo 都观测了 27 个切换点"
```

## total timeouts 的归一化

`total timeouts = 40` 是 20 个 UT 在各自 echo 窗口内的总和：

```text
20 次启动前 timeout
20 次切换窗口 timeout
```

它不是：

```text
20 UT × 同一时刻并发 timeout
```

解读“同刻切换丢包”时，应按：

```text
该切换点被多少个 UT 的 echo 窗口观测到
```

归一化，不能直接用 40 除以 27×20。

## 已知运行编排特征

```text
20 个 echo 客户端串行启动
ut1 → ut20 相差约 141s
```

这是当前容器/helper/echo 启动编排的已知特征，不是 bug。  
它不影响“schedule_attach 同步”的结论，但影响 total echoes/timeouts 的绝对值对比；未来若要求 20 个 UT 同时开始发 echo，再改启动编排，当前不修。

## 对 Zone writer 的判断

真同步 20 UT、两次复现：

```text
0 reconnect
max_consecutive_timeouts = 1
total timeouts = 40
```

说明 20 UT 同 zone 同 anchor 同刻切换，在当前离线实现下没有触发断连。

Zone writer 触发条件：

- 50+ UT 同 zone；
- 或按 echo 观测窗口归一化后，total timeouts 显著上升且集中在切换窗口；
- 或 max_consecutive_timeouts > 1 / reconnect 出现。

即使触发，也要先区分：

```text
同刻并发写共享表
vs
echo 窗口差异/运行编排问题
```

避免把编排问题误判为并发问题。
