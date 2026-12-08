# 可视化客户端接入

[English](README.md) · [Gen1 双壳示例](../../examples/gen1_multishell/README.zh-CN.md) · [更新记录](../../CHANGELOG.md)

在实验主机运行示例的 `python run.py`。看到 InternetMap2 地址后，可打开 `http://localhost:8080/pro/map` 对照内置客户端，或从自己的客户端连接 `ws://localhost:8080/api/v1/skyseed/stream`。远程运行时，用 VS Code 转发实验主机的 8080 端口，地址中的端口取本地转发值。

## 布局从哪里读

`emu.py` 生成的 `output/seed/deployment/docker-compose.yml` 中，每个卫星或 GS 服务的 `labels` 已包含布局数据。下表字段名均省略前缀 `org.seedsecuritylabs.seedemu.meta.skyseed.`。值都是字符串。实时快照在 `state.nodes[id].labels` 提供运行容器的同名标签。`display_name` 给出 Scene 的人类可读名称；自定义 SEED 显示名仍可从原有的 `org.seedsecuritylabs.seedemu.meta.displayname` 读取。

| 对象 | 字段 | 用法 |
|---|---|---|
| 节点 | `scene_id`, `scene_kind`, `display_name` | 用 ID 关联两端、详情和抓包。类型为 `satellite`、`ground_station`，示例运行时额外创建的终端为 `ut` |
| 有轨道归属的卫星 | `constellation_id`, `shell_id`, `orbit_id`, `orbit_slot` | 依次分组，槽位从 1 开始，按数值排序。例子中的星座为 `Starlink-Gen1` |
| GS | `country_code`, `country_or_territory`, `group_id`, `latitude_deg`, `longitude_deg`, `elevation_m` | 优先按国家或地区分组。自定义 Scene 可能缺少国家或分组；经纬度为度、站高为米 |

UT 在部署以后由示例启动，在实时快照里出现。Scene 文件 `output/scene/scene.scene` 可用于离线读取轨道和分组，运行中的容器 ID 单独取 `nodes[id].container`。快照中的画布坐标 `x/y` 供内置地图使用。

## 一条连接上的消息

首帧为 `{type:"snapshot", version:1, run_id, seq, state}`。用 `state.nodes`（按 Scene ID 索引）、`links`（数组）、`zones`（按 ID 索引）建立当前视图。每条链路有不透明的 `id` 和两个 `ends`，每一端给出 `node, name, mac, addresses, up, parameters`。这里的 `node` 是 Scene ID，`name` 是接口名。

随后接收 `{type:"events", run_id, events:[...]}`。服务按收到的执行回执记录增删；同一次发送可以包含多条事件，顺序连贯，客户端可以自行安排重绘。准备期间的建链同样使用增量，晚加入的客户端直接从当时的快照开始。每条事件有 `seq`（本次运行的发布序号）、`cycle`（1 起）、`sim_time_ms`（轮内时钟，毫秒）、`observed_at`（UTC ISO 时间）。数据包时间来自采集，链路时间来自执行回执。异步采集可能晚到，时戳和发布序号各有用途。断线重连用新快照整体替换本地拓扑，从新 `seq` 续收；离线期间的抓包没有历史补发。

| 事件类型 | 内容 |
|---|---|
| `link.add`, `link.update` | `link_id, link`，按 ID 写入完整链路，包括双端参数 |
| `link.remove` | `link_id`，删掉对应边 |
| `zone.update` | `zone_id, serving`，用数组替换该 Zone 的服务星列表 |
| `ut.attachment` | `node_id, serving`，终端当前接入的卫星 ID，断开时为 null |
| `phase` | `phase`，Runner 当前阶段 |
| `packet` | `node_id, interface, link_id, text`，实际采集的一行 tcpdump 摘要。无法确定的接口或边为 null |

另有约每秒一次的 `{type:"clock",run_id,clock}`，含 `phase, seconds, elapsed, cycle, service` 和实验提供的可选资源采样。链路更新与这个显示时钟独立。Zone 和运行控制都可由客户端自行决定是否展示。

## 查询、抓包和最小客户端

下面的代码可直接粘贴到内置地图页面的浏览器控制台。它打开一个独立订阅，请求一颗卫星的详情，然后打印该运行的变化：

```js
const url = new URL('/api/v1/skyseed/stream', location.href);
url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
const stream = new WebSocket(url);
stream.onmessage = ({data}) => {
  const frame = JSON.parse(data);
  if (frame.type === 'snapshot') {
    const id = Object.keys(frame.state.nodes).find(id => frame.state.nodes[id].role === 'Satellite');
    stream.send(JSON.stringify({type:'node.get', request_id:'sat-1', node_id:id}));
  } else if (frame.type === 'events') {
    for (const e of frame.events) console.log(e.seq, e.type, e.link_id ?? e.zone_id);
  } else if (frame.request_id) {
    console.log(frame);
  }
};
```

- 节点详情按点击查询。`node.details` 用相同的 `request_id` 回复，包含 `node_id, container_state, interfaces` 和可选的 `position_m, position_time`（最近一次 ECEF 米制位置采样及其 UTC 时刻）。实际接口含 `name, index, mac, up, addresses`。关联 GS、负责的 Zone、链路对端分别从快照和增量取得。Zone 的服务关系来自已采用的本地交付规则；全网 BPF 转发表不在此消息中。一次性 HTTP 查询亦可用 `GET /api/v1/skyseed/node/{编码后的节点ID}`。
- 发送 `{"type":"capture.set","request_id":"cap-1","filter":"not ip6"}`；返回 `capture.status`（`currentFilter, nodes`）。从 UT 向其关联 GS 发 ping 后，按 `packet.link_id` 高亮路径。过滤器为本次地图共享，结束时发同一请求并把 `filter` 设为 `""`。单机从运行节点的 tcpdump 读取，多机从客机采集。该接口提供包摘要。
- 请求失败返回 `{type:"error",request_id,message}`。桌面浏览器的 HTTPS 页面应通过同源 WSS 代理接入。内置客户端与外部客户端使用同一实时接口；原有 HTTP 拓扑与 SEED 终端入口仍可使用。

[消息服务实现](../../tools/internet_map/app/backend/live-stream.js) · [内置客户端](../../tools/internet_map/app/frontend/src/skyseed.mjs)
