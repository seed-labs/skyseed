# 里程碑 B 验收（S5 全量）

运行：`run-20261206-163049`（600 s 计划，86 次计划换星，Runner 正常 `drained`）。

## 1. 动态 IP

- UT 日志：`IP assigned by GS: 192.0.2.10`
- UT `svc`：`inet 192.0.2.10/32 scope global svc`
- 卫星中继：`relay_uplink type=REGISTER` / `relay_downlink type=OFFER` / `READY`

## 2. 服务器侧只能看到 GS 公网地址

NAT（计划首批 `nat.masquerade` 真实安装）：

```text
-A POSTROUTING -s 192.0.2.0/24 -o access13 -j MASQUERADE
```

服务器 `s5-echo`（10.150.13.10:9000）的 38 条连接来源全部为：

```text
10.150.13.254:<port>
```

`ss -tn` 实测：

```text
ESTAB 0 0 10.150.13.10:9000 10.150.13.254:45140
```

未出现 `192.0.2.x`。

## 3. 高频切换期间的 TCP echo

- `attachment.jsonl`：90 次有效接入切换（43 颗不同卫星），计划 86 次全部覆盖。
- 第一段 620 s 探针（覆盖前 ~165 s 仿真 / 25 次切换）：5,340 次 echo，7 次 timeout，最大连续 timeout **1**。
- 第二段探针在 300 s 仿真时刻采样：13,556 次 echo，17 次 timeout，最大连续 timeout **1**。
- 服务器 38 次 accept，说明连接在切换中重建但序列持续增长；没有长时间黑洞。

## 可视化

- InternetMap2 live：`http://localhost:8080/pro/map`（运行期间已验证 HTTP 200；实验结束后容器已回收）。
- 3D 地球：`.s5out/scene/globe-3d.html`；静态预览 `.s5out/scene/globe-preview.png`。
- 原始记录：`/mnt/d/program/Graduation2027/.s5out/runs/run-20261206-163049`
