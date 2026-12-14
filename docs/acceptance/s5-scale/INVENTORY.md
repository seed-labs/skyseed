# S5 现有成果清单（相对 `main` / `origin/development`）

日期：2026-12-14  
当前分支：`s5-p3-slash32` @ `3cfe79b`  
用途：新会话/评审快速了解已交付内容；与 `S5-HANDOFF.md`、`S5-P1-PHASE1.md` 配套。  
读者：**内部成果清单（附录）**；对外请看 `docs/acceptance/s5-scale/README.md`。

---

## 0. 基线对照

| 基线 | commit | 与 HEAD 关系 | 提交数 | 文件数 | 行数变化 |
|---|---|---|---:|---:|---:|
| `main` | `5bdb131` | HEAD 祖先 | 38 | 1500 | +58,801 / −137,193 |
| `origin/development` | `8361c26` | HEAD 祖先 | 31 | 138 | +21,622 / −212 |

- `main` 落后 `origin/development` 很多（`development` 本身已包含更大的仓库重构），所以**"我们的成果"应以 `development` 为对照**；`main` 对照里的 1500 文件/13.7 万行删除主要是开发线历史差异，不是本次工作量的准确口径。
- 本地没有 `develop` 分支，只有 `origin/development`；`HEAD` 是它的**后代**（`development is ancestor`），因此相对 `development` 的 31 个提交就是本轮 S5 工作的提交链。

---

## 1. 里程碑 / Tag

| Tag | 语义 |
|---|---|
| `v9.0-s5-10ut` | 10 UT 零 reconnect |
| `v9.1-s5-20ut` | 错相 20 UT |
| `v9.2-s5-20ut-sync` | 真同步 20 UT（旧地址 + 旧 NAT），历史对照 |
| `v9.3-s5-20ut-slash32` | `/32` 地址 + 动态租约 + nft 单条 masquerade；**当前基准** |

v9.3 实测：20 UT、`total_echoes=132575`、`reconnects=0`、`max_consecutive=1`、`all_registered/all_attached/no_terminal_pool_on_server=True`；echo 速率 10.03/s（echo 窗口 664 s）。数据口径：**echoes/duration + max_consecutive + reconnects**。

---

## 2. 新增模块（`src/skyseed`，相对 development）

### 2.1 UT 接入层（`src/skyseed/ut/`，新增）

- `agents/ut_client.py`：UT 端注册/续约/切换 agent（link-local REGISTER、OFFER 后配置 `/32` 业务地址）。
- `agents/sat_agent.py`：卫星中继（M1 控制面）。
- `agents/gs_service.py`：GS 控制面（分配地址、应答 OFFER、按 `lease_order`/`service_pools` 租约）。
- `protocol.py`：9 条控制消息（REGISTER/OFFER/CONFIRM/READY、PREPARE/PREPARED/COMPLETE、DRAIN_NOTICE/DRAIN_CANCEL）+ PROBE，字段校验只强制必需字段。
- `transport.py`、`signing.py`（HMAC）、`mpls.py`、`assignment.py`、`geometry.py`、`handover.py`、`routing.py`、`build.py`（镜像内启动脚本、打开 MPLS 平台标签）。

### 2.2 规划层（`src/skyseed/pc/` 新增/修改）

- 新增 `pc/access/ut_access_plan.py`、`pc/handover/handover_plan.py`。
- 修改 `compiler/plan_compiler.py`、`compiler/physical_plan.py`、`network/route_plan.py`、`network/service_assignment_model.py`、`physical/link_candidate_model.py`、`physical/position_model.py`、`plan_file.py`。
- 能力：zone 分组切换调度、route-ready 门控、MPLS 标签转发规则（push/swap/pop_deliver）、NAT 翻译（`nat.masquerade`）。

### 2.3 执行器（`src/skyseed/runner/`，相对 development 新增）

- `runner.py`（Runner + `_channel.request("apply")` 调度）、`plan_queue.py`、`handover_schedule.py`、`deployment.py`。
- `execution_process.py`（`CommandChannel`；子进程用 `docker run --privileged --pid host` + 宿主 venv/chroot `/host`）。
- `instruction_executor.py`（netlink 实现 veth/地址/netem/路由/BPF 标签；`_apply_nft` 用 `nft`，legacy 路径用 iptables）。
- `netlink.py`、`bpf/kernel.py`、`bpf/versions.py`（纯 ctypes/socket，无外部工具）。
- **P1 零注入**：`ut_entrypoint.py`（镜像内 supervisor）、`host_helper.py`（常驻 helper）、`attachment.py` 改动、预创建容器。
- **P3**：`/32` 地址 + 动态租约 + nft 单条 masquerade（每出口一条）；`num_uts` 闸门由池派生。
- **runner 修复**：子进程 `PYTHONPATH` 钉到父进程 checkout + `assert_same_source()` 不变量 + 单测。

### 2.4 实验层（`examples/s4_handover/`，25 个文件）

`scene.py`、`emu.py`、`simu.py`、`run.py`、`run_multi.py`、`experiment/ut/{bootstrap,attachment,routing,node_configs,experiment_config,runtime,links,setup_data_mesh,echo_client,echo_server,host_helper,ut_entrypoint}.py`、`experiment-s5-*.yaml`、`map_live.py` 等；含 S5 20 UT 场景配置。

### 2.5 测试

- `tests/ut/` 新增 21 个文件（protocol、gs_service、ut_agent、sat_agent、handover、routing、transport、signing、address_pool、zone_schedules、route_ready 等）。
- `tests/unit/` 新增 9 个文件（`runner/test_execution_source.py`、`test_nat_instruction.py`、`test_handover_schedule.py`、`test_plan_queue_links.py`、`compiler/test_nat_translation.py` 等）。
- 已知：`tests/unit/examples` 在 clean worktree `78a8cb7` 上就有 6 个失败（pre-existing），非本次引入。

### 2.6 文档

- `docs/acceptance/s5-3ut/`、`s5-3ut-native/`、`s5-final/`、`s5-20ut/`、`s5-zone-writer/`、`s5-scale/PHASE1.md`（§1–§22，本阶段的验收记录与检查报告）。
- 根目录：`S5-HANDOFF.md`（交接）、`S5-P1-PHASE1.md`（PHASE1 记录）、`S5-SCALE-NAT-IPAM.md`（1000 UT netns 原型报告）。

---

## 3. 已验证的基线（时间线）

| 规模/内容 | 结果 |
|---|---|
| 3 UT native | 通过（`s5-3ut`） |
| 5 UT | 0 reconnect（`c55adde`） |
| 10 UT | 0 reconnect（v9.0） |
| 20 UT | v9.1（错相）→ v9.2（真同步）→ v9.3（`/32`+nft）：132575 / 0 reconnect / max=1 |
| 50 UT | 试跑停滞在 28/50，代价高 → **验证上限定为 20 UT** |
| 千级 | 只用离线规划 + netns 合成实验 + 容器微基准论证（`S5-SCALE-NAT-IPAM.md`：NAT 安装 7.23 s→0.011 s；路由 1001→2；ARP 悬崖 ~510） |

---

## 4. 暂停/未做项（记录在案）

- **全局 `/32` 租约池**：暂停。实现会撞规划层（zone 端点前缀与 per-UT push 同 match 冲突）；`S5-P1-PHASE1.md` §17 留档。
- **P5**：仅完成 P5-0 前置确认（§22）；P5-1 之后暂停。
- **P2 邻居表**：暂缓，触发条件写在 §4（>200 UT / overflow 日志 / 20 UT 局部触发）。
- **容器化执行环境**：只做前置检查与影响面清单（§19/§21），未改代码。
- **千级阻塞**：bpf.plan 5M 条目 / mesh 14k–28k 条 / 串行启动 1.5h，仅文档化（§16.4）。
- **P4**：被 P3 覆盖（NAT 已用 nft），关闭。

---

## 5. 当前状态

- 分支 `s5-p3-slash32`，HEAD `3cfe79b`；Tag `v9.3-s5-20ut-slash32`。
- 工作树干净；`docker ps` 为空；场景 `/home/chenhaochang/s5out-32zero` 可复用。
- 最近提交均为文档（PHASE §19–§22、容器化影响面、P5-0）。
