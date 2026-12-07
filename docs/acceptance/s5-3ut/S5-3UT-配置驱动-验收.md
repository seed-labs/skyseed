# 配置驱动 3 UT + S5 验收

本轮把实验从单 UT 扩展为 `experiment.yaml` 驱动：UT 数量、经纬度、星座、加速周期和地址池都由一个文件决定。

## 一个文件

`examples/s4_handover/experiment.yaml`：

```yaml
constellation: S5
num_uts: 3
locations:
  - [26.2, -4.2]
  - [40.0, -74.0]
  - [35.6, 139.7]
period_s: 1200
ut_pool: 192.0.2.0/22
duration: 600
```

加载器支持 `SKYSEED_EXPERIMENT` 指定其他 YAML；星座可写 `S5` 或 `[S1, S5]`；不写 `locations` 时在覆盖区随机取点。

## 3 UT bootstrap 结果

| UT | 位置 | Zone | 初始卫星 | 锚点 GS | GS 地址池 |
|---|---|---|---|---|---|
| ut1 | 26.2, -4.2 | zone-b15-c021 | s5-orbit-004-satellite-0028 | starlink-gateway-299ae9f9410c | 192.0.2.0/24 |
| ut2 | 40.0, -74.0 | zone-b17-c011 | s5-orbit-001-satellite-0030 | starlink-gateway-7471cdf54b56 | 192.0.3.0/24 |
| ut3 | 35.6, 139.7 | zone-b16-c036 | s5-orbit-001-satellite-0042 | starlink-gateway-2e95279ba978 | 192.0.4.0/24 |

三个锚点互不重复。NYC 在 S5 壳层 epoch 时刻没有 5° 以上卫星，规划器在 6 h 内搜索共同覆盖时刻，最终从 **+4140 s** 开始 600 s 仿真；这是 S5 单壳层覆盖间隙导致的，不是失败。

## 验收数据

运行：`run-20261207-130903`，600 s 计划，3 个 UT 并发。

| 指标 | ut1 | ut2 | ut3 |
|---|---|---|---|
| GS 分配地址 | `192.0.2.10` | `192.0.3.10` | `192.0.4.10` |
| 注册 | 成功 | 成功 | 成功 |
| attachment 切换 | 23 | 22 | 22 |
| 计划切换 | 23 | 22 | 22 |
| TCP echo 成功 | 12,206 | 10,793 | 11,475 |
| timeout 次数 | 9 | 11 | 11 |
| 最大连续 timeout | **1** | **1** | **1** |
| 服务器看到的来源 | 仅 `10.150.13.254` | 仅 `10.150.3.254` | 仅 `10.150.22.254` |

汇总：

- 3 个 UT 全部注册、全部 `ATTACHED`。
- 总切换 **67 次**（23 + 22 + 22），与计划一致，600 s 内约 20 次/UT。
- 3 路 TCP echo 合计 **34,474** 次成功，最大连续 timeout **1**（≤2）。
- 3 台服务器来源全部是各自 GS 的 access 地址，未出现任何 `192.0.2/3/4.x`。
- NAT 规则按 UT 分别安装：`192.0.2.0/24 -> access13`、`192.0.3.0/24 -> access3`、`192.0.4.0/24 -> access22`。

原始数据：`.s5out-multi/observations/metrics-multi.json`；计划：`.s5out-multi/build.json`；每 UT 附件日志：`.s5out-multi/runs/run-20261207-130903/ut*/attachment.jsonl`。

## 代码改动

- 新增 `examples/s4_handover/experiment.yaml` 与 `experiment/ut/experiment_config.py`。
- `scene.py`：读 YAML，循环 `num_uts`，每个 UT 独立 `/24` 池与 Zone。
- `bootstrap.py`：多 UT 循环、不同 GS 约束、每个 UT 一个 `UtAccessPlan`。
- `routing.py`：每个 UT 的锚点/前缀分别锁进 `_associations` 和 push 规则。
- `simu.py`：共同覆盖时刻搜索、每 UT NAT 翻译、`handover_schedules`。
- `node_configs.py`：3 份 UT 配置 + 每星 `gs_by_ut`/`labels` + 每锚点地址池。
- `attachment.py`：每 UT 独立接口 `ssut1/2/3`、接入地址、execution 文件、无缓冲读导致的等待已修复。
- `run_multi.py`：3 个 echo server、3 条控制 veth、67 条数据 mesh、3 个 attachment、3 个回程 watcher。
- `setup_data_mesh.py`：按 UT 生成 serving-satellite → anchor 的静态 veth。

## 运行

```bash
SKYSEED_OUTPUT=$PWD/../../.s5out-multi \
SKYSEED_PROJECT=s5multi SKYSEED_AGENTS=1 \
python run_multi.py
```

单 UT 旧路径 `run.py` 仍可用；三 UT 用 `run_multi.py`，两者都读同一份 `simu.py` 产物。
