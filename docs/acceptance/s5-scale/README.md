# S5 · 20 UT 阶段交付说明（对外）

日期：2026-12-16  
对应代码：分支 `feature/ut`；**基准提交 `33ef707`**（Tag `v9.4-s5-20ut-reallabel`）。Tag 不推送到远端，读远端时以该提交号为准；当前 HEAD 在其后有 P5-1/V13-V14 的功能提交（见 `PHASE1.md` §24）。  
配套内部文档：`PHASE1.md`（设计记录/验收细节）、`INVENTORY.md`（成果清单）

---

## 1. 复现步骤

**前置条件**

- WSL2 Ubuntu + Docker Desktop；Python 3.12（venv：`/home/chenhaochang/skyseed-project/skyseed/.venv-s4/bin/python`）
- **宿主必须装 `nftables`**（当前执行器经 `chroot /host` 使用宿主的 `/usr/sbin/nft`，v1.0.9；节点镜像内没有 nft）
- 镜像：`skyseed-ut:latest`、`skyseed-echo:latest`（`emu.py` 会构建/复用节点镜像）
- 运行前清理：`docker ps -aq | xargs -r docker rm -f`、`docker network prune -f`（残留网络会导致 compose 网络池冲突）

**命令**（在仓库的 `examples/s4_handover` 目录下；`REPO` 为 worktree 路径）

```sh
export PYTHONPATH=$REPO:$REPO/src:$REPO/examples/s4_handover
export SKYSEED_OUTPUT=<输出目录>              # 例如 /home/chenhaochang/s5out-32zero
export SKYSEED_ADDRESS_MODE=slash32
export SKYSEED_ADDRESS_POOL=198.19.0.0/16
export SKYSEED_UT_ZERO_INJECT=1
export SKYSEED_UT_IMAGE=skyseed-ut:latest
export SKYSEED_ECHO_IMAGE=skyseed-echo:latest
export SKYSEED_ZONE_SCHEDULE_REPLAY=1
export SKYSEED_AGENTS=1 SKYSEED_PROJECT=<compose 项目名>

$PY examples/s4_handover/scene.py      # 生成场景（20 UT + 32 GS + 卫星）
$PY examples/s4_handover/emu.py        # 生成部署与镜像
$PY examples/s4_handover/simu.py       # 生成计划 + agent 配置（manifest）
$PY examples/s4_handover/run_multi.py  # 运行 20 UT（约 13–14 分钟）
```

**实时地图**（可选，另开终端，保持同样环境变量）

```sh
$PY examples/s4_handover/map_live.py   # 打开 http://localhost:8080/pro/map
```

观测输出位于 `$SKYSEED_OUTPUT/runs/run-*/observations/metrics-multi.json`，逐 UT 的 `tcp-echo.log`、`ut-agent.log` 在 `runs/run-*/utN/`。

---

## 2. 验收口径

- **echoes/duration（速率）**，不是 `total_echoes`；`total_echoes` 只能在等长观测窗口之间比较
- **max_consecutive_timeouts**：**切换窗口（首个 echo 之后）= 0**；整体口径（含启动等待）= 68（见下）
- **reconnects**（当前基线 = 0）
- `all_registered` / `all_attached`（20/20）
- 启动期 timeout（首个 echo 之前）= 731：echo client 在首条计划/前缀注入生效前就已启动，属于等待路径的启动开销；不算切换指标

口径说明：echo 统计从 `tcp-echo.log` 全量日志读取；`startup = 首个 echo 之前`，`切换窗口 = 首个 echo 之后`。v9.3 与 v9.4 必须用同一口径比较。
- v9.3（静态 mesh）全量日志：`total_echoes=133222`、timeout=14（全部启动期）、reconnect=0、切换窗口 timeout=0、整体 max_consecutive=1；
- v9.4（真实标签面）全量日志：`total_echoes=118537`、timeout=731（全部启动期）、reconnect=0、切换窗口 timeout=0、整体 max_consecutive=68；
- 两者有效速率 10.03/s → 10.00/s（−0.3%）；echoes 总量低约 11%，来自启动等待增加（731×2 s≈1462 s，有效区间 13280→11854 s），不是稳态退化。
- `metrics-multi.json` 是收尾前快照：v9.3=132575、v9.4=117887。对外基准以全量日志为准并注明快照值；不要混用两种口径。

---

## 3. 基准数据

**`v9.4-s5-20ut-reallabel`**（当前基准，提交 `33ef707`）：20 UT、**无静态 mesh、无 perturbation**；`total_echoes=118537`（全量日志；`metrics-multi.json` 快照 117887）、`reconnects=0`、切换窗口 `max_consecutive_timeouts=0`（整体 68 全为启动等待）、有效速率 10.00/s、`all_registered/all_attached=True`。运行：`run-20261216-171053`。

历史对照：
- v9.3（静态 mesh 旁路，不代表真实数据面）：`total_echoes=132575`（metrics；全量日志 133222）、reconnect=0、整体 max_consecutive=1、速率 10.03/s；
- v9.2（真同步 20 UT，旧地址+旧 NAT）128126；
- v9.1（错相）与 v9.0（10 UT）见 `PHASE1.md` §16.1 / §16.3。

---

## 4. 已知限制 / 前提

- **宿主必须安装 nftables**：NAT 的 `nft` 来自宿主（`chroot /host` 路径），不是节点镜像；节点镜像本身没有 nft。
- **地址分配**：每 UT 一个 `/24` 分配池 + `/32` 主机路由/推送 + nft 单条 masquerade；`/24` 分配池是过渡约束（全局 `/32` 池暂停，见 §17）。
- **conntrack**："换星不碰 conntrack" 是**强间接证据**（采样窗口内没有跨到切换瞬间）；多 UT 共享出口靠源端口区分是直接证据。
- **50 UT 试跑**：在 28/50 处停滞，根因未查清；当前保守设定 **20 UT 验证上限**。
- **v9.3 及之前的基准是静态 mesh 旁路数据，不代表真实数据面**；v9.4 起移除静态 mesh，数据走真实标签面（无 perturbation）。
- **启动期 timeout**：v9.4 的 731 个 timeout 全部发生在首个 echo 之前（等待首条计划/标签面生效），不是切换丢包；切换窗口 timeout=0。可选优化是等首条 route 生效后再启动 echo client。
- **千级阻塞**（bpf.plan / 串行启动 / 多 GS 候选）仅文档化、待评估（§16.4）。
- **run.py（legacy S4 单 UT demo）**：移除 mesh 的代码改动已提交，但未重跑验证（本轮验证均走 `run_multi.py`）。
- **P5-1 UT 侧运行时代码**：已重建 `skyseed-ut:latest`，`run-20261216-194716` 的 `ut-agent.log` 已出现 `candidates_received`（3 个候选）；4 候选（anchor 不在 top3）的逻辑支持但未实测。
- **V13/V14**：目前是数据层（目的前缀 → 可达 GS + 每 GS 延迟、单/多宿主标注）与校验，序表生成（`agents/destination-orderings.json`，见 `PHASE1.md` §25）；多个运行时 echo server 与同前缀多 GS 数据面尚未接线。
- **v9.4 当前仍是单 anchor 归属**：候选集扩到 3/4 个 GS、注册 OFFER 的 candidates 由后续 P5-1 落地；per-目的选 GS 属于 P5 后续。
- 观测窗口与 echo 时长：`total_echoes` 受窗口影响，对比必须归一化。

---

## 5. 暂停项清单（未完成，不在本次交付范围）

| 项 | 状态 |
|---|---|
| 全局 `/32` 租约池 | 暂停（规划层 zone 规则 × per-UT `/32` push 冲突，§17） |
| P5（多 GS / per-flow） | P5-0 前置完成；**P5-1 候选解锁 + 注册 OFFER candidates 完成（§24）；UT 侧 candidates_received 运行时闭环、序表生成完成（§25）**；per-目的数据面待做 |
| V13/V14 多目的/多宿主 | 静态目的表 + 延迟配置 + 校验完成（§24）；运行时多宿主未接线 |
| P2 邻居表 | 暂缓（触发条件见 §4） |
| 容器化执行环境 | 仅检查与影响面分析（§19/§21），未改代码 |
| 千级阻塞评估 | 仅文档化（§16.4） |

---

## 6. Tag 对应

| Tag | commit | 说明 |
|---|---|---|
| `v9.0-s5-10ut` | `cd5aaee` | 10 UT 零 reconnect |
| `v9.1-s5-20ut` | `84006ff` | 错相 20 UT |
| `v9.2-s5-20ut-sync` | `b591181` | 真同步 20 UT（旧地址 + 旧 NAT）——历史对照 |
| `v9.3-s5-20ut-slash32` | `1bcdb74` | `/32` 地址 + 动态租约 + nft 单条 masquerade；**静态 mesh 旁路，不代表真实数据面** |
| `v9.4-s5-20ut-reallabel` | `33ef707` | **当前基准**：真实标签面、无静态 mesh、无 perturbation；20 UT 118537 echoes / 0 reconnect / 切换期 timeout 0 |

> Tag 不推送到远端；远端 `feature/ut` 上这些提交都在历史里，按上表 commit 号查找即可。

---

## 附：内部文档

- `PHASE1.md` §1–§22：设计记录、P1/P3 验收、根因分析、检查报告、暂停项细节。
- `INVENTORY.md`：相对 `main` / `origin/development` 的成果清单。
- `S5-HANDOFF.md`：内部交接（新会话入口）。
