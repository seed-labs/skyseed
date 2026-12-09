# S5 单 UT 零重连验收（v8.0）

## 结论

**Reconnects = 0。**

`run-20261209-154515`，单 UT、600 s 计划、25° 仰角、原生 WSL ext4：

| 指标 | ut1 |
|---|---|
| UT IP | 192.0.2.10 |
| Anchor GS | starlink-gateway-299ae9f9410c |
| Echo | **8,446** |
| Timeout | **1** |
| 最大连续 timeout | **1** |
| **Reconnects** | **0** |
| Attachments | 23 |
| 墙钟 | 843 s |

服务器侧只看到 `10.150.13.254`，没有 UT 的 `192.0.2.10`。

## 架构：T 时刻 19 秒空窗的消除

改造前，`attachment.jsonl` 在换星时刻出现：

```text
T       node=null          # route batch 先撤掉旧 serving
T+19s   node=new-satellite # 下一批 route 才带回新 serving
```

UT 被 detach，旧 TCP 连接必须重建，所以单 UT 仍有 6 次重连。

本轮改成真正的 Make-Before-Break：

1. **`adopted_service` 防置空**
   - 新的 serving 出现时立即采用；
   - 旧 serving 还在 active 中时继续使用旧值；
   - 旧 serving 被撤、新的尚未到时，保留旧 serving，不返回 `None`。
   - 最终运行中 `node:null` 次数为 **0**。

2. **附件层 MBB**
   - 新卫星 access veth 先创建、配地址、邻居和路由；
   - 旧默认路由继续承载；
   - T 时刻只做一次 `ip route replace` 切到新 veth；
   - 旧 veth 延迟 1 s 退休，GS 回程 watcher 有时间更新。

3. **5 秒防误杀**
   - 如果状态机仍意外返回 null，不立即 detach；
   - 记录 `WAITING_RECONNECT`，启动 5 s timer；
   - 5 s 后仍为 null 才断开。
   - 本次实测未触发 detach。

4. **Conntrack 保持**
   - Anchor GS 上 `nf_conntrack_tcp_timeout_established=86400`；
   - NAT 规则在切换中不删除，SNAT 映射沿用同一 anchor。

## 与计划层拆分的关系

实际空窗来自 **route batch 在 T 时刻先撤掉旧 serving，新的 serving 在后续 batch 才出现**，不是 MPLS 标签没提前下发。因此本轮优先修状态机与附件层，不在 `simu.py/routing.py` 中强插 T−2/T/T+grace 三组独立计划；单 UT 实测已从 6 次重连降到 0。

## 复现

```bash
cd /home/chenhaochang/skyseed-project/skyseed
SKYSEED_OUTPUT=/home/chenhaochang/s5out-multi \
SKYSEED_PROJECT=s5single2 SKYSEED_AGENTS=1 SKYSEED_ONLY_UT=ut1 \
.venv-s4/bin/python examples/s4_handover/run_multi.py
```

原始指标：`metrics-single-ut.json`；运行日志：
`/home/chenhaochang/s5out-multi/runs/run-20261209-154515/`。
