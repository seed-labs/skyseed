# S5 20 UT 真同步基线

## 修复

共享 schedule origin：

- host 在所有 UT attach 准备完成、Runner 启动前写 `schedule-origin.json`；
- 每个 UT helper 读取同一个 origin；
- 晚到 UT 只 catch up 到当前最新目标，不补跑全部历史切换；
- origin 等待窗口从 30s 延长到 300s，避免前 15 个 UT 在 origin 发布前超时退出。

提交：

```text
f0dd52f  fix: share replay schedule origin across UTs
b4cf694  fix: allow all UTs to receive shared schedule origin
```

## 对齐结果

20 个 UT 的 `schedule_attach` 全部按同一 origin：

```text
scheduled 10s: actual 10.0xx
...
scheduled 570s: actual range 570.006–570.049
```

20 个 UT 全部覆盖 27 个切换点，最大相位差约 49 ms。

## Baseline

```text
total_echoes: 128126
reconnects:   0
all_attached: true
max_consecutive_timeouts: 1
total timeouts: 40
```

逐 UT：

```text
ut1  7112
ut2  7037
ut3  6962
ut4  6887
ut5  6814
ut6  6740
ut7  6664
ut8  6590
ut9  6517
ut10 6445
ut11 6370
ut12 6296
ut13 6224
ut14 6150
ut15 6075
ut16 6000
ut17 5925
ut18 5850
ut19 5772
ut20 5696
```

所有 UT 均无 reconnect；存在从 ut1 到 ut20 的单调梯度，说明同刻并发/资源分配顺序仍然存在，但没有出现流量黑洞。

## 与错相 20 UT 对比

错相 baseline（v9.1）：

```text
113991 / 114015 / 114050
```

真同步：

```text
128126 / 0
```

错相数据仍保留为“错相运行基线”；v9.1 不再代表同步场景。

## Tag 语义

```text
v9.1-s5-20ut      -> 错相 20 UT baseline
v9.2-s5-20ut-sync -> 真同步 20 UT baseline
```
