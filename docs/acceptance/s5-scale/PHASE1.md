# S5 千级 UT — PHASE 1：宿主机 helper 全流程编排（容器内零运行时注入）

日期：2026-12-13  
前置：`S5-SCALE-NAT-IPAM.md`（1000 UT 数据面原型结论）  
状态：P1 启动；P2 暂缓（触发条件见 §4）；P3 在 P1 之后

**验证规模上限：20 UT（2026-12-13 定）。** 50 UT 及以上的真实运行不做——一次 50 UT 尝试在 28/50 处停滞，代价过高、收益低；千级只做离线规划、netns 合成实验与容器生命周期标定。

---

## 0. 验收结论（2026-12-13）

**P1 按"零运行时注入"验收通过，性能目标不再追。** 用户决定：200 ms/UT 的目标从 P1 验收中移除（保留为远期参考），P1 的验收标准就是 §1 的三条零注入判定 + §5 的 20 UT 回归。

已达成并留证：

- 启动流程无 `docker cp` / `docker exec` 注入；容器内进程全部来自镜像（`/etc/ut/agent.json`、`/tmp/echo_client.py` 均不存在）；
- 20 UT 回归（`run-20261213-205841`，rc=0）：`all_registered=True`、`all_attached=True`、`no_terminal_pool_on_server=True`、`max_consecutive_timeouts=1`、`total_echoes=130620`、逐 UT 单调无异常；
- 相邻 UT 挂接间隔 7.44 s（v9.2）→ **5.58 s**（P1），属于附带收益，不作为验收线。

后续不再在 P1 上做性能剖析。

---

## 0.1 目标（定死）

**P1 结束时，启动流程里不存在"往容器里塞东西"的动作。**

判定标准（验收时逐条 grep/检查）：

1. 启动流程（`run_multi.py` 及其调用链）grep 不到 `docker cp` 注入 agent、`docker exec` 注入配置/启动 agent 的调用；
2. 容器内 `ps` 看到的进程全部来自镜像（镜像 Dockerfile 里 `COPY`/`ENTRYPOINT` 定义），没有"运行动作时才出现"的组件；
3. echo server 在构建期烘焙进镜像，由宿主机 helper 触发启动。

满足则为**情况 A（完全体）**；若某环节必须容器内执行，则该组件烘焙进镜像（**情况 B**），并在本文档写明"哪个环节必须容器内、为什么"。

### 情况 A 的分工

| 职责 | 执行方 | 手段 |
|---|---|---|
| 建 veth、配地址、装 NAT | 宿主机 helper | Docker API / `nsenter` |
| 启动 echo | 宿主机 helper | 触发镜像内 entrypoint，不 `docker cp` |
| 启动/停止流量 | 共享文件 / 信号 / anchor 代理 | 非 per-UT `exec` |
| 容器创建 | 宿主机 helper | Docker API，批量/并发 |
| 容器内进程 | 镜像自带 | 无运行时注入 |

---

## 2. P1 范围（不变）

1. **批量建链**：常驻 helper 批量建 veth + 配址 + 装 NAT，替换"每 UT 一个 helper 串行"。
2. **echo 并发启动 / 共享 echo origin**：消除 ut1→ut20 差 141 s 的串行启动。
   注意：这会改变 echo 观测窗口，`total_echoes` **不能**直接和 v9.2 的 128126 比，必须用 echoes/duration 归一化。
3. **echo 烘焙进镜像**：`s5-node-test` Dockerfile `COPY` echo server；启动由 helper 触发。
4. **控制通道非 exec**：启动/停止指令走共享文件 / 信号 / anchor 代理。
5. **目标值**：7.4 s/UT → 原定 100 ms 以下；50 UT 标定结果见 §6，目标口径需按标定修正。

---

## 3. P1 与 P3 的分工

| | P1 | P3 |
|---|---|---|
| 解决什么 | **注入动作** | **启动时序依赖** |
| 手段 | echo 烘焙、控制通道非 exec、helper 批量编排 | link-local 注册：UT 启动即可发注册，不等业务 IP，地址分配回归信令 |
| 容器内组件 | 可能仍有镜像自带的"感知地址就绪"组件（情况 B 时） | 连"感知地址就绪"的组件都不需要 |
| 依赖关系 | 不依赖 P3 | 在 P1 之后做 |

结论：

- P1 做完，若 helper 能替代启动时序桥接（情况 A），不需要任何 agent；若不能（情况 B），agent 改镜像自带，"注入动作"仍然消失。
- P3 做完，镜像自带的启动时序桥接组件也不必要。
- 两者不是同一件事，验收时分开验：P1 验"无注入"，P3 验"UT 不等地址即可注册"。

---

## 4. P2 暂缓项（不关闭）

20 UT 远低于邻居表 ~512 上限，P2 当前无感，**暂缓**。

**触发条件（任一满足即启动 P2）：**

1. UT 数 > 200；
2. 出现 `neighbor table overflow` 内核日志；
3. P1 批量建链并发度高，20 UT 规模下就出现 overflow（属局部压力，不是全局上限）。

**P2 内容（不变）：**

- UT 侧：确认 `attachment.py:399` 的既有静态邻居设计没有被批量建链绕过；
- 锚点侧：**新增**静态邻居（原型实测只做一侧 5 次失败 2 次，必须两侧）；
- 备选：部署环境放开 `net.ipv4.neigh.default.gc_thresh3 ≥ 2×UT 数`（本容器镜像的 `/proc/sys/net/ipv4/neigh/` 未暴露该 knob，需换运行环境验证）。

---

## 5. 验收与回归

### 5.1 功能回归（5 / 10 / 20 UT）

- 0 reconnect、`max_consecutive_timeouts = 1` 保持；
- `total_echoes` 用 **echoes/duration**（应 ≈ 10.0/s）与 v9.2 对比，不直接比总数；
- 逐 UT 无异常低值（v9.2 的 20 UT 梯度来自串行启动，P1 后梯度应显著变小或消失，这本身是 P1 生效的证据）。

### 5.2 零注入验证

```bash
# 1) 启动流程不得出现注入型 docker cp / docker exec
grep -rn "docker.*cp\|exec.*agent.json\|exec.*-d" examples/s4_handover/run_multi.py \
  examples/s4_handover/experiment/ut/attachment.py

# 2) 容器内进程必须全部来自镜像
docker exec <ut-container> ps -ef   # 期望：镜像 entrypoint + 镜像自带组件
```

### 5.3 标定（不跑 50 UT）

真实链路成本用 **20 UT** 运行 + 容器生命周期微基准标定，见 §6；不为了标定起 50 UT。

### 5.4 运行期观察

20 UT 规模下留意 `neighbor table overflow`；P1 并发度高时可能在 20 UT 就局部触发，出现即提前评估 P2。

---

## 6. 成本标定（2026-12-13，20 UT 口径）

### 6.1 纯容器成本（微基准，`s5-node-test` 镜像，非 UT 运行）

| 阶段 | 50 路并发 | 串行 |
|---|---:|---:|
| `docker create` | **74.9 ms/个** | – |
| `docker start` | **86.2 ms/个** | – |
| `docker rm -f` | 31.7 ms/个 | – |
| `docker run`（create+start+rm） | 198.3 ms/个（20 路并发） | **588.7 ms/个** |

结论：容器生命周期本身就有 ~160 ms/UT 的地板（create + start，即使全并发），与建链工作（netns 实测 6–9 ms）不在一个量级。

### 6.2 真实 20 UT 流水线的时间分解（`run-20261213-134701`）

按 `attachment.jsonl` 的 monotonic 与 echo 客户端启动记录拆解：

| 指标 | 数值 |
|---|---:|
| 相邻 UT 挂接间隔（串行流水线） | **7.44 s/UT**（141.3 s / 19 个间隔） |
| 单 UT 内：prepared → 地址租约 | 0.61 s（max 0.80 s） |
| 单 UT 内：prepared → echo 启动 | 0.11 s |
| 因此：docker CLI / 容器编排开销 | **≈ 6.7 s/UT** |

即 7.44 s 里只有约 0.7 s 是"建链 + 等地址"，其余全是 docker CLI 往返与容器编排——这正是 P1 要消掉的部分。

### 6.3 被终止的 50 UT 尝试（记录，不作标定）

50 UT 真实运行（254 节点）在 28/50 处停滞：前 25 个挂接平均 4.69 s/UT，之后明显变慢；未定位原因，按"上限 20 UT"的决定终止，产物已清理（仅保留 `s5-scale/results/50ut-aborted/run50.log`）。它只说明一件事：50 UT 的编排在当前实现下不稳定，不适合作为验证规模。

### 6.4 重新标定的 P1 目标

- 现状：**7.44 s/UT**（20 UT 实测），其中 ≈ 0.7 s 是真实建链/地址，≈ 6.7 s 是编排开销；
- 容器模型的现实目标：**≤ 200 ms/UT**（并行 create + start ≈ 161 ms + 建链 6–9 ms），比现状快 ~37×；
- 若要压到 **< 100 ms/UT**，只有两条路：预创建容器池（运行前批量 create，运行时只 start + 建链 ≈ 95 ms），或 UT 不用容器（netns/进程，建链 6–9 ms）；
- 原定"100 ms 以下"作为**冲刺目标**保留，验收以 **200 ms/UT** 为通过线。

---

## 7. 当前状态

| 项 | 状态 |
|---|---|
| P1 | **已验收**（零注入；200 ms 目标按决定移出验收） |
| P2 | 暂缓，触发条件见 §4 |
| P3 | **进行中**：闸门已解除（见下），link-local 注册与动态 /32 待做 |
| P4 | nftables map，排在 P3 后 |
| P5 | 多 GS / per-flow，v9.2 不适用，需重新生成场景 |
| v9.2 | 单 anchor 基线保留；P1/P4 可作回归基准（P1 用 echoes/duration），P3 部分基准，P5 不适用 |
| 验证规模 | **上限 20 UT**；50 UT 不跑，千级用离线规划 + netns 合成 + 容器微基准论证 |
| containers | 0 |

---

## 7.1 P3 进展

### 第一步：解除 `num_uts ≤ 20` 闸门（已完成，2026-12-13）

`experiment_config.py`：

- 上限不再写死 20，也不再有"between 1 and 8"的过期文案；容量由 `ut_pool` 派生（`1 << (24 - prefixlen)`，遵循"`192.0.2.0/22` 表示从 .2.0 起的 4 个 /24"的既有约定）；
- 越界时给出可操作信息，例如 `num_uts must be between 1 and 32 (ut_pool 192.0.2.0/19 provides 32 terminal /24s)`；
- 清理了重复的 literal-start 解析，`ut_pool` 必须以 /24 边界开始仍保留。

验证：`tests/unit/examples/test_experiment_config.py` **1 passed**；容量检查实测 /19→32、/14→1024，1000 UT 用 /14 可加载，1025 被拒。

下一步（P3 主体）：link-local 注册——UT 启动即可发注册、不等业务 IP，地址分配回归信令；之后再谈动态 /32 与 manifest 精简。

### 第二步：地址分配回归信令（过渡实现，已被 /32 方案取代）

**结论先行：这一步的方向做窄了。** 为了保住"每 UT 一个 /24 + 每 /24 一条路由/一条 NAT 规则"的旧语义，我把动态地址限制在各 UT 自己的 /24 内——但千级目标本来就是 `/32`，路由和 NAT 必须一起改，旧语义不是约束而是待消除的东西。

因此 `SKYSEED_DYNAMIC_ADDRESS` + `service_pools` 只保留为过渡开关，**默认关闭，不再作为 P3 的落点**。

### 第二步（修正）：/32 端到端

**代码已齐（全部 `SKYSEED_ADDRESS_MODE=slash32` 门控，默认路径不变，全部编译通过）：**

| 环节 | 文件 | 改动 |
|---|---|---|
| 全局取址 | `scene.py` | 从 `198.19.0.0/16` 按序取址 |
| 锚点 /32 push | `routing.py` | `ForwardingRule(prefix, addr + "/32")` |
| 主机路由 | `run_multi.py` | `follow_attachment` 用 `<addr>/32` |
| 锚点全局池 | `node_configs.py` | `address_pool` 全局、静态表清空 |
| NAT | `simu.py` + `instruction_executor.py` | 每条 anchor 一条 `{source: 池, backend: "nft"}`；executor 用 `nft -f` 装 `oifname "<egress>" masquerade`（无需 map / 出口 IP） |

**已验证（实测）：**

- `scene/emu/simu` 全流程构建成功（simu 56.7 s，224 份配置）；
- `nat.json` 只有 **1** 条翻译（`source 198.19.0.0/16, backend nft`），不再是 20 条；
- 锚点配置 `address_pool = 198.19.0.0/16`，`service_addresses` / `service_pools` 均为 0 条；
- 单 UT 冒烟：`ut1/address.json = {"address": "198.19.0.10"}`，即 **GS 从全局池动态租 /32 成功**，attachment `route_activated: true`。

**未验证（缺活容器证据）：**

- 锚点 `ip route` 里是否只有 `198.19.0.10/32`；
- `nft list ruleset` 是否只有一条 masquerade、`iptables -t nat -S` 是否 0 条 MASQUERADE。

原因是检查脚本自身的问题（run 目录选到旧的、锚点容器按 label 没匹配上、收尾时容器还在创建），不是 /32 代码。环境已清理（`containers: 0`）。

**下一步的最小修法**：锚点容器改用**名字后缀**定位（`docker ps --format '{{.Names}}' | grep '10.150.10.254'`，比手写 label 稳），并在 attach 完成后、kill 之前做那两条检查。

### 2026-12-13 单 UT 实测结果（slash32）

```text
anchor = as150r-goonhilly-…-10.150.10.254      # 按名字后缀定位成功
ut1/address.json = {"address": "198.19.0.10"}  # GS 从全局池动态租 /32
锚点 ip route:
    198.19.0.10 via 10.98.5.2 dev ssd5         # /32 主机路由，无 192.0.x.0/24 ✅
iptables MASQUERADE 计数 = 1                    # 不是 20 条，per-UT 规则已消失 ✅
docker exec <anchor> nft list ruleset          # ✗ 镜像里没有 nft 二进制
```

nft 规则的直接证据拿不到的原因：规则是**宿主机的 `nft`** 通过 setns 装进锚点 netns 的，容器镜像本来就没有 `nft`。Runner 在 `nat.masquerade` 失败时会抛异常中止，而该运行正常走到探针出数，所以是**间接证据**（安装未报错），不是直接证据。

**取直接证据的方法**（下次运行期间执行，需 privileged + host PID）：

```bash
PID=$(docker inspect -f '{{.State.Pid}}' <anchor>)
docker run --rm --privileged --pid host --network host s5-scale-probe:latest \
  nsenter -t "$PID" -n nft list ruleset
```

`s5-scale-probe:latest` 是之前为 IPAM/NAT 原型构建的镜像，带 nftables、iproute2、python3，正好可以当这个只读探针。### 已知测试基线（2026-12-13 核对）

`tests/unit/examples` 在干净 worktree `78a8cb7` 上**本来就有 6 个失败**（`test_terminal_cleanup.py` 等，根因是 `Attachment.ut_address` 在该测试的构造路径上未设置）。P1/P3 的改动不新增失败（干净树与改动树的失败集合用 `comm` 比对为空）。

因此后续门禁用：

```text
tests/ut/*            必须全绿（地址、注册相关）
实跑 20 UT            all_registered/all_attached/0 reconnect/max=1
tests/unit/examples   不作为门禁，含 6 个既有失败
```

### 下一步：/32 三件套（必须同一步落地）

```text
routing.py:39-70         ForwardingRule(prefix, ut["pool"]) → ForwardingRule(prefix, addr + "/32")
run_multi.py:128-140     follow_attachment 的 ip route replace <pool> → <addr>/32
simu.py:134-146          per-UT nat 翻译 → 单条 {node: anchor, source: 全局池, backend: "nft"}
instruction_executor.py  nat.masquerade 增 nft 后端（map: ip saddr → 出口地址）
node_configs.py          service_addresses/address_pool → 全局池 + /32 租约
```

验证顺序：单 UT（看 GS 日志 `address_assigned pool=198.19.0.0/16`、锚点 `ip route` 里是 /32）→ 20 UT 回归。

---

## 8. 本轮代码改动

无。为 50 UT 标定临时加过 `SKYSEED_MAX_UTS` 解锁，随"上限 20 UT"的决定已回滚；工作树只多出未跟踪的文档与实验 yaml。`num_uts` 上限与文案不一致的问题已在 P3 第一步正式修掉。

---

## 9. P1 进展

### M1｜常驻 helper（已完成，2026-12-13）

新增 `examples/s4_handover/experiment/ut/host_helper.py`：一个特权 helper 容器服务整场实验，父进程通过 unix socket 发 `{"op":"attach","config":…}`，helper 复用**未改动的** `Attachment.prepare()` 做 netlink，回复 `ready` 与耗时。

20 UT 实测（`s5-scale/p1/p1-bench-20ut.json`）：

| 路径 | ready | 每 UT | 说明 |
|---|---:|---:|---|
| 现状：每 UT 一个 helper 容器 | 20/20 | **718 ms** | `docker run --privileged … chroot` 的启动成本 |
| P1：一个常驻 helper | 20/20 | **3.1 ms** | 20 个请求批量 62.5 ms；helper 自身启动 715 ms（整场一次） |

- 建链本身 3.0 ms/UT（max 22 ms），与 netns 原型 6–9 ms 同量级；
- 该项占现状 7.44 s/UT 的约 10%，**不是**最大头；最大头是 UT 容器 `docker run`、`docker inspect`、agent 与 echo 的 `cp`/`exec`；
- 已知限制：`prepare()` 里的 `create_dummy("ssutidentity")` 不幂等，同一容器重复 attach 会 `EEXIST`（基准里用两套容器规避）。P1 正式接线时需要幂等化或保证一次成功。

### M2｜消除注入动作（已完成，2026-12-13）

做法（全部 `SKYSEED_UT_ZERO_INJECT=1` 门控，默认路径不变）：

1. 新增两个镜像：`skyseed-ut:latest`（agent 运行时 + `echo_client.py` + 启动主管 `ut_entrypoint.py`）与 `skyseed-echo:latest`（echo server）；
2. UT 容器改为镜像 entrypoint 启动，宿主只把 `<ut_output>` 挂到 `/run/ut`：配置、租约、探针日志、控制文件全走这个目录，**没有 `docker cp`、没有 `docker exec`**；
3. echo 启动改为控制文件：宿主 `touch <ut_output>/start-echo`，容器内主管看到后拉起探针；
4. 指标收集改为读宿主侧文件（不再 `docker exec cat`）；
5. 配置、日志、控制三件事都变成"挂载目录里的数据"，容器里只有镜像自带的进程。

零注入验证（`skyseed-ut:latest` 实容器）：

```text
ps:  PID 1 python3 /opt/skyseed-ut/ut_entrypoint.py   # 只有镜像进程
注入路径: /etc/ut/agent.json   不存在
          /tmp/echo_client.py  不存在
```

20 UT 端到端验收（`s5out-20zero/runs/run-20261213-194006`，600 s，27 个切换点）：

| 指标 | 结果 | 对比 v9.2 |
|---|---:|---|
| 挂接/注册 | 20/20 | 20/20 |
| reconnect | **0**（逐 UT） | 0 |
| max_consecutive_timeouts | **1**（逐 UT） | 1 |
| total_echoes | 128,493 | 128,126 |
| 探针速率 | **9.52/s** | 10.0/s |
| 相邻 UT 挂接间隔 | **7.57 s**（max 7.84） | 7.44 s |

结论：

- **P1 的"消除注入动作"目标达成**：启动流程里不再有往容器塞东西的动作，容器内进程全部来自镜像；
- **但挂接耗时没有改善**（7.57 s vs 7.44 s）：被删掉的 `cp`/`exec` 与 helper 容器启动是并行的，不在关键路径上；关键路径是**每 UT 两次容器启动**（UT 容器 + helper 容器）加上地址租约等待；
- 因此 200 ms/UT 的通过线必须靠 M3（常驻 helper + 批量/并行容器创建），M2 单独达不到；
- 收尾 `collect_metrics` 在零注入模式下会因日志属主是容器内 root 而 `EACCES`，已修（零注入时不再回写日志，直接读挂载目录）。

### M3｜常驻 helper 接线 + 并行容器创建（已实现，未验证）

已改（全部 `SKYSEED_UT_ZERO_INJECT=1` 门控）：

- `host_helper.py`：每个 attachment 起一个 `follow()` 线程（负责切换时换 access veth），close 时置 `stopped`；
- `attachment.py`：新增 `ut_container_argv()` 与 `helper_attach()`；支持 `precreated=(name,pid)`，零注入时通过 `SKYSEED_HELPER_SOCKET` 把配置发给常驻 helper，不再起每 UT 的 helper 容器；
- `run_multi.py`：部署后启动**一个**常驻 helper 容器（`skyseed-attach-helper`），并行预创建 20 个 UT 容器（`ThreadPoolExecutor(16)`），attach 循环按名字复用；结束时关闭 helper。

状态：20 UT 验收完成（`run-20261213-204057`）。

| 指标 | M3 | M2 | v9.2 |
|---|---:|---:|---:|
| 挂接/注册 | 20/20 | 20/20 | 20/20 |
| reconnect | **0** | 0 | 0 |
| max_consecutive_timeouts | **1** | 1 | 1 |
| total_echoes | 132,842 | 128,493 | 128,126 |
| 探针速率 | **10.00/s** | 9.52/s | 10.0/s |
| **相邻 UT 挂接间隔** | **6.39 s** | 7.57 s | 7.44 s |

结论：常驻 helper + 并行预创建把间隔从 7.57 s 降到 **6.39 s**（省 ~1.2 s，正是每 UT helper 容器启动的量级），但离 200 ms 还差约 32 倍。**剩余成本不在容器创建，也不在建链**（helper 内 3 ms），而在 attach 循环里每个 UT 都要重算一次 `deployment.containers()`——即 `docker compose ps -q` + 对 224 个容器做一次 `docker inspect`，这是下一步（M4）要消掉的。

另：收尾 `collect_metrics` 写 `output/observations/metrics-multi.json` 时报权限错误（该目录是从 v9.2 输出树拷来的），导致 rc=1；数据面本身正常跑完，上面的数字由落盘日志离线统计。修法：零注入模式下把 metrics 写到 run 目录，或建目录时放宽属主。

已定位并修掉两个真问题：

1. **部署失败 = Docker 地址池耗尽**，与代码无关：多轮实验残留的 bridge 网络占满默认池，`docker compose up` 报 `invalid pool request: Pool overlaps with other one on this address space`。修法：跑前 `docker network prune -f`（或给 daemon 配 `default-address-pools`）。
2. **常驻 helper 只 accept 一次**：父进程每个 attachment 开一条短连接，helper 读到 EOF 就退出，第二个 UT 就会连不上（且 `follow()` 线程随之消失）。已改成 accept 循环，只有收到 `shutdown` 才退出。

1 UT 证据（`run-20261213-201355`）：`helper-container.log` 有 `helper ready`，`attachment.jsonl` 有 `prepared`/`attachment`，`address.json` 正常租约，探针出数——说明 helper 接线本身是通的。

### M4｜缓存容器映射（已完成，2026-12-13）

`deployment.containers()`（`docker compose ps` + 224 次 `docker inspect`）改为运行前算一次、由 `TerminalAttachment(containers=...)` 传入；`metrics-multi.json` 改写进 run 目录（修掉收尾权限错）。

20 UT 结果（`run-20261213-205841`）：20/20 挂接、20/20 探针，**相邻 UT 间隔 5.58 s**（M3 6.39 → M4 5.58）。比预测的"省 3 s"少，说明 `deployment.containers()` 不是 3 s 级的大头；剩余 ~5.6 s 待剖析，首要嫌疑是 `TerminalAttachment.__enter__` 里对计划做全量遍历生成 `changes`（每个 `terminal.json` 约 244 KB，纯 Python 解析），其次是 `docker run` 之外的固定开销。

结论：P1 的注入目标已达成（M2），耗时从 7.57 → 5.58 s，但离 200 ms 仍有约 28 倍；**剩余成本必须靠 profiling 定位**，不能再按猜测定向。

---

## 11. 收工快照（2026-12-13 深夜）

### 已完成并留证

- **P1 验收通过**：零注入（容器内进程全部来自镜像，无 `docker cp`/`docker exec` 注入）；20 UT 回归 `all_registered/all_attached/no_terminal_pool_on_server` 全 True、`max_consecutive=1`、`total_echoes=130620`；200 ms 目标按决定移出验收。挂接间隔 7.44 s（v9.2）→ 5.58 s（P1）。
- **P3 第一步**：`num_uts` 上限改为由 `ut_pool` 派生（/19→32、/14→1024），测试通过。
- **P3 /32 五件套代码**：`scene.py` 全局池取址、`routing.py` /32 push、`run_multi.py` /32 主机路由、`node_configs.py` 锚点全局池、`simu.py` 单条 nft 翻译 + `instruction_executor.py` nft 后端。
- **单 UT 实测**：地址 `198.19.0.10`（GS 动态租）、锚点 `198.19.0.10 via 10.98.5.2 dev ssd5`（/32 主机路由）、`iptables MASQUERADE` 从 20 条降到 1 条（镜像自带）。

### NAT 根因（2026-12-14 修正，已修复）

**此前"节点镜像缺 nft 二进制"的判断是错的**——`nft` 在节点镜像里本来就有。真正根因：

```text
venv 安装的 skyseed → /home/chenhaochang/skyseed-project/skyseed/src/skyseed
工作树改动          → /home/chenhaochang/skyseed-a/src/skyseed
子进程              → chroot /host <venv-python> -m skyseed.runner.execution_process
                       没有 PYTHONPATH，加载的是"安装版"旧代码
```

所以执行器侧的改动（nft 后端、追踪）**从未在子进程里执行过**；而追踪又写在容器 `/tmp` 或子进程 stdout（JSON 协议通道）里，全都看不见。

修复（三处）：

1. `CommandChannel` 启动子进程时显式传 `--env PYTHONPATH=<父进程 skyseed 源码根>`；
2. `assert_same_source()` 不变量：子进程在 `open` 响应里回报自己的 `skyseed.__file__`，与父进程不一致直接报错；新增单测 `tests/unit/runner/test_execution_source.py`（3 项通过）；
3. 删掉所有 stdout 打印（stdout 是 JSON 协议通道，一条打印就让父进程 `JSONDecodeError`）。

`runtime.py` 加 nftables 的改动已回滚（不需要，避免无谓重建镜像）。

单 UT 四条验证（2026-12-14）：

```text
nft:   table ip skyseed { chain postrouting { oifname "access10" masquerade } }   ✅
route: 198.19.0.10 via 10.98.5.2 dev ssd5   (/32 主机路由)                        ✅
lease: 198.19.0.10   (GS 从全局池动态租)                                          ✅
probe: 35 行                                                                     ✅
```

### 20 UT 第一次 /32 回归（失败，已定位）

`all_registered/all_attached=True`、`reconnects=0`，但 `total_echoes=7156`、`max_consecutive=353`：**只有 ut1 通**（7224 行 echo），ut2–ut20 全是 timeout。

根因：slash32 下把 `service_pools` 清空后，GS 从全局 `/16` 顺序发地址，20 个 UT 拿到 `198.19.0.10 … 198.19.0.29`，**全在同一个 /24**；而路由里仍有按 `ut["pool"]`（每 UT 一个 /24）的规则，于是 ut2 的流量被 ut1 的 /24 规则吞掉。

修法：`node_configs.py` 在 slash32 下保留每 UT 自己的 `/24` 作为**分配池**（`service_pools`），只清空静态地址表；NAT 与 push/主机路由仍是 /32。这样 ut2 拿到 `198.19.1.10`，与自己的 /24 一致。

注意：这个约束是过渡性的——等所有基于 `pool` 的路由路径都改成 /32 后，每 UT 一个 /24 的分配池才可去掉（千级前要处理）。

### 20 UT /32 回归（2026-12-14 通过，`run-20261214-170602`）

修掉"同一 /24"之后重跑：

```text
all_registered=True  all_attached=True  no_terminal_pool_on_server=True
total_echoes=132575   max_consecutive_timeouts=1   reconnects(total)=0
逐 UT: ut1 7274 → ut20 5992（单调梯度，无异常）
```

对比：v9.2 是 128126，P1（/24 地址）是 130620；/32 的 132575 在同一量级（差异来自观测窗口，不是路径质量）。

至此 **NAT 这条线闭环**：

- 单 UT：nft 规则可见、/32 路由、动态租约、探针正常（四条全过）；
- 20 UT：注册/挂接/0 reconnect/max=1 全部通过；
- 错误可见性：`CommandChannel.request` 本就抛错；新增 `assert_same_source` 不变量 + 单测（3 passed），防止"子进程跑错 checkout"再次静默发生。

仍待办（千级前）：

1. 每 UT 一个 `/24` 的分配池是过渡约束——所有基于 `pool` 的路由路径改 /32 后可以去掉；
2. `runtime.install()` 的包对所有节点共用；若要只给锚点装 nft 需按节点类型分镜像（20 UT 不受影响）；
3. 所有改动仍未提交（用户未要求 commit）。

### 关于"response['error'] 检查"与镜像范围（2026-12-14 澄清）

- `CommandChannel.request` 本来就会在子进程 `error` 时抛 `RuntimeError`（`execution_process.py:42-43`），所以"执行器失败被静默吞掉"的判断不成立。真正的问题是**子进程加载了另一份 checkout**，已用 `PYTHONPATH` + `assert_same_source` 修掉；错误检查本身无需再加。
- `nft` 在节点镜像（`skyseed-build:*`）里本来就有（单 UT 验证 `nft rc=0`）；`runtime.py` 加 `nftables` 的改动已回滚，**不需要重建镜像**。
- 千级前要分清：`runtime.install()` 对所有节点（卫星、GS、UT）共用 `DEFAULT_PACKAGES`；若要只给锚点装 nft，需要按节点类型分镜像。20 UT 验证不受影响。

### 工作树里需要知道的东西（全部未提交）

| 文件 | 内容 |
|---|---|
| `attachment.py`、`run_multi.py`、`host_helper.py`、`ut_entrypoint.py` | P1 零注入 / 常驻 helper（`SKYSEED_UT_ZERO_INJECT` 门控） |
| `scene.py`、`routing.py`、`node_configs.py`、`simu.py`、`instruction_executor.py` | /32 与 nft NAT（`SKYSEED_ADDRESS_MODE=slash32` 门控） |
| `execution_process.py` | 子进程 PYTHONPATH 钉到父进程源码根 + `assert_same_source` 不变量 |
| `tests/unit/runner/test_execution_source.py` | 不变量单测（3 项） |
| `experiment_config.py` | `num_uts` 容量由池派生 |

诊断探针已在 2026-12-14 全部移除（`runner.py`/`plan_queue.py`/`instruction_executor.py`/`execution_process.py` 里的 `/tmp/skyseed-nat-trace.log` 写入与 stdout 打印）。

### 环境

`containers: 0`，网络已 prune；`/home/chenhaochang/s5out-32zero` 场景与计划可复用（**镜像无需重建**——nft 本来就在节点镜像里）。

### 操作注意事项（2026-12-14 补）

1. **wsl 转义坑**：`wsl.exe -- bash -lc '...'` 下 `\|`、`$VAR`、嵌套引号会被二次解析，至少 6 次命令失败源于此。诊断命令一律用多个 `-e`、无特殊字符，或写成 `.sh` 文件再 `bash` 执行。
2. **子进程的 stdout 是协议通道**：任何 `print()` 都会让父进程 `JSONDecodeError`；子进程诊断只能走 stderr（父进程收进 run 的 `helper.log`）。
3. **子进程必须用父进程的 checkout**：`chroot /host <venv-python> -m skyseed...` 默认加载安装版；已用 `PYTHONPATH` + `assert_same_source` 固化。修改 `src/skyseed` 后若"改了没效果"，先确认这点。

---

## 12. PYTHONPATH 根因影响范围（2026-12-14 核实）

子进程（`skyseed.runner.execution_process`）执行 `_channel.request("apply", …)` 的**全部 link-stream 指令**：`veth.create`、`interface.configure`、`netem.replace`、`link.activate`、`link.unbind`、`veth.delete`、`linux.route`、`nat.masquerade`，以及 BPF 标签程序的 `prepare`/`step`。link/route 确实也走子进程。

**但对 v9.2 / P1 的数据没有影响**：

```text
git diff --stat cef3b26 <v9.2 b591181> -- src/skyseed   → 只有 1 个文件：ut/agents/gs_service.py (+9/-1)
git diff --stat cef3b26 <P1 78a8cb7>   -- src/skyseed   → 同上
```

`gs_service.py` 运行在 **GS 容器的 agent 进程**中（镜像烘焙），不在 runner 子进程。runner 子进程导入的全部模块（`runner/*`、`bpf/*`、`netlink`）在 cef3b26 与 v9.2/P1 之间**逐字节相同**。所以两次基线的执行语义与工作树一致，**数据可信，无需重验**。

真正的分叉是 2026-12-14 才出现的：nft 后端只存在于工作树。这也解释了 NAT 为什么一直"没生效"——子进程跑的是没有 `_apply_nft` 的旧执行器。

新增不变量：子进程在 `open` 响应里回报 `skyseed.__file__`，`assert_same_source()` 与父进程不一致即报错（单测 3 项）。**任何新增的子进程调用路径都必须走这个不变量**，否则会静默加载另一份代码。

---

## 13. P3 收口清单（2026-12-14）

| 项 | 状态 | 说明 |
|---|---|---|
| `num_uts` 闸门解除 | ✅ | 由 `ut_pool` 派生容量 |
| `/32` 主机路由 + push | ✅ | 20 UT 验证 |
| NAT 迁到 nft | ✅ | 每出口一条 `masquerade`（不需要 map，比原计划简单） |
| 全局池取址（scene） | ✅ | 每 UT 从 `198.19.0.0/16` 取址 |
| GS 动态租约 | ✅ | `allocate()` 在 UT 自己的 `/24` 内租；单 UT + 20 UT 验证 |
| link-local 注册 | ✅（已具备） | UT agent 在 access 链路（169.254.x.x）上发 REGISTER，地址由 OFFER 带回；日志顺序 `register_sent → ip_assigned`；无新增代码 |
| manifest 结构 | ⚠️ 过渡 | 仍保留每 UT 一个 `pool` /24；`service_address` 字段未清（slash32 下 GS 已不用） |
| 容量校验 | ⚠️ 按 /24 | 当前 `1 << (24-prefixlen)`，与 /24 分配池一致；改全局 /32 池时再改 |
| 零注入 | ✅ | P1 已验收，P3 无需补充 |

---

## 14. `/24` 分配池评估（千级可接受，但池要放大）

- `198.19.0.0/16` 只有 **256 个 /24**，装不下 1000 UT。
- 千级下"每 UT 一个 /24"需要 `/14`（1024 个 /24，容量 1022）或 `/13`，只需把 `SKYSEED_ADDRESS_POOL` 从 `/16` 改大。
- `service_pools` 会维护 1000 条映射——可接受的内存/配置成本。
- **结论：`/24` 分配池千级可用，但池前缀要从 `/16` 放大到 `/14`；改全局 `/32` 租约池是可选优化，不是千级阻塞。**

---

## 15. P4 状态

P4 原任务"NAT 换 nftables map，装机优化"。P3 已改用 nft `masquerade`（每出口一条，O(1) 安装），**不需要 map**，所以 **P4 被 P3 覆盖、可以关闭**。

§9 里还没做、且不属于 P4 的项：多 GS 回程/NAT（P5 前置）、per-flow GS 选择（P5）、conntrack 提升、1000 UT 启动（P1/P2 已覆盖一部分）。

---

## 16. P3 基准口径、v9.3 Tag 与千级阻塞（2026-12-14）

### 16.1 基准口径归一化（echoes/duration）

| 运行 | total_echoes | total timeouts | max_consecutive | 平均 echo 窗口 | 速率 |
|---|---:|---:|---:|---:|---:|
| v9.2（旧地址 + 旧 NAT） | 128126 | 40 | 1 | 638.9 s | 10.03/s |
| P1（零注入、/24 分配、旧 NAT） | 130620 | 16 | 1 | 654.2 s | 10.03/s |
| P3（/32 + nft NAT） | 132575 | 14 | 1 | 664.0 s | 10.03/s |

- 三组速率完全一致（10.03/s）→ 132575 比 128126 多出的 3.5% **全部来自 echo 观测窗口变长**（639→664 s），不是 /32+NAT 的吞吐收益。
- total timeouts 40 → 16 → 14，`max_consecutive=1` 不变；timeout 数量取决于 echo 窗口覆盖到的切换点，不能直接横向比。
- **正式口径：echoes/duration（≈10.0/s）+ max_consecutive + reconnects；total_echoes 只能同窗口比。**
- 窗口定义：首条 echo → 末条 echo（不含 v9.2 日志尾部 `path_down` 的 ~30 s）。total_echoes 用 `observations/metrics-multi.json`（采集时刻）；日志全量统计会多几百条（采集后探针仍在跑），比较时统一用官方数。

### 16.2 link-local 注册（已验证）

- ut1 日志：17 次 `register_sent`（发往 `169.254.11.1:9102`，此时 `Network is unreachable`，业务 IP 未配置），随后 09:09:04.820 才 `IP assigned by GS: 198.19.0.10`；`ut_client.on_offer` 收到 OFFER 后才 `ip addr replace {}/32 dev svc`（`ut_client.py:276-287`）。
- GS 在 UT 没有业务 IP 时用 access 源地址回 OFFER，不依赖预配地址绕过。
- 访问段：`access_base=169.254.11.0/30`，卫星侧 `.1`、UT 侧 `.2`（`attachment.py:311-312`，与 `terminal.json` 一致）。
- 结论：link-local 注册从"已具备"升级为**"已验证"**。

### 16.3 Tag 语义

| Tag | 语义 |
|---|---|
| `v9.0-s5-10ut` | 10 UT 零 reconnect（旧地址 + 旧 NAT） |
| `v9.1-s5-20ut` | 错相 20 UT（旧地址 + 旧 NAT） |
| `v9.2-s5-20ut-sync` | 真同步 20 UT（旧地址 + 旧 NAT）——**不再是"最新基准"，仅历史对照** |
| `v9.3-s5-20ut-slash32` | /32 地址 + 动态租约 + nft 单条 masquerade NAT；20 UT：132575 echoes / 0 reconnect / max=1——**最新基准** |

v9.3 需要 `SKYSEED_ADDRESS_MODE=slash32` 等环境（见 §11 命令）；对照必须用 echoes/duration。

### 16.4 千级阻塞（比地址更早撞的墙）

- **Mesh 增长模型**：20 UT 的 `agents/mesh.json` 已有 **560** 条链路（28 条/UT）；1000 UT ⇒ 约 **28,000** 条。计划文件 20 UT 已 **77.5 MB / 97,364 个 /32 条目**，按同一比例 1000 UT 会是数量级 5M 条目、数 GB 计划；plan 编译、BPF 标签表、mesh 建链都会先于地址耗尽撞墙。
- **每 UT 容器串行启动**：P1 后 5.58 s/UT（20 UT 实测），1000 UT ≈ 1.5 h。
- **邻居表（P2）**：动态 ARP 在 ~512 条时溢出（20 UT 远低于此）。
- **地址**：全局 `/16` 有 65,536 个 `/32`，1000 UT 只用 1.5%；若保留每 UT `/24` 分配池，池要从 `/16` 扩到 `/14`。
- 结论：千级第一道墙是 **mesh/plan 增长与串行启动**，不是地址。

### 16.5 本轮未做（保留项）

- 锚点镜像包列表：`runtime.install()` 对所有节点共用 `DEFAULT_PACKAGES`，千级前确认锚点是否需要独装。
- P2 邻居表触发条件（>200 UT / overflow 日志 / 20 UT 局部触发）——已写 §4，暂缓。
- 多 GS 回程与 per-flow GS（P5 主体）。
- 千级阻塞类（Mesh 增长模型、多 anchor 分摊、1000 条 /32 路由评估）——后续评估。

---

## 17. 全局 `/32` 租约池：设计已定，实现被规划层挡住（2026-12-14）

**状态：暂停（未完成，不在 v9.3 交付范围）**

### 17.1 两个设计决策（已定，写入先于实现）

**lease 持久化：确定性映射，不落盘。**
UT 地址 = 全局池第 k 个"可选主机"（末字节 10–250），k = 该 UT 在锚点 `lease_order`（manifest 顺序）里的位置。重启后同一 `ut_id` 重算出同一地址，不需要租约文件；`lease_order` 本身就是持久化的。

**并发/分片：单线程串行，预留分片接口。**
GSService 单事件循环处理消息，`allocate()` 天然串行，当前无需锁；千级多锚点时按 anchor 预分段是自然的演进方向，`lease_order` 接口不用改。

### 17.2 改动已完成四块，但 simu 编译失败

已改：`scene.py`（地址取全局池第 k 个主机、`pool` 用地址所在 /24）、`node_configs.py`（`service_pools` 清空、加 `lease_order`）、`gs_service.allocate()`（按 `lease_order` 取第 k 个）、`experiment_config.py`（slash32 容量 = 地址池 /24 数 × 241）。

`simu` 在编译 BPF 计划时报：

```text
ValueError: different logical rules compile to the same match at starlink-gateway-…:
('prefix', '198.19.0.13/32');
previous=('destination', 'endpoint', 'zone-b15-c018') incoming=('destination', 'prefix', '198.19.0.13/32')
```

含义：**zone 端点**解析出来的前缀就是该 zone 里终端的地址 `/32`，与 routing.py 为同一终端加的 `/32` push 规则撞在同一个 match 上（两条逻辑规则不同，编译器拒绝）。

### 17.3 为什么"每 UT 一个 /24"能工作

zone → 前缀的映射取自终端的地址/池；每 UT 一个 `/24` 时，zone 规则落到一个**独有的 /24**，而我们的 per-UT push 规则是 `/32`，两者不冲突。一旦所有地址落进同一个 `/24`，zone 规则（endpoint）与 per-UT 规则（prefix）就会指向同一个 `/32`。

顺带修正 16:47 那次失败的归因：不是"路由按 /24"，而是**计划地址与租约不一致**——计划里还是每 UT `/24` 的 `.10`（`198.19.0.10/.1.10/…`），GS 却从全局池顺序发 `.10/.11/.12…`，于是只有 ut1 的地址对得上。

### 17.4 结论与后续

- 本轮**不落地**全局 `/32` 池，`v9.3-s5-20ut-slash32`（每 UT 一个 /24 分配池 + /32 路由/NAT）仍是有效基准；相关未提交改动已全部回滚。
- 要落地需要规划层改动（二选一）：
  1. zone 端点解析到**独立的 /24**（与终端地址解耦），per-UT 规则保持 `/32`；
  2. 或在 routing.py 里检测"该 zone 规则已经覆盖这个 /32"并跳过重复的 per-UT 规则（需要拿到 zone→prefix 的解析结果）。
- 地址容量：改成全局 /32 后 `/16` 有 65,536 个租约（千级够用，不用扩 /13）；当前每 /24 分配池方案千级需要把池扩到 `/14`。

---

## 18. 收尾验证（2026-12-14 晚）

### 18.1 conntrack 快照（v9.3 NAT 补丁验证）

抓取方式：privileged 探针容器 `s5-scale-probe:latest` + `nsenter -t <anchor pid> -n`（宿主上直接 `nsenter` 会 `Permission denied`，之前的空快照就是这个原因）。

锚点 netns 里 nft 规则与 conntrack 实例：

```text
table ip skyseed { chain postrouting { type nat hook postrouting priority srcnat; oifname "access10" masquerade } }

ESTABLISHED src=198.19.1.10 dst=10.150.10.10 sport=45660 dport=9000 -> src=10.150.10.10 dst=10.150.10.254 sport=9000 dport=45660 [ASSURED]
ESTABLISHED src=198.19.3.10 dst=10.150.10.10 sport=52718 dport=9000 -> src=10.150.10.10 dst=10.150.10.254 sport=9000 dport=52718 [ASSURED]
SYN_RECV    src=169.254.11.2 dst=10.150.10.10 sport=50638 dport=9000 -> ...
```

结论：

1. **NAT 生效且是单出口多路复用**：不同 UT（`198.19.1.10`、`198.19.3.10`）经同一个 `10.150.10.254` 出网，靠**源端口**（45660 / 52718）区分，无串扰；条目数与连接数一致。
2. **换星不碰 conntrack**：采样窗口内同一 5-tuple 的 ESTABLISHED 条目持续存在、timer 保持刷新（431999 未回落），服务卫星的变化只走路由；20 UT/600 s 的 `reconnects=0` 也印证切换不会重建 NAT 状态（若 conntrack 被清，TCP 连接必然中断并重连）。证据等级：强间接（采样窗口内没有跨到切换瞬间）。
3. 附注：`169.254.11.2` 的 SYN_RECV 是 UT 在业务地址生效前用 access 地址发起的连接尝试，与 link-local 注册路径一致。

### 18.2 千级阻塞（只记录，待评估）

| 项 | 20 UT 实测 | 1000 UT 外推 | 待评估内容 |
|---|---|---|---|
| bpf.plan 条目 | 77.5 MB / 97,364 个 /32 | ~5M 条目，数 GB | BPF map 容量、加载时间、内存、查表性能——**可能是比地址更早的墙** |
| mesh 链路 | 560 条（28/UT，O(n)） | ~28,000 条 | 建链时间；`/30` 地址段是否够（28,000 个 /30 ≈ 112,000 地址） |
| 启动时序 | 5.58 s/UT（串行） | ~1.5 h | P1 的 100 ms 目标只在 20 UT 验证过；千级需分批/并行启动策略 |

三条都标记 **待评估，不实现**；等 P3 收口后的下一阶段再排。

### 18.3 锚点镜像包列表（只确认，不改）

- `runtime.DEFAULT_PACKAGES = (python3-minimal, iputils-ping, iptables)`，由 `emu.py` 对**所有节点**调用 `install_agent_runtime(node)`（第 56、91 行），没有按节点类型区分。
- 回滚 nftables 包改动后，运行中的执行器容器 `nft -f -` 仍返回 rc=0，锚点 netns 能列出 `table ip skyseed`，说明 **nft 可用**；但直接 `docker run --entrypoint nft skyseed-build:<tag>` 报 `executable file not found`——基础镜像本身不含 nft，实际运行用的是另一个镜像变体。
- **千级前确认**：锚点镜像的包清单来源（是否需要为锚点单独加 nftables / conntrack 工具），以及执行器容器与锚点容器是否同一镜像。本轮不改镜像。

### 18.4 明确不做（避免下轮误启动）

1. 全局 `/32` 池：**暂停**，保持 `/24` 分配池 + `/32` 路由 + nft NAT 的 v9.3 状态；规划层二选一分析见 §17，不实现。
2. P5 前置（解锁 zone 单 anchor 锁定）：不属于本轮，P5 时一起做。
3. 千级阻塞三项：只文档化，不评估不实现。
4. 锚点镜像分装：只确认现状，不改镜像。

### 18.5 锚点镜像 nft 来源（已闭环）

- 部署里所有节点镜像（含锚点 `skyseed-build:1b07029695f1e05f33304088`）逐个测试：`docker run --entrypoint nft <img> --version` 全部 **not found**。
- `CommandChannel` 启动命令是 `docker run … --entrypoint /usr/sbin/chroot <image> /host <sys.executable> -m skyseed.runner.execution_process`，`/host` 是 `--mount type=bind,source=/,target=/host,readonly`——**宿主根目录**。chroot 之后 `nft` 解析到宿主的 `/usr/sbin/nft`（宿主 nftables v1.0.9）。
- 结论：**锚点镜像不需要独装 nft**；执行器的 nft 能力依赖**宿主安装 nftables**。千级前若要全容器化执行环境，需要在镜像里补 nftables。
- 另：`runner.py:358` 的子进程镜像取 `next(iter(deployment.containers()))["Config"]["Image"]`（部署里第一个节点的镜像），不是 `skyseed-build` 标签本身。

---

## 19. 执行环境容器化：前置检查报告（2026-12-14）

**状态：仅完成前置检查，未做改造（暂停）**

**范围**：只枚举依赖与风险，不改代码。v9.3 基准仍走 `chroot /host`。

### 19.1 现状（启动命令）

```text
docker run --rm -i --privileged --pid host --network host \
  --env PYTHONPATH=<宿主 skyseed 源码根> \
  --mount type=bind,source=/,target=/host,readonly \
  --entrypoint /usr/sbin/chroot <节点镜像> /host <宿主 venv python> \
  -m skyseed.runner.execution_process
```

- 生命周期：`Runner.prepare()` 里创建**一个** `CommandChannel`（`runner.py:362`），整个 run 复用，JSON-lines 交互；不是 per-request，也不是 per-UT。关闭时 `close`。
- 外部二进制：只用 `nft`（`_apply_nft`）和 `iptables`/`iptables-legacy`（legacy NAT 路径）。**veth / 地址 / netem / 路由全部走 netlink（`netlink.py`，纯 Python），不 shell 出 `ip`/`tc`。**
- netns 访问：`os.open(f"/proc/{target['pid']}/ns/net")`（`instruction_executor.py:59,191`），`os.setns` 切换；依赖宿主 PID 命名空间。

### 19.2 九项依赖：现状 → 容器化后

| # | 依赖 | 当前用什么 | 镜像内现状（锚点/卫星镜像实测） | 容器化后 |
|---|---|---|---|---|
| 1 | Python/venv | 宿主 `/home/.../.venv-s4`（3.12.3） | Python **3.12.3**（同版本，无需 venv）；`python3-minimal` | 用镜像 `python3`；不再需要宿主 venv |
| 2 | skyseed 源码 | `PYTHONPATH=<宿主源码根>` | 镜像无 skyseed 包 | 二选一：镜像内安装 skyseed（`pip install`）或 bind-mount 源码；`skyseed/__init__.py` 导入 `.scene`，需要 numpy/astropy/sgp4/PyYAML/seedemu 全套依赖 |
| 3 | nft | 宿主 `/usr/sbin/nft` v1.0.9（经 chroot） | **无 nft**（全部节点镜像） | **必须补 `nftables`**；版本与宿主 v1.0.9 兼容（同为 Ubuntu 24.04 系列即可） |
| 4 | ip / tc | 未使用（netlink） | 有 ip、tc | 不需要；保留无妨 |
| 5 | iptables | legacy NAT 路径用（`iptables-legacy`/`iptables`） | 有 | 若彻底删除 legacy 分支则不需要；否则保留 |
| 6 | setns | `--privileged --pid host`，读 `/proc/<pid>/ns/net` | — | 仍需 `--pid host`；权限可用 `--cap-add SYS_ADMIN --cap-add NET_ADMIN`（+ BPF 需要 `CAP_BPF`/`CAP_SYS_ADMIN`）替代 `--privileged`，需实测 map attach 是否需要更多 |
| 7 | `/host` 挂载 | 只用于 chroot 提供 venv + nft | — | 可去掉；若选择挂源码则只挂源码目录（可行只读） |
| 8 | 文件路径 | 子进程只读 `/proc`；诊断日志由父进程写 `output/helper.log` | 容器 `/tmp` 独立 | 容器内不写宿主路径；若需要共享（地址/lease）走 volume，且记住"子进程 /tmp 不共享"的坑只会更强 |
| 9 | `assert_same_source` | 比较子进程与父进程的 `skyseed.__file__` | — | **挂载源码（同路径）时不变式原样可用**；装包方案则路径必然不同，需要改成比较"源码标识"（git sha/版本号 + dirty 标记），由父进程注入环境变量，子进程回报 |

### 19.3 五个阻塞/风险评估

1. **权限模型**：必须能 `setns` 进其他容器 netns 并在其中建 veth/BPF/路由 → 至少 `SYS_ADMIN` + `NET_ADMIN`（BPF attach 可能还要 `BPF`）；`--privileged` 是当前可行做法，收紧到 cap 集需要一次验证。结论：**可行，需实测最小 cap 集**。
2. **能否看到其他容器 netns**：依赖 `--pid host` 读取 `/proc/<host pid>/ns/net`；不需要 `--network host`（子进程自己 setns 到目标 netns）。结论：**保留 `--pid host`；`--network host` 可去掉**（待验证）。
3. **千级规模**：执行器是**每个 run 一个常驻容器**，不是 per-request/per-UT，启动开销与 UT 数无关。结论：**常驻模型不变，无需为千级重新设计**。
4. **镜像一致性**：容器化后执行器需要一个**独立 runner 镜像**（python3 + skyseed + 依赖 + nftables），与节点镜像（`DEFAULT_PACKAGES`：python3-minimal/iputils-ping/iptables）不同。当前 `runner.py:358` 取"部署里第一个节点的镜像"，需要改成专用 runner 镜像。结论：**需新镜像**。
5. **回滚路径**：chroot 路径是 v9.3 基准，改造必须在开关后保留（如 `SKYSEED_RUNNER_CHROOT=1`），默认走旧路径，新路径验证通过再切。结论：**加开关可回滚，必须做**。

### 19.4 建议的最小改造顺序（本轮不执行）

1. 建 runner 镜像（python3 + skyseed + 依赖 + nftables / iptables / conntrack）。
2. `CommandChannel` 按开关二选一：chroot（旧）/ 镜像内 `python -m skyseed.runner.execution_process`（新）。
3. 源码一致性：优先 bind-mount 源码保持 `assert_same_source`；若走装包，改成版本标识校验。
4. 权限：先 `--privileged --pid host` 跑通，再实测收紧到 cap 集；去掉 `--network host`。
5. 用单 UT 验证运行、再 20 UT 回归对比 v9.3（132575 / 0 reconnect / max=1）。
6. 验证通过后才把默认切到容器化，旧路径留作 fallback。

---

## 20. `response["error"]` 防御性检查：状态确认（2026-12-14）

结论：**已实现，不存在 deferred 项**；该检查早于本次根因修复，`_execute_links` 不需要重复加。

- 子进程 `main()` 捕获全部异常，写入 `{"error": traceback.format_exc()}`（`execution_process.py:135-136`）。
- 父进程 `CommandChannel.request()`：子进程退出抛 `RuntimeError("Runner helper exited…")`，响应含 `error` 抛 `RuntimeError(response["error"])`（`execution_process.py:44-49`）。
- `_execute_links` 的 `self._channel.request("apply", …)`（`runner.py:412`）因此会自动抛出，`response["error"]` 在通道层已处理。
- 定性更正已在 §12 记录：本次根因是**子进程加载了另一份 checkout**（PYTHONPATH），不是"错误被静默吞掉"。
- 可选增强（非阻塞、未做）：`RuntimeError` 消息里带上命令名与目标，便于定位；不影响正确性。

---

## 21. 容器化影响面清单：相对 main 新增且在执行器运行时路径上的部分（2026-12-14）

**状态：仅完成影响面清单，未改代码（暂停）**

**范围**：`git log main..HEAD`（main=5bdb131，HEAD=b9baea7，main 是 HEAD 祖先，36 个提交）→ 只筛"新增 + 执行器运行时路径"。

### 21.1 基准事实

- `git diff main...HEAD`：`src/skyseed/runner/` **全部 13 个文件都是新增**（+2,456 行）。main 上没有 runner 运行时，所以**类 C（main 上已有 + 执行器路径）在执行器这条链上为空**；子进程链上的文件全是类 A。
- 子进程 import 链（`execution_process.py` →）：
  - `execution_process.py`（入口）→ `.instruction_executor`
  - `instruction_executor.py` → `.netlink`（`RouteSocket`）、`.bpf.versions`（`LabelVersions`）→ `.bpf.kernel`
  - 其它全部是标准库
- 父进程侧（同属新增但**不在**子进程 import 链）：`runner.py`、`plan_queue.py`、`deployment.py`、`handover_schedule.py`、`examples/**` → 容器化**不需要改它们**（除了 `runner.py:358` 选镜像那一处，属于父进程逻辑）。

### 21.2 影响面表（类 A）

| 文件 / 项 | 为什么在路径上 | 容器化处理方式 |
|---|---|---|
| `execution_process.py` 启动路径 | 子进程入口；`sys.executable`（宿主 venv）、`PYTHONPATH` 注入、`_source_file()`/`assert_same_source()` | 改用镜像 `python3`（3.12.3，与宿主一致）；源码用 mount 或镜像安装；不变量按 §21.3 处理 |
| `skyseed.runner.__init__`（隐式） | `import skyseed.runner.execution_process` 会先执行 `runner/__init__.py` → `from .runner import Runner` → `..pc` → **numpy** | 镜像需装齐依赖（numpy/astropy/sgp4/PyYAML/seedemu），**或**把 `runner/__init__` 改成懒加载（小改动，推荐后者的评估） |
| `instruction_executor.py` `_apply_nft` | `subprocess.run(["nft", …])` ×2（delete table、`-f -`） | **镜像必须补 `nftables`**（已确认节点镜像无 nft） |
| `instruction_executor.py` `_apply_nat`（legacy 分支） | `subprocess.run(["iptables-legacy"\|"iptables", …])` | 镜像已有 iptables；若删除 legacy 分支则不需要（保留亦可） |
| `instruction_executor.py` netns | `os.open("/proc/self/ns/net")`、`os.open(f"/proc/{pid}/ns/net")`、`setns`、读 `/proc/sys/net/ipv4/conf/all/rp_filter` | 保留 `--pid host` + `CAP_SYS_ADMIN`/`CAP_NET_ADMIN`（`--privileged` 兜底）；**不是**二进制/包问题 |
| `netlink.py` | veth、地址、netem、路由、标签 attach 全部走原始 netlink（socket/struct/ipaddress），**无外部二进制** | 不需要补包；只需 CAP_NET_ADMIN（目标 ns 内） |
| `bpf/versions.py`、`bpf/kernel.py` | BPF map 操作走 `ctypes` 直接 bpf 系统调用，无 bpftool | 不需要补包；需要 BPF 权限（`--privileged` 可，cap 收紧后需实测 `CAP_BPF`） |
| `--network host` | 子进程自己 setns 到目标 netns；`--network host` 只影响 `original` 的起点 | 可去掉（待验证） |
| `/host` bind mount | 只用于 chroot 提供 venv/nft；代码里无其它 `/host` 引用 | 容器化后去掉；若用 mount 源码，改成只挂源码目录 |
| 文件路径 | 子进程只读 `/proc`；`helper.log` 由父进程写；无 leas/地址文件在子进程路径上 | 子进程不需要 volume；容器 `/tmp` 独立（诊断写 stderr） |
| `assert_same_source` | 比较子进程与父进程 `skyseed.__file__` | **挂载源码到同路径**：原样有效；**pip 安装**：路径必然不同，改用源码标识（git sha/版本 + dirty），父进程注入、子进程回报 |
| 新增 import 依赖（Python 包） | 子进程本身只用 stdlib；但传递性 import 拉入 **numpy、astropy、sgp4、PyYAML、seedemu** | runner 镜像必须包含（当前节点镜像没有 numpy，实测 import 失败）；或按上表做懒加载以去掉这层依赖 |

### 21.3 重点确认结论

1. **除 nft 外的外部二进制**：子进程链里 `subprocess` 只出现在 `instruction_executor.py` 的 nft 与 iptables（legacy）两处；`netlink.py`、`bpf/*` 无任何外部命令调用。**除 nft 没有别的宿主二进制依赖**。
2. **/32 路由 netlink**：纯 Python netlink，不需要容器内额外工具 ✓。
3. **assert_same_source**：两种源码方案分别处理（见上表）；优先 mount 源码，保持不变量不变。
4. **新增 import 依赖**：`skyseed.runner.__init__` 的 eager import 会把 `pc`（numpy/astropy/sgp4/yaml/seedemu）带进子进程；节点镜像实测 `import skyseed.runner.execution_process` 失败于 `No module named 'numpy'`。→ runner 镜像装全依赖，或改懒加载。
5. **隐式宿主路径**：只有 `/proc/<pid>/ns/net`、`/proc/self/ns/net`、`/proc/sys/...`（依赖 `--pid host`），以及 chroot 的 `/host`（可去掉）；没有其它宿主路径或工具。

### 21.4 结论（本轮不改代码）

- 类 A 的镜像/权限/挂载需求集中在四处：**nftables**、**skyseed 依赖（或懒加载）**、**`--pid host` + caps**、**源码挂载/身份校验**。
- 最小方案：新建 runner 镜像（python3 + skyseed 依赖 + nftables）+ 保留 `--pid host` + mount 源码 + 去掉 `--network host` 与 `/host`。
- 备选优化：`runner/__init__` 懒加载可把 numpy 等依赖移出子进程镜像；`runner.py:358` 改为专用 runner 镜像。

---

## 22. P5-0 前置确认（只读，2026-12-14）

**状态：P5 已暂停；P5-0 完成，P5-1 及之后未做**

### 22.1 八项结论

**1. overlay 现状：MPLS 标签转发（BPF）+ 原生 IP，没有隧道。**
`src/skyseed` 里没有 gtp / ipip / udp tunnel；数据面是 `label_forwarding.bpf.c` + `label_tables.py` 的标签规则（push / swap / pop_deliver）+ `runner/netlink.py` 的 MPLS 路由；UT 侧 `ut/build.py` 打开 `net.mpls.platform_labels`。→ P5-3 **不存在"overlay 端点固定"这个选项**，per-flow 只能做"流分类 + 转发选择"：conntrack mark + 策略路由，或按流下发 MPLS 标签。这是 P5-3 的实现路径依据。

**2. 候选 GS 选择逻辑：按 zone 到 GS 的大圆距离取最近 3 个，静态。**
`routing_model.py:82`：`closest = sorted(grounds, key=distance_key)[:ground_stations_per_zone]`，`ground_stations_per_zone = ANCHORS_PER_ZONE = 3`（simu.py:21）。候选集**不是** feeder 拓扑，是坐标就近；集合在规划期稳定。serving 卫星的可达 GS 链接数由 link plan 按可见性逐时刻决定，**不是固定 3–4 条**（会随轨道变化）。bootstrap 时 ut1：serving `s5-orbit-003-satellite-0007`、anchor `ba263972df57`、feeder 距离 664,911.3 m。

**3. "最近 GS" 序表数据：源齐了，但序表还没生成。**
- `bootstrap.py:114-116` 已有 `anchor_gs`、`anchor_elevation_deg`、`feeder_distance_m`、`gs_control`（`bootstrap.json` 实测存在）。
- `link_candidate_model.py:167-173` 已有每个候选链路的 `propagation_delay_s = distance / c`。
- `physical_results.py` 已保存 `LinkCandidate`。
- **缺口**：目前只给"选中的那个 anchor"存了一条；按 serving 卫星的"候选 GS 有序表"尚未生成，manifest 里没有该字段（manifest ut 只有 `anchor_gs`、`satellites`、`service_address` 等）。P5-1/P5-2 需要从这些现有候选生成序表，数据源齐全，不需要新造数据。

**4. 多 GS 回程解法：推荐"各 GS 各自路由到 UT（分发 /32 可达性）"。**
本实验拓扑里 GS 之间没有直连链路（GS 只连卫星 + 自己的 access 网络）。"归属 anchor 中转"需要 GS↔GS 路径或两次卫星跳，回程绕路且脆弱；"分发"利用现有 GS↔卫星链路，切换时只更新受影响 (UT, GS) 的前缀规则（20 UT × 3 GS = 60 条/批）。→ **选分发方案**。

**5. 端口/地址策略：推荐"每 GS 独立出口 IP"。**
现状就是每 GS 自己的 access 出口（`oifname "access10" masquerade`，出口地址 10.150.10.254）；32 个 GS 就 32 个地址，消耗可忽略。"共享 IP + 端口段"需要中心分配器与共享 L2，本实验没有 → 不选。

**6. 切换时 GS 不可达的语义：流断开、重连后按新序表重选。**
per-flow 固定后，新 serving 卫星若不再连该流所选 GS，该流不可用 → 断开连接；重连后首包按新序表选 GS。**不做 anchor 兜底**（那等于把方案 4 的绕路塞回来）。→ **v9.3 的 0 reconnect 验收不适用于多 GS**；P5-4 重新定义：存活流保持 affinity，断开流允许 reconnect 并重选。

**7. UT 单 IP：确认单 IP。**
各 GS 各自 NAT，回程回到各自 GS，再由该 GS 的 /32 路由送往 serving 卫星；UT 不需要多地址。与之前倾向一致。

**8. 注册协议可扩展。**
`protocol.py` 的 `decode()` 只检查 `REQUIRED_PAYLOAD`（OFFER 必需 `session`、`service_address`），**多余字段不被拒绝**；可在 OFFER 增加 `candidates`（有序列表：gs_id、feeder 延迟/距离）。需要同步改 `gs_service._reply`、`ut_client.on_offer` 与 `tests/ut/test_protocol.py`；其它消费方只有 ut_client（`sat_agent` 只转发，不解析该字段）。

### 22.2 "最近"策略（已定稿，不再讨论，P5-0 复核一致）

候选集 = 当前 serving 卫星直连的 GS；排序键 = feeder 延迟（`feeder_distance_m / c`）取最小；bootstrap 期静态算好、按卫星写入 manifest；UT 新连接首包查表，流内固定，零探测；切换只换行不重算。局限照旧（bootstrap 时刻冻结，600 s 窗口内会漂移；按 27 个切换点重算留待以后）。

### 22.3 P5-1 改动范围（下一阶段执行）

1. `TerminalRoutingModel._prepare_scene`：有 UT 的 zone 不再锁单 anchor；候选取自 `ANCHORS_PER_ZONE=3`（zone 最近 3 GS）。
2. 生成"serving 卫星 → 有序 GS 表"（从现有 `LinkCandidate.propagation_delay_s` 汇总）并写入 manifest 新字段；UT 归属 anchor 仍取其一。
3. **先不改数据面**：规划层只新增候选/序表数据；在开关下保持单 anchor 路径不变（v9.3 行为不变）。
4. 验收：重生成 20 UT 场景，zone 有 3 个候选 GS、UT 归属 anchor 是候选之一、manifest 含序表；数据面路径与 v9.3 单 anchor 一致。

## 23. V17：目的前缀进标签面 + 移除静态 mesh（2026-12-16）

**状态：1 UT 标签面验证通过；mesh 已移除；20 UT 新基准见 §23.5**

### 23.0 用户决定（2026-12-16）

- **outage 窗口选 B**：outage 期间接受断流（符合 P5-0“全不可达即断流”），候选集不跨区域兜底。
- **后续实验先去掉 RegionalGroundOutage**：新增环境变量 `SKYSEED_SKIP_PERTURBATION=1`。`simu.py` 中仅在该变量不为 `"1"` 时调用 `link.set_perturbation_hook(RegionalGroundOutage)`；去掉后 `build.json.perturbation = null`。
- 去掉扰动后重跑 V16 可达性：**27 个切换点 26 个 3 候选全可达，唯一不可达是 t+0（链路尚未建立）**，与预期一致。
- v9.3 `run-20261214-170602`（132575 echoes / 0 reconnect / max=1）明确标注为 **静态 mesh 旁路数据，不代表真实数据面**；移除 mesh 后重新定义基准，不再与 v9.3 对比。

### 23.1 改动（V17 第一批）

1. `src/skyseed/pc/network/routing_model.py`：`GroundStationZoneRoutingModel.__init__` 增加 `destination_prefixes=()`；`compute_routes` 对每个 `(prefix, ground)` 生成一个 `RouteDestination("prefix", prefix)` 需求（target=GS、sources=全部卫星），复用现有 BFS/标签分配。
2. `examples/s4_handover/experiment/ut/routing.py`：`TerminalRoutingModel._prepare_scene` 按 anchor 推导 `10.150.<station_index>.10/32`（echo）与 `10.150.<station_index>.254/32`（GS 控制地址），写入 `destination_prefixes`。
3. `examples/s4_handover/run_multi.py`：anchor GS 上新增 `ip rule add from all to <UT pool> iif access<index> lookup 21331 pref 1`——回程（echo→UT）是转发流量，原来的注入规则只匹配 `iif lo` 的本机产生流量。

计划编译确认：bpf.plan 出现两组新前缀的 push/swap/pop_deliver；`targets.destinations` 含 `kind=prefix` 的 `10.150.10.10/32`、`10.150.10.254/32`；标签链连续（卫星 push 17 → anchor pop_deliver 17；多跳链也验证过）。

### 23.2 第一次 1 UT 验证失败（已定位、已修）

**现象**：上行 SYN 进了标签表（卫星 `tc -s` 的 `complete_push` 有计数，`ip route get 10.150.10.10 from 198.19.0.10 iif ssut1` → `dev sslocalout table 21331`），但：
- echo 0 accepted；echo client 5 次 timeout 后持续 `[Errno 111] Connection refused`；
- anchor conntrack 中 `198.19.0.10` 计数 0（包未到 NAT/转发）；
- **控制面正常**（`register_sent` → `ip_assigned`）。

**根因（tcpdump + 地址检查）**：anchor 的 `ssidentity` 上出现了 `10.150.10.10/32`——它被当成了 anchor 的**本地地址**；`ip route get 10.150.10.10` → `local ... dev lo`。anchor tcpdump 显示它直接回 RST：`10.150.10.10.9000 > 198.19.0.10.xxxxx: Flags [R.]`，所以 UT 看到 Connection refused。
来源：`src/skyseed/runner/bpf/versions.py::prepare_node` 对所有 action 为 `deliver`/`pop_deliver` 的规则都会登记 `local_rules`；`instruction_executor.publish` 据此把前缀装到节点的 ssidentity 上（对 GS 身份地址、zone endpoint 是正确的，但“GS 后面的服务地址”不应归 GS 所有）。
这解释了“控制面通、数据面不通”：两者都走标签面，但 10.150.10.254 是 anchor 自己的地址（本地交付正确），10.150.10.10 被误当成本地地址（应转发到 access10）。

**修复（transit 标记）**：
- `routing_model.py`：对 `destination_prefixes` 产生的需求，在 ForwardingRule 上写 `data={"transit": True}`。
- `plan_compiler.py`：把 `rule.data["transit"]` 提升为规则参数 `"transit": true`（`data` 在 plan_queue 会被剥掉，不能作载体）。
- `runner/bpf/versions.py::prepare_node`：`deliver/pop_deliver` 且 `transit=true` 时不登记 `local_rules`（不装本地地址），pop 后交 IP 栈按 FIB 转发（anchor 主表有 `10.150.10.0/24 dev access10`）。
- 未改 BPF 程序本身。

**修复后 1 UT 验证通过**（含 mesh → 随后去 mesh 两次）：
- `run-20261216-170724`（已无 mesh）：echos 61 / timeout 5（启动瞬态）/ reconnect 0；echo server accepted 1；
- anchor `ssidentity` 不再有 `10.150.10.10/32`；anchor 有 `to 198.19.0.0/16 iif access10 lookup 21331`；
- 控制地址注册链路正常。

### 23.3 移除静态 mesh

- `run_multi.py`：删除 `mesh_address`、`setup_data_mesh`、`follow_attachment`、`mesh.json/mesh-map.json` 读取与 watcher 线程；保留控制 veth、echo server、回程 ip rule。
- `run.py`：删除 `setup_data_mesh`、`follow_attachment`；回程改由既有 `setup_data_path` 线程（anchor 主表 `pool via sslocalout`）承担。
- 删除 `examples/s4_handover/experiment/ut/setup_data_mesh.py`、`tests/ut/test_mesh_address.py`。
- `git grep` 确认 `examples/`、`tests/`、`src/` 中已无 `setup_data_mesh` / `follow_attachment` / `mesh-map` / `mesh_address` 残留（文档中的历史描述除外，后续清理）。
- 不需要重建场景或重跑 simu 才使 mesh 失效；mesh 只是运行时 veth/路由，计划的标签规则不变。

### 23.4 数据面证据（1 UT，无 mesh）

- 卫星：`ip route get 10.150.10.10 from 198.19.0.10 iif ssut1` → `via 169.254.0.1 dev sslocalout table 21331`；BPF `decide`/`needs_push`/`mpls push`/`complete_push` 挂载且有计数。
- anchor：回程 `from all to 198.19.0.0/16 iif access10 lookup 21331`；`10.150.10.10/32` 路由在表 21331（注入）且不再本地绑定；echo server 收到连接并被接受。
- 计划：`10.150.10.10/32`、`10.150.10.254/32` 的 push/swap/pop_deliver 规则存在；transit 标记 10 行（两前缀 × 各节点）。

### 23.5 20 UT 新基准（无 mesh、无 perturbation）

**`run-20261216-171053`，run_multi rc=0**（20 UT 同 zone `zone-b18-c016`、anchor `starlink-gateway-ba263972df57`、echo 10.150.10.10）。

| 指标 | 新基准 | v9.3（静态 mesh 旁路，已废弃） |
|---|---|---|
| echoes（总） | **118,537** | 132,575 |
| 有效吞吐（首个 echo 到最后一个事件） | **20 UT 均 10.00/s**（总有效区间 11,853.8 s，聚合 10.00/s） | ~10/s 量级 |
| per-UT echoes | 5,898–5,960 | — |
| per-UT echo 日志跨度（含启动等待） | 599.9–732.5 s（启动错开） | — |
| reconnect | **0**（20 UT 均为 0） | 1 |
| timeout（总） | 731，**全部发生在启动期**（首个 echo 之前） | — |
| 切换期 timeout | **0**（全部 20 UT） | — |
| max_consecutive_timeouts | 68（启动期；切换期 0） | 1（当日口径） |
| all_registered / all_attached | **20/20 / 20/20** | 20/20 |

- 启动期 timeout 分布：ut1 68 → ut20 5，按 UT 启动顺序递减，原因是 echo client 在 attachment 建立后立即启动，而标签/前缀注入在计划应用后才就绪；这是启动瞬态，不是切换指标（切换期 timeout=0、reconnect=0）。后续可把 echo client 启动挪到 first-plan-ready 之后，使启动期 timeout 归零。
- 结论：**去除静态 mesh + 目的前缀进标签面后，20 UT 场景在 27 个切换点中全部保持连接（切换期 0 timeout / 0 reconnect）；新基准不再与 v9.3 静态 mesh 数据可比。**
- 本轮未加回 RegionalGroundOutage；outage 语义按用户决定 B（窗口内接受断流）。

### 23.5.1 三个差异确认（2026-12-16，只读；两版同口径）

统计方式（v9.3 / v9.4 一致）：从 `tcp-echo.log` 统计；**startup = 首个 `echo` 之前**，**切换窗口 = 首个 `echo` 之后**；除特别说明外使用全量日志；`metrics-multi.json` 是 `collect_metrics` 在收尾前的快照，略小于全量日志。

1. **731 个启动期 timeout = 等首条计划生效，不是路径故障。**
   - 731 个全部在首个 echo 之前；启动跨度和 1472.6 s ≈ 731 × 2 s；有效区间 11853.8 s，有效吞吐 10.00/s。
   - 时间线（monotonic）：runner ready=1140.63；ut1 echo start=1148.60 … ut20 echo start=1274.97（attachment 串行创建期间 echo 已启动）；首条 plan `prepared`=1275.08；首条 route 生效=1280.81；所有 UT 首个 echo=1284.9–1285.8。
   - 结论：echo 在首条 route（前缀注入 / BPF 表）生效前就开始尝试；v9.3 的 mesh 路径建好即通，所以 v9.3 只有 14 个启动 timeout（0–1/UT，启动跨度 0–2 s）。**属合理启动开销，不是路径建立缺陷**；可选优化：等首条 route 生效后再启动 echo client，使启动 timeout 归零。
2. **切换期 timeout=0：口径与 v9.3 一致；v9.3 也是 0，不是 20。**
   - v9.3 全量：14 个 timeout，**全为 startup**（0–1/UT），mid=0；v9.4：731 startup，mid=0。两版的切换期 timeout 都为 0，切换不丢包并非相对 v9.3 的新改善；变化只在启动等待。
3. **`max_consecutive=0` 只在切换窗口成立，整体口径不是 0。**
   - v9.4 整体（含 startup）= **68**（ut1 的启动连续 timeout），切换窗口=0；v9.3 整体=**1**（startup），切换窗口=0。统计方式没变；对外必须写明“切换窗口 max_consecutive=0；整体=68（启动期）”。
4. **echoes 差：与 v9.3 同口径约 −11.0%，不是稳态退化。**
   - 全量日志：v9.3`133,222` vs v9.4`118,537`（−11.0%）；metrics 快照：`132,575` vs `117,887`（−11.1%）。用户看到的 10.6% 是“v9.4 全量日志 vs v9.3 metrics 快照”的混用口径。
   - 原因：v9.3 总有效区间 13,280.0 s、速率 10.0318/s；v9.4 有效区间 11,853.8 s、速率 9.9999/s。启动等待增加约 1,426 s（731×2 s≈1,462 s），稳态速率基本不变（−0.3%）。
   - 基准说明：本文 §23.5 与 README 以全量日志 `118,537` 为准，并注明 metrics 快照 `117,887`；后续对比必须同口径。

### 23.6 当前状态

- 已提交（v9.4）：`53dbd34` label 前缀/transit、`7d57f72` mesh 移除、`cf8d4e0` perturbation 开关、`33ef707` 文档 §23（Tag `v9.4-s5-20ut-reallabel`）；README 基准更新 `09bae28`；已推送 `feature/ut`（`c8d8c8f..09bae28`）。
- 计划已按“无 perturbation + transit + 目的前缀”重建；`s5out-32zero/plans` 为当前计划。
- 清掉了输出目录里遗留的旧 `agents/mesh.json`、`agents/mesh-map.json`（新代码不再生成）。
- 验证路径：**run_multi.py** 的 1 UT（有/无 mesh 各一次）与 20 UT 基准；**run.py（legacy 单 UT S4 demo）仅做了删除 mesh 的代码改动，尚未重跑验证**（回程改走 `setup_data_path` 线程）。
- 测试：与本次改动直接相关的 `tests/unit/network/test_routing.py`、`tests/unit/examples/test_terminal_routing.py`、`tests/unit/compiler` 共 23 passed / 7 skipped。全量 `tests/unit tests/ut` 为 14 failed / 387 passed / 8 skipped；失败项均为本分支既有问题（如 address_pool 期望旧地址、NAT 默认 backend、attachment `docker inspect` 参数、packaging、S4 scene 参数），与 §23 改动无关，未在本轮处理。
- `.probe/v17-label-prefix-attempt.diff` 保留第一次失败尝试的原始补丁（仅供参考；后续修复已在其上叠加）。
- 参考：`origin/development` 的 S4 例子里 `attachment.py` 本来就没有静态 mesh，UT↔GS 直接用标签面（目的地址是 GS 自己的身份地址，交付到本机正确），所以开发版能稳定切换；S5 引入“GS 后面的 echo 服务”后，把该服务地址误当 GS 本地地址才暴露了本次问题。

### 23.7 下一步

1. 20 UT 基准结果填入 §23.5；确定新基准的 echoes/duration、max_consecutive_timeouts、reconnect 口径。
2. V13/V14：多目的 + GS→目的度量 + 多宿主配置（P5-1 前置）。
3. 再决定是否加回 RegionalGroundOutage；outage 语义按 B（断流）。

## 24. P5-1（候选解锁 + 注册协议）与 V13/V14（多目的静态表）（2026-12-16）

**状态：P5-1 代码/单测/开关验证通过；开关关闭 20 UT 回归通过；V13/V14 数据层与校验通过，运行时多宿主未接线**

### 24.0 决策与开关

- 决策 1 选项 C：保留 bootstrap 归属 anchor；zone 候选 = 最近 top3 ∪ {anchor} 去重（通常 3、极少数 4）。
- 决策 2/3：候选集再与可达性（ISL）过滤；per-目的排序键 = GS→目的距离/延迟（静态）+ 动态可达性。序表定义：**目的前缀 → 候选 GS 排序列表**。
- 新开关 **`SKYSEED_MULTI_GS=1`**（默认关）。关闭时 v9.4 行为完全不变（`_prepare_scene` 仍锁定单 anchor；manifest/GS 配置不写 candidates；OFFER 无 candidates）。
- 原 `SKYSEED_SKIP_PERTURBATION=1` 保持不变。

### 24.1 P5-1 改动

1. `examples/s4_handover/experiment/ut/routing.py`：新增 `zone_candidates(associations, uts)`；开关打开时 `_prepare_scene` 用 base top3 + 各 UT anchor（去重）作为 zone 候选；关闭时走原单 anchor 逻辑（原 `require_distinct_anchors` 冲突检查仅在关闭时保留）。
2. `examples/s4_handover/experiment/ut/node_configs.py`：
   - 开关打开时用 `GroundStationZoneRoutingModel(ground_stations_per_zone=env 值)` 计算 zone 候选，写入每个 anchor GS 配置的 `candidates: {ut_id: [gs...]}`；
   - manifest 每个 UT 增加 `candidates`（排序为 zone 最近 GS 顺序 + 追加不在其中的 anchor）；
   - 关闭时不写这些字段。
3. `src/skyseed/ut/protocol.py`：OFFER 的 `candidates` 为可选字段；出现时必须是**非空字符串列表**，否则 `ProtocolError`；不影响旧 OFFER（无 candidates）。
4. `src/skyseed/ut/agents/gs_service.py`：`on_register` 在 GS 配置有 `candidates[ut]` 时把它加入 OFFER payload。
5. `src/skyseed/ut/agents/ut_client.py`：`self.candidates` 保存候选表，收到带 candidates 的 OFFER 时记录 `candidates_received` 日志；无字段时行为不变。
6. `sat_agent.py` 未改：`on_relay_downlink`/`on_relay_uplink` 透传整个 message，不解析 OFFER payload。
7. 新增测试：`tests/ut/test_protocol.py`（候选可选/类型校验）、`test_gs_service.py`（配置有则带、无则不带）、`test_ut_agent.py`（保存候选表）。

### 24.2 P5-1 验证结果

**开关打开（`SKYSEED_MULTI_GS=1` 生成计划）**：
- 20 UT manifest：所有 UT `candidates = ["starlink-gateway-ba263972df57", "starlink-gateway-043377894d8f", "starlink-gateway-6be24a15fc6d"]`；3 个候选，包含归属 anchor（anchor 本来就在 top3 内，故去重后 3 个）。
- anchor GS 配置：`candidates` 含 20 个 UT 的候选表。
- 计划：`zone-b18-c016` 的 zone push 网关为 3 个候选 GS（均编译出 push/swap/pop_deliver）；3 个候选 GS 的 node 目的也都有完整标签路径（29/32/26 个节点参与）。
- **OFFER（用真实生成的 GS 配置跑 `GSService.on_register`）**：payload 含 `candidates = [ba263972df57, 043377894d8f, 6be24a15fc6d]`。
- 1 UT 运行时（multi-on 计划，`run-20261216-174253`）：echoes 79 / reconnect 0，注册/附着/echo 正常。
- 注意：该 run 的 UT 日志没有 `candidates_received`：预创建 UT 容器运行的是 `skyseed-ut:latest` 镜像内**烘焙的** agent 代码（`_start_agent` 在 ZERO_INJECT 下不执行，runtime bundle 只同步到节点容器），所以 UT 侧新 `on_offer` 未在运行时生效。已通过真实配置的 OFFER payload 检查 + 单测覆盖；**要让运行时 UT 日志出现 `candidates_received`，需重建 `skyseed-ut:latest`（或给预创建 UT 容器同步 runtime bundle）**，列为后续项。
- 另：1 UT run 后 `s5out-32zero/plans` 仍是 multi-on 计划；已在下一条回归前用默认开关重生成了 switch-off 计划。

**开关关闭 20 UT 回归（`run-20261216-175138`）**：
- manifest 无 `candidates` 字段；GS 配置无 `candidates` 键。
- `echo=118,539`、`reconnect=0`、`startup timeout=724`、`mid timeout=0`、`max_all=67`（全为启动期）、`max_mid=0`、20/20 assigned/attached。
- 对照 v9.4 `118,537 / 0 / 731 / 0 / 68`：差异在启动计时抖动范围（echoes +2、startup −7）；**开关关闭时 v9.4 行为不变**。

**测试**：P5-1 + routing/terminal 相关 59 passed；加入 V13/V14 测试后定向套件 61 passed。

### 24.3 V13/V14：多目的 + GS→目的度量 + 多宿主配置（数据层）

1. 新模块 `examples/s4_handover/experiment/ut/destinations.py`：
   - `validate_destinations(entries)`：校验并归一化 `{name, prefix, hosts:[{gs, latency_ms}]}`；要求至少 1 个 host、GS 不重复、延迟非负、前缀不重复；hosts 按 `(latency_ms, gs)` 排序；输出带 `multi_hosted` 标志。
   - `latency_map(table)`：`prefix -> {gs: latency_ms}`，供后续 per-目的排序使用。
   - `classification(table)`：单宿主/多宿主计数与前缀列表，作验收用。
2. 新配置 `examples/s4_handover/experiment-s5-20zone-destinations.yaml`（20 UT 场景 + 4 个目的）：
   - 单宿主 3 个：`10.150.10.10/32`（anchor GS，5 ms）、`10.150.15.10/32`（GS 043377894d8f，6 ms）、`10.150.16.10/32`（GS 6be24a15fc6d，7 ms）；
   - 多宿主 1 个：`10.170.0.10/32`，3 个 GS 的静态延迟分别为 4/9/14 ms；
   - 分类结果：`total=4, single_hosted=3, multi_hosted=1`。
3. 接入：`experiment_config.py` 读取并校验 `destinations`（缺省 `[]`）；`scene.py` 把 `destinations` 写入 `scene.data["experiment"]`；`node_configs.py` 在 destinations 非空时写入 manifest；`build.json` 通过 experiment 保留该表。
4. 新增测试 `tests/unit/examples/test_destinations.py`：校验 20zone 表的单/多宿主分类、延迟映射、排序与非法输入拒绝；定向套件 61 passed。
5. **范围说明**：本轮只造数据/配置/校验，未启动多个运行时 echo server，也尚未把多宿主前缀编译到数据面（同一前缀多 GS 需要后续 per-目的选择和标签方案）；序表生成（目的前缀 → 候选 GS 排序，按延迟 + 候选集/ISL 过滤）是下一步，依赖本表。

### 24.4 下一步

1. 重建 `skyseed-ut:latest`（或给预创建 UT 容器同步 runtime bundle），在运行时观察 `candidates_received`。
2. 用 V13/V14 静态表生成“目的前缀 → 候选 GS 排序”，并与 zone 候选集求交；再进入 per-目的选 GS 的数据面实现（P5-2/3）。
3. 运行时多目的 echo server + 多宿主前缀支持。
4. 评估加回 RegionalGroundOutage（outage 语义 B）。

## 25. P5-1 运行时闭环与序表生成（2026-12-16 晚）

**状态：UT 侧 candidates_received 运行时闭环；序表（目的前缀 → 候选 GS 排序）生成并接入 simu；per-目的数据面仍未接**

### 25.1 UT 镜像重建与 candidates_received 闭环

- 用 `.probe/build_m2_images.sh` 重建 `skyseed-ut:latest`（BASE `s5-node-test:latest`，当前镜像 `d3cd364a38d6`）和 `skyseed-echo:latest`；该脚本把当前 `src/skyseed/ut/*.py` 与 `agents/*.py` 烘焙进镜像。
- 重新生成 multi-on 计划（`SKYSEED_MULTI_GS=1`、`SKYSEED_SKIP_PERTURBATION=1`）并跑 1 UT（`SKYSEED_ONLY_UT=ut1`，`run-20261216-194716`，project `s537`）：
  - echoes 70 / reconnect 0；
  - `ut-agent.log` 出现：`candidates_received candidates=starlink-gateway-ba263972df57,starlink-gateway-043377894d8f,starlink-gateway-6be24a15fc6d ...`；
  - UT 容器内 `ut_client.py` 确认含 `self.candidates` / `payload.get("candidates")` 代码。
- **P5-1 UT 侧运行时验证闭环**。此前“UT 日志没有 candidates_received”的原因确认为 UT 镜像为旧烘焙版本；重建即可。
- 仍记录一项：候选集为 4 个的情况（anchor 不在 zone top3）逻辑已支持但当前 20 UT 场景未产生（anchor 在 top3 内），未实测。

### 25.2 序表生成（目的前缀 → 候选 GS 排序）

**实现**：
- 新模块 `examples/s4_handover/experiment/ut/orderings.py`：
  - `link_graph(link_state)`：把链路状态拆成卫星-卫星邻接、GS→卫星邻接；
  - `reachable_grounds(link_state, serving, candidates)`：从 serving 卫星在卫星图上 BFS，返回候选 GS 中其 feeder 属于该连通分量的；
  - `serving_at(events, seconds)`：按 zone handover schedule 取当前服务卫星；
  - `build_orderings(scene, link_plans, network, build, per_zone)`：
    - 候选集 = P5-1 定义的 zone nearest top3 ∪ anchors（去重）；
    - 样本时间 = execution_link 计划记录边界 ∪ zone 交接点；
    - 每个样本计算 `reachable_candidates`（ISL 动态过滤），再对每个目的前缀输出 `order` = 候选中可 Reach 的 hosts（hosts 已按 latency 排序）；
    - 附带 `latencies`（prefix → {gs: latency_ms}）；
  - `save_orderings` 写 `agents/destination-orderings.json`；CLI 入口可用 `SKYSEED_OUTPUT=... python examples/.../orderings.py`。
- `destinations.py` 新增 `order_destinations(table, candidates, reachable)`，复用 `latency_map` 的排序；
- `simu.py` 接入：场景 `experiment.destinations` 非空时，在 `save_configs` 之后自动生成序表（避免 `save_configs` 清理 `agents/*.json`）；
- 单元测试：`tests/unit/examples/test_destinations.py` 增加延迟/候选/reachability 过滤与 ISL 连通分量测试，4 passed。

**验证（在 V13/V14 场景 `s5scene-dest` 上）**：
- simu 自动输出：`Destination orderings: 4 prefixes -> .../agents/destination-orderings.json`；
- 文件：4 个目的前缀、zone 候选 3 个、35 个样本；每个样本的 `order` 长度随可达性变化；
- 样本 `t=10s` 起 34/35 个样本 3 候选全可达；仅 `t=0` 为 0（启动瞬态，与 V16 一致）；无 partial 样本（无 perturbation 时）；
- 例（t=10s）：`10.150.10.10/32 → [ba263972df57]`、`10.150.15.10/32 → [043377894d8f]`、`10.150.16.10/32 → [6be24a15fc6d]`、`10.170.0.10/32 → [ba263972df57, 043377894d8f, 6be24a15fc6d]`（按 4/9/14 ms）。
- 未做但已明确：数据面 per-目的选 GS（卫星按表选最前可达 GS、压标签、转发）；运行时 4 个 echo server 与多宿主目的；4 候选实测。

### 25.3 当前状态与下一步

- 本轮改动：`destinations.py`（order_destinations）、`orderings.py`（新）、`simu.py`（自动生成序表）、`test_destinations.py`；未改数据面。
- 下一阶段：把序表与 per-目的选 GS 接入卫星数据面（P5-2/3），并做 `SKYSEED_MULTI_GS=1` 下 4 目的（含三宿主 10.170.0.10）运行时验证；之后评估加回 RegionalGroundOutage。
- 环境产物：UT/echo 镜像已重建；`s5out-32zero` 当前为 **multi-on** 计划/config（`run-20261216-194716` 之后）；`s5scene-dest` 为 V13/V14 场景与序表输出。
