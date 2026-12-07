# NEXT_STEP — S5 + 动态 IP + 中继控制面（交接）

本文件给下一个会话用：现状、已验证结论、剩余任务与坑。代码在 `feature/fixed-gs-nat`。

## 本轮（2026-12-06）已完成

- **里程碑 A 通过**：3 节点最小控制面（UT → 单星 → 锚点 GS），UT 日志
  `IP assigned by GS: 192.0.2.10`，卫星日志有 `relay_uplink`，GS 有 `registered/ready`。
  日志：`.s5out/observations/milestone-a/`。
- **里程碑 B 跑通**：172 星 + 32 GS 全量起容器，205 份配置注入，204 个 agent 启动；
  Runner 正常 `drained`，`attachment.jsonl` 90 次接入切换（计划 86 次）；
  NAT 规则真实命中，服务器 38 条连接来源全是 `10.150.13.254`；
  TCP echo 5,340 次 / 7 次 timeout / 最大连续 1（第一段 620 s 探针）。
  见 `.s5out/observations/metrics-b.json`、`S5-里程碑AB-验收.md`。
- 关键修复：`runner/plan_queue.py` 首批 `nat.masquerade` target 是字符串，原实现按字符迭代，
  NAT 指令从未执行；`emu.py` 烘运行时；控制 veth 与控制面中继旁路 BPF；`sat_agent`
  中继不再被 transport attempt cache 吞掉。
- 已知限制：`/mnt/d` 上 Runner 表准备约比实时慢 4–5 倍（600 s 计划约 48 min 墙钟）；
  handover 的 M1 PREPARE 路径只验证到注册/中继，86 次切换由附件状态驱动。

## 配置驱动多 UT（2026-12-07）

- 新增 `examples/s4_handover/experiment.yaml`：`constellation`、`num_uts`、`locations`、
  `period_s`、`ut_pool`、`duration` 一个文件控制。
- `scene.py` 读 YAML 生成每 UT 的 `/24` 池；`bootstrap.py` 循环选星并强制不同锚点；
  NYC 在 S5 epoch 有覆盖间隙，规划器自动搜索共同覆盖时刻（3 UT 实测 +4140 s）。
- `run_multi.py`：3 个 echo server、3 条控制 veth、67 条数据 mesh、3 个 attachment。
- 3 UT 实测：IP `192.0.2.10/192.0.3.10/192.0.4.10`；切换 23/22/22；
  TCP echo 12,206/10,793/11,475，最大连续 timeout 1；服务器来源只有各 GS access 地址。
- 验收：`S5-3UT-配置驱动-验收.md`，数据 `.s5out-multi/observations/metrics-multi.json`。

## 已经完成并验证的

| 项 | 证据 |
|---|---|
| 全量 S5 可跑 | 172 星 + 32 GS，204 容器，`up` 30 s，约 2 GB 内存 |
| 镜像构建路径 | 必须用 `tools.deployment.build_images`（按内容去重，204 节点 → 33 镜像，514 s）。`docker compose build` 会因本机缺 buildx 直接失败（Bake 报错），这是之前"跑不动"的真正原因 |
| 离线计划 | `scene → emu → simu` 全量 S5 48–58 s |
| Bootstrap 选星 | UT 26.2N/4.2W：最高星 85.478°，锚点 GS 13.771°（馈电 1614 km，10 颗可见 GS） |
| 锚点锁定 | `TerminalRoutingModel.ground_station_associations` 覆写为单锚点；NAT 节点与 bootstrap 锚点同点 |
| 高频切换计划 | 600 s 内 **86 次换星**（约 7 s 一次） |
| 控制面中继 | `sat_agent.on_relay_uplink/on_relay_downlink`，4 个单测，`tests/ut` 157 passed |
| GS 侧地址池 | `GSService.allocate()`，6 个单测；UT 收到 OFFER 打印 `IP assigned by GS: 192.0.2.x` |
| 前缀路由 | `TerminalRoutingModel` 按 `ut_pool`（192.0.2.0/24）出计划；NAT source 同前缀 |
| NAT 进 plan | `nat.masquerade` opcode（compiler 首批次 + executor `iptables-legacy -C/-A`），9 个单测 |
| NAT 内核支持 | `CONFIG_NF_NAT=y`；容器里必须用 `iptables-legacy`，nf_tables 后端会报 `Extension MASQUERADE revision 0 not supported` |
| 3D 地球 | `.s5out/scene/globe.html`，172 星 + 32 GS + 1 UT，`period_s=300` |

## 剩余任务（按依赖顺序）

### 1. emu.py：装 agent 运行时
`SkyAS.getNode(scene_id)` 返回标准 SEED `Node`（`importFile` / `appendStartCommand` 可用）。
只拷 `src/skyseed/ut/` 的运行时（`agents/`、`protocol.py`、`transport.py`、`signing.py`、`logfmt.py`）到 `/opt/skyseed-ut/`，**不要**写 `/etc/ut/agent.json`（配置在计划之后才有）。

### 2. simu.py：生成 205 份节点配置
标签必须取自**编译后的 plan**（不是 `plan_labels`）。每节点一份：`gs_service` 要 `address_pool`/`service_addresses`/`satellites(含 label)`；`sat_agent` 要 `labels`/`gs_by_ut`/`access`/`addresses`；`ut_client` 要 `gs_control`/`links`/`ledger`。写到 `output/agents/<node_id>.json`。

### 3. run.py：注入并拉起 agent
容器起来后、Runner 之前：
```
docker exec <node> sh -c 'mkdir -p /etc/ut && cat > /etc/ut/agent.json'  < output/agents/<node>.json
docker exec -d <node> sh -c 'PYTHONPATH=/opt/skyseed-ut python3 /opt/skyseed-ut/agents/<role>.py --config /etc/ut/agent.json'
```
GS/卫星角色由 `scene.get_node(id).kind` 判断；UT 不是 SEED 节点（见下条）。

### 4. attachment 动态 IP
`TerminalAttachment.__enter__` 里创建 UT 容器时**只配接入链路**，不配业务 IP；挂载 agent 运行时并启动 `ut_client`；等状态文件（建议 `/run/ut/address.json`，`ut_client.on_offer` 写入）出现后再用该地址下发路由（`prefsrc`）。现状：`ut_client` 已打印并配置 `svc` dummy，但 attachment 仍用固定地址。

### 5. Runner 实跑 + 三组验收
- `ut-agent.log` 出现 `IP assigned by GS: 192.0.2.x`
- 服务器侧 `netstat` 只见 GS 地面地址（`10.150.<i>.254`），不是 192.0.2.x
- 86 次切换期间 echo 序列持续增长、无长黑洞

### 6. InternetMap2
`tools/internet_map/runtime.py::configuration()` 增加读取 `plan.targets["nat"]`，把 NAT 节点/前缀带进 `map-config.json`；`zones=` 用 `network.routing_model.ground_station_associations(scene)`（现在返回锁定锚点）。

## 环境注意事项

- **WSL 重启会清空容器**；镜像保留。恢复：`cd .s5out/seed/deployment && docker compose -f docker-compose.runtime.yml -p s5 up -d`（约 30 s）。
- WSL 也可能清 `/tmp`；所有产物写工作区内（`.s5out/`），不要用 `/tmp`。
- 重建镜像改 `emu.py` 后跑 `tools.deployment.build_images`，不要用 compose build。
- 规划脚本用环境变量：`SKYSEED_OUTPUT/SHELLS/PERIOD_S/ANCHORS_PER_ZONE/NAT_PREFIX/DURATION/UT_LAT/UT_LON`。
- PowerShell 传 `wsl.exe` 时双引号会被吞；复杂命令写成 `.sh` 文件再 `bash` 执行。

## 关键文件

- `src/skyseed/ut/agents/{ut_client,gs_service,sat_agent}.py` — M1 状态机 + 中继
- `src/skyseed/ut/configs.py` — 节点配置（含 `address_pool`、`leased_address`）
- `examples/s4_handover/{scene,emu,simu,run}.py` — 官方管线 + 本次参数化
- `examples/s4_handover/experiment/ut/{bootstrap,routing,attachment}.py`
- `src/skyseed/pc/{access,handover}/`、`src/skyseed/runner/handover_schedule.py` — 从 d11ceab 移植的官方切换机制
