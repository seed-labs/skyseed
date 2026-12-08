# 运行地图

[English](README.md) · [S4 操作手册](../../examples/s4_handover/MANUAL.zh-CN.md) · [可视化前端的数据来源](../../docs/visualization/README.zh-CN.md)

运行实验时打开 [InternetMap2](http://localhost:8080/pro/map)。单击节点查看接口和对端，双击进入容器。Filter、Log 和手动录制沿用 SEED 的操作。选中 GS 或卫星可关注相关 Zone，换星时服务线随 Runner 的采用回执更新。

六壳双 VM 实验的首次部署会停在已准备好的第一拍。在状态区点击 **开始**（终端命令 `start`），两台 VM 从同一时刻计时。驻留实验结束后可以继续操作。**重跑一轮**会准备首拍并运行一个完整周期。**回到初始状态**会恢复同轨骨干并停下等待。

每个星座下按壳层放置轨道环。地面站按 Scene 中的国家或地区排列，缺少该信息时使用站点组。双壳 Gen1 示例直接读取带日期的 205 站资料。地图右下角显示带采样时间的整机、卫星与 GS、Runner helper 的 CPU 和内存。节点用量取自容器 cgroup，每个 CPU 核代表采样期间占满一个逻辑 CPU。

显式逐轮开钟的重放传入 `clock_per_cycle=True` 和轨迹周期。地图在回退期间显示 preparing 和第 0 秒，收到开钟回执后开始走时，排空后停在计划末秒。轮内事件复用首轮索引，末态到起点的差分单独索引一次。

全图 Filter 输入 `all` 并点击 Submit，会以 `not ip6` 抓包，让 IPv4、ARP 和 MPLS 流量在地图上高亮。也可直接输入 tcpdump 过滤式，例如 `ip6`。清空并提交可停止抓包。

## 接入实验

```python
from skyseed import Runner
from tools.internet_map import InternetMap, ensure_image

ensure_image()
with deployment, Runner(iter(plans), deployment, output=run_dir, store=store) as runner:
    with InternetMap(scene, deployment, plans, run_dir, store=store):
        runner.run()
```

`plans` 是按 Runner 顺序保存、可重复迭代的有限物理计划。部署和 Runner 准备好后进入地图上下文，退出时释放地图容器。默认端口是 8080，可用 `port` 修改。实验提供自己的 Store 时地图订阅同一命名空间的 etcd 回执。省略 `store` 时地图增量读取同一 Runner 的 `execution.jsonl`。

| 显示内容 | 数据来源 |
|---|---|
| 卫星环、GS、固定位置 | Scene 的节点和轨道分组 |
| 图上的节点与终端 | 启动时用 Scene ID 匹配本次部署的 Docker 容器，包括未进入计划的 GS |
| 链路、接口名、地址、方向参数 | 成功执行的链路回执及其对应的编译目标和指令 |
| 容器详情 | 选中节点时读取该容器状态及接口。已打开详情的节点发生建链或断链时刷新 |
| 当前负责卫星 | 可选的 GZ 关联资料及该卫星已采用的本地交付规则 |
| 卫星空间位置 | 可选 `positions` 文件中轮内时刻之前最近的 ECEF 采样 |
| 抓包 | 单机通过容器内 tcpdump 采集，多机通过客机内 libpcap 采集。Log 可保存手动录制的 JSONL |

规划时用 `zone_associations(scene, routing_model)` 取得可保存的关联表。它识别默认 GZ 路由模型及其子类，其他模型返回空表。运行时通过 `zones=associations` 传入。普通卫星和 GS 地图可以省略 Zone、UT 和位置采样。S4 另外传入示例自己的 [UT 接入显示](../../examples/s4_handover/experiment/ut/map.py)。循环运行的示例提供首轮及一轮含跨界操作的计划索引和周期秒数。

## 源码与构建

- `layout.py` 生成固定区域。`runtime.py` 连接部署和编译信息，管理地图容器。
- `app/backend/receipts.js` 读取 Runner 回执。`state.js` 将回执应用于拓扑并提供增量更新。`skyseed.js` 提供页面的状态及节点详情接口。
- `app/frontend/src/skyseed.mjs` 控制图、节点详情和 Zone 选择。`capture.mjs` 关联抓包、接口和连线。
- `app/` 包含基于 [SEED InternetMap2](https://github.com/seed-labs/seed-emulator/tree/80433bf813c8f9be23d4d9c7c9f7c914b5132da9/tools/InternetMap2) 的适配源码和[上游许可证](app/LICENSE.txt)。`build_image()` 从此目录在本机构建 `skyseed-internet-map`。更新地图代码后在 S4 目录执行 `python map.py`，更换 Scene 或计划复用同一镜像。

地图运行在 Linux 主机网络上，HTTP 仅监听回环地址。容器通过 Docker socket 提供终端、节点详情和抓包，通过只读挂载读取本轮资料。浏览器连接时取得全量快照，随后通过 WebSocket 接收有序增量。手动在容器中调整接口时，可重新点开该节点查看内核接口。

驻留会话支持在地图和终端提交手动控制请求。按钮将请求交给同一会话，当前计划排空后按顺序执行。一轮结束时停在该轮末态。回到同轨骨干态会保留各轨道面的前后向链路，移除星地和横向接口及业务路由，等待下次手动运行。地图仅对该轮请求收件目录有写权限。

多机部署可从每台 worker 收集清单。地图后端按完整容器 ID 选择对应的
Docker Unix socket 打开终端和检查接口。全图 Filter 在每台 VM 启动一个采集进程，为本次部署的各个网络命名空间安装同一个 libpcap 过滤式。每台 VM 共用一个 tcpdump 解码器和一条 SSH 数据流。显示“抓包已就绪”后即可发流量。录制保留逐包观察，同一 24 毫秒窗口内的链路闪烁合并绘制。清空 Filter 并提交会释放采集资源。例子的回执合并器将两台客机的
单调时钟对齐到控制机，合并跨机链路的执行确认。

[可视化接口](../../docs/visualization/README.zh-CN.md)包含 Compose 标签、实时 WebSocket 事件和按需查询说明。
