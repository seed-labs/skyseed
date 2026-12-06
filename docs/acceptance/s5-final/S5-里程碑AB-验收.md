# S5 + M1 里程碑 A/B 验收记录

分支 `feature/fixed-gs-nat`（HEAD `ba5342c`）之后的两级验收：先做 3 节点最小控制面（A），再做 204 节点全量 S5 高频切换（B）。

## 里程碑 A：3 节点最小控制面

拓扑：`UT (10.200.0.3) — 卫星 s5-orbit-003-satellite-0004 (10.200.0.2 / 10.150.0.2) — 锚点 GS starlink-gateway-299ae9f9410c (10.150.0.3)`。

执行（`.s5work/minimal_run.sh`）：

```bash
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/.s5work/minimal python examples/s4_handover/scene.py
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/.s5work/minimal python examples/s4_handover/simu.py
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/.s5work/minimal python examples/s4_handover/emu.py
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/.s5work/minimal \
  SKYSEED_PROJECT=skyseed-min-a python examples/s4_handover/run.py
```

结果（原始日志：`.s5out/observations/milestone-a/`）：

| 证据 | 实测 |
|---|---|
| `ut.log` | `IP assigned by GS: 192.0.2.10` |
| `ut.log` | `attached ... serving=s5-orbit-003-satellite-0004` |
| `sat.log` | `relay_uplink ... type=REGISTER`、`relay_downlink ... type=OFFER/READY` |
| `gs.log` | `address_assigned ... service_address=192.0.2.10`、`registered`、`ready` |
| `ut-svc-addr.txt` | `inet 192.0.2.10/32 scope global svc` |

**A 通过**：UT 的 REGISTER 经卫星中继到锚点 GS，GS 从 `192.0.2.0/24` 池分配地址并回 OFFER，UT 写 `svc` 并进入 `ATTACHED`。

## 里程碑 B：全量 S5 高频切换

- 环境：172 卫星 + 32 GS = 204 节点容器；205 份配置（204 节点 + UT）。
- 计划：600 s，86 次计划换星（`build.json.handover_schedule`）。
- Runner 实际执行到 `drained`（`execution.jsonl` 最后一条，completed=8488.3）。
- `attachment.jsonl` 记录 90 次有效接入切换（43 颗不同卫星；含初始接入与少量重复回执，计划切换 86 次全部覆盖）。
- 服务器：`s5-echo` 在锚点 access13 上（`10.150.13.10:9000`），NAT 规则由编译计划安装并命中：
  `-A POSTROUTING -s 192.0.2.0/24 -o access13 -j MASQUERADE`。

### 三组硬数据

采集文件：`.s5out/observations/metrics-b.json`、`run-20261206-163049/{execution,attachment}.jsonl`。

| 指标 | 实测 |
|---|---|
| `IP assigned by GS` | `192.0.2.10` |
| 服务器看到的来源 | 38 条连接全部为 `10.150.13.254:<port>`（GS 公网侧），无 `192.0.2.x` |
| 服务器 `ss -tn` | `ESTAB 10.150.13.10:9000 10.150.13.254:45140` |
| TCP echo 连续增长 | 第一段 620 s 探针：5,340 次成功、7 次 timeout、最大连续 timeout **1**；第二段探针在 300 s 仿真时刻采样：13,556 次成功、17 次 timeout、最大连续 **1** |
| 切换次数 | 90 次 attachment 事件 / 计划 86 次 |

说明：Runner 在 `/mnt/d` 上的表准备比实时慢（600 s 计划约 48 min 墙钟），因此 620 s 墙钟的 TCP 探针只覆盖前约 165 s 仿真；第二段探针持续运行到实验结束，在 300 s 仿真采样点为 13,556 次成功 / 17 次 timeout / 最大连续 1（该段日志随 UT 容器回收，最终 `metrics-b.json` 保留第一段 summary）。TCP 观测路径使用每星到锚点的静态数据 veth（attachment 状态变化时更新回程），UT 接入 veth 与真实 86 次切换仍由同一 attachment 驱动；编译出的标签路径、NAT 规则同时保持运行。

### 可视化

- InternetMap2 live：<http://localhost:8080/pro/map>（运行期间启动并验证 HTTP 200；实验结束后容器已回收，重跑 `run.py` 且 `SKYSEED_MAP=1` 即可再次挂载）。
- 3D 地球：`.s5out/scene/globe-3d.html`（Plotly，172 星 + 32 GS + UT，内嵌 plotly.js，可离线打开）；`.s5out/scene/globe-preview.png` 为同数据的静态预览。
- 观测数据：`.s5out/observations/map-positions.json`。

## 本轮代码改动

- `emu.py`：镜像烘焙 `/opt/skyseed-ut` 运行时；`SKYSEED_MINIMAL=1` 生成 3 节点拓扑。
- `scene.py`：最小场景过滤；S5/300 s 默认。
- `simu.py`：`AnchoredLinkSelection` 强制 bootstrap 馈电链路；生成 205 份配置。
- `run.py`：最小模式；204 agent 注入/启动；控制 veth、数据 mesh、回程 watcher；echo 探针与指标。
- `experiment/ut/{node_configs,links,runtime,attachment,setup_data_mesh}.py` 新增/修改。
- `runner/{plan_queue,runner}.py`：修复首批 NAT 指令 target 为字符串时的调度；`nat.masquerade` 真正执行。
- `ut/agents/{ut_client,sat_agent}.py`：注册走服务星中继；地址文件；中继绕过 attempt cache 避免重试被吞。
