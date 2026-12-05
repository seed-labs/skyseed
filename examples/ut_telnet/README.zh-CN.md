# UT telnet handover

一个用户终端（UT）通过卫星接入地面网络，在**服务卫星不断切换**的情况下，保持一条
telnet 会话不中断。

这是 UT 接入模型的第一个可运行阶段：验证"换星只改标签、不改会话"。

## 拓扑

```text
                    ┌── access1 ── S1 ─┐
   UT (192.0.2.10) ─┼── access2 ── S2 ─┼── backbone ── GS ── ground1 ── GR ── ground2 ── Server
                    └── access3 ── S3 ─┘                      (telnetd)
```

- **UT** 同时持有三条接入链路，业务地址 `192.0.2.10/32` 挂在 dummy 接口上，不随链路变化。
- **S1/S2/S3** 是 MPLS 边缘：下行按标签把包交给 UT 的接入链路，上行按"源地址 + 入口接口"查表压标签。
- **GS** 是地面锚点：对 UT 的 `/32` 只维护一条 `encap mpls` 路由，标签决定当前由哪颗卫星服务。
- **Server** 跑 `busybox telnetd`，是 telnet 会话的终点。

## 一次切换只改两处

```text
UT : ip route replace default via <新卫星接入地址> dev <新接入链路> src 192.0.2.10
GS : ip route replace 192.0.2.10/32 encap mpls <新标签> via <新卫星骨干地址> dev backbone
```

标签表：

| 卫星 | 下行标签（GS 压） | 上行标签（卫星压） |
|---|---|---|
| s1 | 1000 | 2000 |
| s2 | 1001 | 2000 |
| s3 | 1002 | 2000 |

上行标签暂时共用一个值：只有一个锚定 GS 时它不承担区分作用，但接口形状保留，加第二个 GS 时不需要改结构。

## 固定 GS 锚点 + 集中式 NAT

场景配置里有两件事不是"默认值"，而是这套模型的成立条件：

```python
Scenario(..., stable_ground_link=True, nat_source="192.0.2.0/24")
```

- **`stable_ground_link`**：一个 Zone 在整个运行期锚定同一个 GS。切换只改它压的标签，
  不改锚点。地面侧因此不需要重新学习一个 Zone 在哪里——这是把 NAT 放在单一节点上的前提。
- **`nat_source`**：业务地址取 `192.0.2.0/24`（RFC 5737 文档网段），刻意在地面侧不可路由。
  GS 在出口方向统一做源地址转换：

  ```text
  iptables -t nat -A POSTROUTING -s 192.0.2.0/24 -o ground1 -j MASQUERADE
  ```

  服务器只看到 GS 的 `10.9.0.254`，加一个终端不需要改任何地面路由。
  规则带 `-C` 先查后加，容器重启不会叠规则。

**地面路由器不再持有 UT 的业务地址。** 开了 NAT 之后 GR 上没有任何指向 `192.0.2.10` 的路由；
如果它还在，说明 NAT 没生效、回程走的是直连路由，切换时必然断。

验证服务器看到的是 GS 地址（而不是 UT 的业务地址）：

```bash
docker exec hnode_2_server busybox netstat -tn | grep ':9000\|:23'
# foreign address 应为 10.9.0.254（GS 地面地址），而不是 192.0.2.10
```

### 内核要求与降级模式（`UT_NAT=0`）

源地址转换需要内核提供 `nf_nat`。**WSL2 默认内核没有**，实测三种目标全部不可用：

```text
Warning: Extension MASQUERADE revision 0 not supported, missing kernel module?
iptables v1.8.10 (nf_tables): RULE_APPEND failed (No such file or directory)
```

`SNAT`、`REDIRECT` 报同样的错，`modprobe xt_MASQUERADE` 也失败（`/lib/modules` 下没有该内核的模块）。
这是宿主机内核能力问题，不是配置问题，容器里无论加什么权限都绕不过去。

在不支持 NAT 的宿主机上用 `UT_NAT=0` 构建，退回"地面侧直连业务地址"的拓扑：

```bash
UT_NAT=0 python3 build_network.py     # 编译时打印 nat_source: off
```

这个模式下 GR 保留 `192.0.2.10/32 via GS` 的路由，回程靠这条路由，服务器看到的是
UT 的业务地址。**接入、注册、切换、MPLS 标签逻辑完全一致**，只有"服务器看到谁"不同。
支持 `nf_nat` 的内核（普通 Linux 主机）上默认模式原样生效，无需改代码。

## 运行

```bash
# 1. 编译（生成 output/docker-compose.yml）
python3 build_network.py

# 2. 构建并启动
cd output && docker compose -p ut up -d --build && cd ..

# 3. 演示：建 telnet 会话 → 切换 5 次卫星 → 检查序号连续性
sh demo.sh
```

`demo.sh` 会打印每次切换的两条命令、UT 的默认路由和 GS 的标签路由，最后给出判定。

手动切换一次：

```bash
python3 handover_cli.py --to s2 --explain | sh
```

## 判据（双向 + 可测量）

会话是**双向**的：UT 每 400 ms 发一行 `MSG<n>`，服务器把每一行原样回显成 `ACK MSG<n>`。
所以每个 ACK 同时证明两件事——上行到达、下行返回。

另有两条独立判据，都不依赖 telnet 协商：

- **裸 TCP 往返**：UT 每 100 ms 发 `PING <seq>`，服务器回 `PONG <seq>`，要求 1 秒内到达，
  客户端按 seq 匹配（迟到的旧回复会被丢弃，避免一次超时引发级联误判）；
- **切换时刻交互**：**每次切换注入一个** `TOKEN<k>`，要求被回显。5 次切换 = 5 个 TOKEN，
  与切换次数严格 1:1，不存在"哪几次有、哪几次没有"。

同时 UT 以 100 ms 间隔 ping 服务器，三个卫星接入口持续抓包，`analyze.py` 按每次的
`[t0, t1]`（命令序列起止，含 `docker exec` 开销，实测 4–6 秒）计算丢包与恢复时间。

### 正常模式实测（5 次切换）

| # | 目标 | 窗口时长 | 丢包 | 恢复 | 窗口报文 s1/s2/s3 |
|---|---|---|---|---|---|
| 1 | s2 | 5.50 s | 0 | 95 ms | 54 / 2 / 0 |
| 2 | s3 | 4.53 s | 0 | 53 ms | 0 / 44 / 3 |
| 3 | s1 | 4.43 s | 0 | 33 ms | 3 / 0 / 43 |
| 4 | s2 | 4.32 s | 0 | 95 ms | 42 / 3 / 0 |
| 5 | s3 | 4.28 s | 0 | 61 ms | 0 / 42 / 3 |

双向 telnet：60/60 ACK，5/5 TOKEN。裸 TCP：450/450 PONG，0 超时，最大往返 0.9 ms。

### 反例实测（旧星提前撤销交付）

`MODE=counterexample sh demo.sh`：先删掉 s1 上的交付路由，等 1 秒（模拟 GRACE 已到期但
UT 还没切），然后才执行切换。

| 窗口时长 | 丢包 | 速率 | PONG 超时 | 最大往返 | 恢复 | 窗口报文 s1/s2/s3 |
|---|---|---|---|---|---|---|
| 5.74 s | 52 | **9 /s** | 6 | 251 ms | 12 ms | 55 / 3 / 0 |

整个窗口内每秒丢 9 个探测包——相当于全速率中断。这就是"旧星提前撤销"的可观测后果，
也是 M1 必须用 PREPARE/PREPARED 把撤销压到 T 之后的原因。

### 为什么正常模式是零丢包

**不是切换顺序的功劳，而是三颗星都预装了交付路由、UT 三条链路一直在线。**

- **ut-first**：上行立刻走新卫星；下行在 GS 改标签前仍发往旧卫星，旧卫星照常把包送到
  UT 的旧接入口（目的地址是本地地址，UT 照样收）。
- **gs-first**：下行先切到新卫星；UT 还在用旧链路发包，回程却已从新卫星下来，同样能收。

窗口内的报文计数正好印证：ut-first 时旧星上还有 54 个上行包，新星只出现切换后的 2–3 个。

所以 M0 测的是"多路径冗余下的无缝"，不是"单路径真实切换"。M1 必须把交付收敛到
**只由当前服务星（及已 PREPARED 的候选星）持有**，否则切换窗口永远测不出真实代价。

## M1 验收标准（本阶段实测基线）

- 正常切换：单次丢包 ≤ 2 个探测包、恢复 ≤ 600 ms、窗口内 PONG 无超时、TOKEN 100% 回显；
- **反例必测**：旧星在 T 之前撤销交付时，必须观测到 `≥ 3 包` 或 `≥ 1 次 PONG 超时`，
  否则说明撤销没生效、GRACE 逻辑没有被真正验证；
- 反例的容忍度参照实测：1 秒提前撤销 ≈ 10 个丢包（10/s），因此"≥ 3 包"足以区分
  "撤销生效"与"没有撤销"。

M1 引入控制消息后允许放宽到 ≤ 5 包 / ≤ 1 s，但必须记录实测值而不是估算。


## 两个必须记住的实现细节

**1. `rp_filter` 会把第一个包丢掉。**
UT 的源地址 `192.0.2.10` 在接入网里不可路由（这是刻意的：业务地址不进 IGP）。
卫星若开着 strict/loose 反向路径检查，会认为源地址不可达而丢包，表现为"ARP 通、ping 不通、
骨干口一个包都没有"。所有转发节点必须把 `conf/*/rp_filter` 置 0。

**2. 业务地址不能进 IGP。**
四个候选节点都持有同一个服务地址的场景下，一旦它被 OSPF 通告，普通 IP 路由就会自己算出
一条路径，标签切换就失去意义。B34 的 T7 用例专门验证了这一点。

## M1 agent 运行时与构建耗时

三个 agent 统一用 **Python 3**（`python3-minimal`，不装 `python3`/`python3-full`），由
`build.py` 的 `_agent_runtime()` 安装运行时，启动命令统一为
`PYTHONPATH=/opt/skyseed-ut python3 /opt/skyseed-ut/agents/<agent>.py`。

实测构建增量（本机，阿里云源）：

| 场景 | 耗时 |
|---|---|
| 单节点冷装 `python3-minimal`（含 `apt-get update`） | 29–35 s |
| UT 镜像完整重建（含 python3 + 协议层） | 25 s |
| 镜像体积增量 | 约 21 MB |

**阈值 30 s**：单节点冷装已经贴着阈值。M1 有 5 个 agent 节点（UT + 三颗星 + GS），
Docker 并行构建能摊薄墙钟时间，但冷缓存下总增量预计 40–60 s。
**如果频繁重建变得难受，应把这层预装进自定义基础镜像**（如 `skyseed-agent-base`），
而不是每节点重复 apt。

### 为什么 agent 用挂载而不是打进镜像

`_agent_runtime()` 把包目录 **bind mount** 到 `/opt/skyseed-ut`，而不是 `importFile` 拷贝：

- 改 agent 或 `protocol.py` 只需重启容器，**不用重建镜像**（实测全量构建 25 s → 6 s）；
- 容器内只读访问该目录；agent 的日志写 `/tmp`（`--log-file`）或 stdout（`docker logs`）。

可移植性：

| 环境变量 | 作用 |
|---|---|
| `SKYSEED_UT_AGENT_SOURCE` | 覆盖挂载源路径，默认本仓库的 `new_src/skyseed/ut/` |
| `SKYSEED_UT_AGENT_COPY=1` | 不支持 bind mount 时回退为拷进镜像（此时改代码需重建） |

### 许可签名（M1）

`gs_sig` 用 **HMAC-SHA256 + 预共享密钥**，密钥写在场景配置里，签名覆盖
`handover + service_address + activate_at` 三个字段（`skyseed/ut/signing.py`），只用标准库。

S_new 在 PREPARE 阶段**必须验签**，失败直接回 `PREPARED(ok=false)`——M1 不接受无签名许可。
生产环境应换成非对称签名（GS 私钥、卫星持公钥），只需替换 `signing.py`，调用点不变。

## M1：协议驱动的切换（demo_m1.sh）

M0 的切换由脚本执行两条命令；M1 由三个 agent 用协议完成：UT 发 PREPARE → GS 验签并转发 →
目标星双路探测后回 PREPARED（同时抄送 GS）→ GS 在 `T-200ms` 决策、在 T 换标签 →
UT 在 T 改默认路由。触发方式只是一个 plan 文件（`/tmp/handover_target`），因为 M1 还没有 P&C 服务。

```bash
PYTHON=<venv>/bin/python sh demo_m1.sh
```

实测（5 次切换，UT 依次 s1→s2→s3→s1→s2→s3；2026-12-05，官方纯净基线上的移植版本）：

| # | 目标 | 窗口 | ICMP 丢包 | 恢复 | 窗口报文 s1/s2/s3 |
|---|---|---|---|---|---|
| 1 | s2 | 4.23 s | 0 | 20 ms | 31 / 8 / 0 |
| 2 | s3 | 3.50 s | 0 | 26 ms | 0 / 31 / 8 |
| 3 | s1 | 3.50 s | 0 | 2 ms | 8 / 0 / 31 |
| 4 | s2 | 3.50 s | 0 | 70 ms | 30 / 9 / 0 |
| 5 | s3 | 3.50 s | 0 | 56 ms | 0 / 30 / 9 |

五个窗口**全部 0 丢包**，恢复 **2–70 ms**（同一套代码早前一次运行为 10–84 ms，
都远在 600 ms 预算内）。双向 telnet 60/60 ACK、5/5 TOKEN；裸 TCP 637/637 PONG，
0 超时，往返 0.2 / 0.4 / 0.7 ms（最小/平均/最大）。三项判据全部通过。

### M0 与 M1 互斥（`demo.sh` 会拒绝启动）

M0 用 `ip route` 直接改数据面，M1 的 agent 同时在维护交付路由与标签；两者混跑会互相覆盖。
实测：agent 活跃时跑脚本切换，**单个窗口丢 250 个包**，而任一模式单独跑都是 0。

`demo.sh` 因此先扫描 agent 进程，发现就**拒绝启动**并给出两条出路：

```text
检测到 M1 agent 仍在运行: hnode_2_ut1 rnode_2_gs rnode_2_s1 rnode_2_s2 rnode_2_s3
拒绝运行：M0 的脚本切换会和 M1 agent 抢数据面，实测会造成整窗口丢包。
  · 想跑协议驱动切换（M1）：sh demo_m1.sh
  · 坚持跑本次脚本切换（M0）：M0_AGENTS=stop sh demo.sh
```

`M0_AGENTS=stop` 会杀掉 UT/GS/卫星上的 agent 进程跑完本次演示，之后用
`docker compose -p ut restart` 恢复 M1。

### 启动时序：为什么以前会出现 `?`

两个采集进程原来用 `( ... & )` 起，跟着 `docker exec` 的会话一起被回收，
于是窗口里没有样本，`analyze.py` 判为"丢包未知"（`?`）。现在三处改动：

1. `nohup setsid` 让采集进程脱离 exec 会话；
2. 起完**等样本到齐**（ICMP ≥10 条、TCP ≥10 条）再开始切换，等不到就直接报错退出；
3. telnet 会话改为等第一条 `ACK MSG` 出现，而不是固定 `sleep 5`。

**窗口边界来自日志**：`prepare_sent` → `switched` + 500 ms，由 `analyze.py --mode=log-driven` 解析，
不再依赖脚本计时。日志用 `docker compose logs --since <本次启动时刻>` 截取，否则上一轮的窗口会混进来。

**观察到 UT 与 GS 在同一毫秒完成切换**（如 `07:47:22.136` 两侧各一条）。这是仿真环境产物：
所有容器共用宿主时钟，偏差实际为 0。真实环境要按 `COMPLETE.activated_at` 与 GS 本地 T 比对来测偏差，
验收口径仍是"≤100 ms 为目标，>200 ms 记录但不阻断"。

## 轨道驱动：服务星按仰角自动切换（接缝①）

M1 之前的切换由脚本点名。接缝① 接上后，**服务星由几何算出**：

- `geometry.py` 把轨道参数换算成 ECEF，算仰角与斜距；
- `assignment.py` 在每个 Zone 的代表点选"仰角最高且高于门限"的卫星，
  带 2° 迟滞避免两颗星仰角接近时来回抖；
- `ut_client` 每 3 s 问一次，发现换星就照常发 PREPARE——**协议链路一行未改**。

配置在 `build_network.py`：三颗赤道轨道、相位相隔 120°、周期 180 s，
仰角门限 5°、迟滞 2°、评估间隔 3 s。

```bash
sh demo_orbit.sh          # 默认观察 240 秒，不写任何 plan 文件
```

实测（200 秒，全程无脚本触发）：

| 时间 | UT 默认路由 | 说明 |
|---|---|---|
| t=40s | access1 | s1 过顶 |
| t=80s | access3 | 自动切到 s3 |
| t=160s | access2 | 自动切到 s2 |
| t=200s | access1 | 再切回 s1 |

GS 侧三次 `committed`（标签 1002 / 1001 / 1000）；telnet 同一连接 60/60 ACK 无缺失。

两点需要说明：

1. **轨道模型只决定"选哪颗星"**，不改变模拟链路的可用性。`no_service` 表示当前没有卫星在
   仰角门限之上，此时保留最后一颗卫星、不切换——把业务掐断比维持旧星更糟。
2. 两个演示共用一套部署：`/tmp/assignment_off` 关闭自动切换（`demo_m1.sh`、`f1_inject.sh`
   自己会创建），`/tmp/handover_target` 仍是手动覆盖，优先级高于 assignment。

## 演示走查（2026-11-12）

演示前逐项验证过，结论如下：

| # | 检查项 | 结果 |
|---|---|---|
| 1 | `demo_m1.sh` 在 v0.4 下仍走脚本触发 | ✅ 5 次切换、0 丢包、三条判据全过 |
| 2 | `demo_orbit.sh` 窗口与可见性 | ✅ 120 s 能看到 1–2 次自主切换，切换瞬间打印 `>>> 服务星自动切换`；默认 240 s |
| 3 | `assignment_off` 的顺序 | ✅ m1 自己创建、orbit 自己删除、m1 再跑仍正常 |
| 4 | telnetd 与客户端 | ✅ 服务器 `*:23` 在监听，UT 有 `/usr/bin/telnet`，方式 B 无需降级 |
| 5 | 容器名与 IP | ✅ 名字带 IP（如 `as2r-s3-10.2.0.13`），s3 确为 `.13`；抓包命令可直接用 |
| 6 | 前置检查 | ✅ `demo_m1` / `demo_orbit` / `f1_inject` 都会在容器不足时自动拉起并等待 |

**加速轨道演示**（可选）：把 `build_network.py` 里 `ORBITS` 的 `period_s` 从 180 改成 90，
重建约 12 秒，切换间隔从约 60 s 缩短到约 30 s。现场讲得慢建议保持 180。

**数字口径**：`demo_orbit.sh` 的"本次切换次数"只统计本次运行（`docker logs --since`），
不会把历史切换算进来。

## M1 验收：F1 四种注入的回滚路径

一键验收：`PYTHON=<venv>/bin/python sh accept_m1.sh`（正常 5 次切换 + 下面四种注入，
bad-sig 会自动重建并在跑完后还原）。

四种注入覆盖**两类**回滚路径，差别在于 `DRAIN_NOTICE` 有没有发出去：

| 注入 | 触发位置 | NOTICE 已发？ | 回滚路径 | 检查项 | 结果 |
|---|---|---|---|---|---|
| `bad-sig` | S_new 密钥漂移（`--inject-bad-sig-on s2`，构建期） | 是 | `PREPARED(ok=false)` → GS 发 CANCEL → S_cur `DRAINING→SERVING` | 14 | 通过 |
| `bad-addr` | UT 发错误 `ut_access_address`（plan 文件 `s2:badaddr`） | 是 | 同上；UT 另有 2 s `prepare_timeout` 兜底 | 12 | 通过 |
| `probe-drop` | S_new 出向 ICMP DROP（运行时 iptables） | 是 | S_new 自删交付路由 → CANCEL → S_cur 回 SERVING | 12 | 通过 |
| `bad-session` | UT 发无效会话（`s2:badsession`） | **否** | GS 在发 NOTICE 前拒绝；S_cur **从未** `DRAINING` | 10 | 通过 |

每种都验同样的六件事：UT 无 `switched`、GS 无 `committed`、S_cur 的 `DRAINING→SERVING`
（或从未进入 DRAINING）、S_new 已清理、业务仍在 S_cur、GS 标签仍指向 S_cur。

### 明确推迟到 M2 的失败路径

| 编号 | 场景 | 现状 | 为什么不在 M1 做 |
|---|---|---|---|
| F3 | `COMPLETE` 丢失 | **单测已覆盖**：没有 COMPLETE 也会在 T 提交、换标签 | 它是记录消息，不影响任何状态机；网络注入的收益低于成本 |
| F5 | `DRAIN_NOTICE` 丢失 | 有兜底：GS 重发 3 次、S_cur 空闲 TTL、S_cur 撤销前流量自检 | 需要选择性丢 UDP；单 UT 场景下流量自检几乎总能兜住，测不出真实差异 |
| F6 | `DRAIN_CANCEL` 丢失 | 同上；`drain_kept_traffic_present` 会在有流量时保留交付 | 探针持续发包时，流量自检会把它误判成"标签没切走"；要测它必须先造出静默期 |

M2 的验证前提：能把"丢哪一条消息"做成可控注入，并且能关掉探针制造静默期。

## 已知限制（M1）

| 限制 | 影响 | 说明 |
|---|---|---|
| 卫星的"已取消 handover"列表**只在内存** | 进程重启后丢失；一条迟到的 DRAIN_NOTICE 可能被接受并触发排空 | M1 接受这个风险，启动日志会打印 `cancelled_list=in-memory`；若不可接受，改 `/tmp/drain_cancelled.json` 持久化即可 |
| **单 UT 假设** | 流量自检用接口计数器（`rx_bytes` 差值），多 UT 时会把别人的流量算进来 | M1 每个接入网只有一个 UT，计数器即精确值；多 UT 需按源地址计数（iptables 计数器），复杂度上升 |
| 双路探测**同步执行** | PREPARE 处理期间收包循环暂停（最多约 2 s） | M1 只有一个切换在途、T 至少 3 s 之后，可接受；多 UT 要改成定时器驱动的异步探测 |
| `REBINDING` 只是状态占位 | 链路失效后不会自动重注册 | 完整流程属 M3 |

## 与 UT 设计文档的对应

| 设计文档 | 本示例 |
|---|---|
| `ServiceAssignmentProvider` | 当前写死为 s1，切换由 `handover_cli.py` 驱动（人工代替 P&C） |
| `RouteProvider.mpls_path()` | `skyseed.ut.mpls.LabelPlan` + `handover.gs_commands()` |
| `encap/mpls.py` | `skyseed.ut.build._configure_satellite/_configure_gs` |
| Runner 在 T 时刻执行 | `demo.sh` 用 sleep 定时执行两条命令 |

本阶段是"静态编排"：路径和标签由构建脚本算好，切换由外部脚本触发。接入协议（注册/租约/
PREPARE-PREPARED）尚未实现，属于设计的 M1/M2 阶段。
