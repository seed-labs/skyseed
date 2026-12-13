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

这不是业务吞吐提升，比较 v9.1/v9.2 时必须用：

```text
echoes / 有效窗口时长
```

而不是直接比 total_echoes。

## 对 Zone writer 的判断

真同步 20 UT、两次复现：

```text
0 reconnect
max_consecutive_timeouts = 1
total timeouts = 40
```

说明 20 UT 同 zone 同 anchor 同刻切换，在当前离线实现下没有触发断连。

Zone writer 触发条件仍为：

- 50+ UT 同 zone；
- 或 total timeouts 显著上升且集中在切换窗口；
- 或 max_consecutive_timeouts > 1 / reconnect 出现。

当前 20 UT 不满足，不接线。
