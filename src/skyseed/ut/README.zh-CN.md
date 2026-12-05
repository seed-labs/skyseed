# UT 接入（M1）

一个用户终端在服务卫星不断切换的情况下保持业务地址不变。一次切换只有两处变化：
UT 的默认路由，以及锚定 GS 为这个终端 `/32` 压的标签——其余都不动。

这个包负责接入模型、标签计划，以及驱动切换协议的三个容器内 agent。它不是通用的
移动性层：接缝① 决定"用哪颗星"，这个包决定"网络怎么跟着变"。

## 模块

| 模块 | 职责 |
|---|---|
| `config.py` | 场景数据：UT、接入链路、骨干、地面侧、锚点与 NAT 设置。纯数据，不导入 SEED。 |
| `mpls.py` | 标签计划：每颗星一个下行标签，全局共用一个上行标签。 |
| `handover.py` | 一次切换由哪些命令组成，按节点角色组织。 |
| `build.py` | 把场景变成 SEED 仿真网络。**唯一**导入 SEED 的模块。 |
| `configs.py` | 各节点 agent 配置、一个共享 HMAC 密钥、带冲突检查的标签索引。 |
| `geometry.py`、`assignment.py` | 接缝①：按仰角与迟滞决定当前服务星。 |
| `routing.py` | agent 使用的静态 GZ/MPLS 选路。 |
| `protocol.py`、`transport.py`、`signing.py`、`logfmt.py` | 消息格式、重传传输、许可签名、统一日志格式。 |
| `agents/` | `ut_client.py`、`sat_agent.py`、`gs_service.py`——M1 状态机。 |

## 契约

- **容器内用扁平导入。** 包目录被挂载到 `/opt/skyseed-ut`，启动时设
  `PYTHONPATH=/opt/skyseed-ut`，所以 agent 里写 `import protocol` 而不是
  `skyseed.ut.protocol`。相对导入能通过单元测试，却会让 agent 在容器启动时死掉；
  `tests/ut/test_flat_imports.py` 按容器的导入方式逐个验证，专门堵这个缺口。
- **单一锚定 GS**（`Scenario.stable_ground_link`，默认开启）。切换只改标签、
  不改锚点：地面侧永远不需要重新学习一个 Zone 在哪里。
- **集中式 NAT**（`Scenario.nat_source`）。UT 业务地址刻意在地面侧不可路由，
  由锚定 GS 把该前缀在出口方向做源地址转换；服务器因此只看到 GS 的公网地址，
  增加终端不需要改任何地面路由。业务地址落在转换前缀之外时 `Scenario` 直接报错——
  否则第一个回包就会丢失，而现象离真正原因很远。
- **标签在 GS 本地有意义。** 下行标签每颗星必须唯一；上行标签刻意共用。
  `configs.label_index` 同时检查这两件事。
- **配置里不出现绝对时刻。** `activate_at` 由 GS 在每次切换时决定，并随签名许可下发。
- **许可必须签名**，HMAC-SHA256 覆盖 `handover + service_address + activate_at`。
  验签失败的卫星拒绝准备；M1 不接受无签名许可。

## 检查

- `tests/ut`——场景、标签、协议、传输、签名与三个 agent 的单元测试。
- `examples/ut_telnet`——可运行的单 UT 演示，含实测切换数据与 F1 回滚注入。
