# S5 20 UT 同 zone 基线

## 场景

```text
224 nodes: 172 satellites + 32 GS + 20 UT
全部 zone-b18-c016
全部 anchor starlink-gateway-ba263972df57
每 UT 28 颗卫星
zone schedule: 27 个切换时刻，20 UT 对齐
```

## 三次 baseline

| 运行 | total_echoes | reconnects | max_consecutive_timeouts | total timeouts | all_attached |
|---|---:|---:|---:|---:|---|
| 1（后台） | 113991 | 0 | 1 | 40 | true |
| 2（后台） | 114015 | 0 | 1 | 40 | true |
| 3（前台 + Live map） | 114050 | 0 | 1 | 40 | true |

逐 UT 三次均在 5700–5704，无低于 5000 的异常 UT。

## 4% 结构性开销

20 UT 全部同 zone、同 anchor，逐 UT 约 5700；同 anchor 其他 zone 约 5950。  
三次一致，约 −4.2%，确认是同 zone 共享 access/NAT 路径的确定性开销，不是个别 UT 故障。

## 40 次 timeout 拆分

```text
20 次启动前 timeout
20 次切换窗口 timeout
```

切换窗口 timeout 分散在不同 UT/不同 switch，每 UT 最多 1 次，max_consecutive=1。  
不是同刻并发踩踏，暂不归因于 Zone writer。

## 标准测试方式

已固化：

```text
20 UT 前台运行 + Live map
```

终端：

- 只显示 elapsed 和汇总；
- 没有逐 UT echo 实时摘要。

实时状态：

```text
http://localhost:8080/pro/map
```

最终逐 UT 数据从 run_multi 输出或 per-UT jsonl 获取。

## 容器

run_multi 结束后：

```text
docker ps -q | wc -l = 1
```

仅保留 `skyseed-internet-map` 容器用于可视化；20 UT 的 224 节点容器已全部清理。  
运行期间曾达到 247 个容器，结束后回落到 1。

## 相关提交

```text
1e8505a  zone handover schedules
6406861  per-UT static service address
c5149eb  replay + readiness
846e84e  idempotent retire
cd5aaee  v9.0-s5-10ut docs
f55ba75  data-mesh >255 fix
cef3b26  archive placeholder/link-local
c628d07  live-map UT count label
```
