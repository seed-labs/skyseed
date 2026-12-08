# 更新记录

面向使用 SkySEED 开发 UT、扰动模型和可视化的同学。后续影响用法、模型或数据接口的更新也记在这里。

## 2026-12-08 · Gen1 示例与实时可视化

- **可视化**。重新生成的 Compose 在卫星标签里给出星座、壳层、轨道和槽位，在 GS 标签里给出国家或地区和坐标。内置 InternetMap2 与外部客户端共用实时 WebSocket，支持初始快照、带时间戳的链路增删与更新、UT 接入、抓包以及按节点查询。示例星座 ID 从 `Starlink` 改为 `Starlink-Gen1`，S4 的卫星和站点 ID 沿用原值。原 S4 地图也显示 `Starlink-Gen1 / S4 / 轨道`。[数据结构及接入示例](docs/visualization/README.zh-CN.md)
- **示例选择**。UT 和扰动开发可继续用 `examples/s4_handover`（348 星、32 GS、杭州 UT）。新例 `examples/gen1_multishell`（S4 + S5，共 520 星、205 GS、同一 UT）复用同一套运行代码，适合做布局和联调。两例分别保存输出，单机运行时一次开一个。[双壳运行说明](examples/gen1_multishell/README.zh-CN.md)
- **默认地面最低仰角从 5° 调到 25°**。FCC 21-48 对 Gen1 用户终端和网关给出的最低工作仰角为 25°，另列极区网关可低至 5°。SkySEED 以 25° 统一筛选 GS 候选链路和 Zone 中心的服务星。贴近地平线的星被筛掉，同一颗星能服务的范围和时长会缩小。地面站与卫星、UT 与服务星、到达某个 GS 的路径都可能变化。自定义代码若向候选或服务模型构造器传过 `min_ground_elevation_deg` 或 `min_elevation_deg`，升级时去掉该参数；仰角现在直接由默认模型定义。[FCC 21-48，第 2 段脚注 3](https://fcc.report/IBFS/SAT-MOD-20200417-00037/6601582.pdf#page=2)
- **S4 的十分钟**。原时间窗在新模型下杭州 Zone 全程无服务星。示例保留杭州位置、32 个 GS、5 秒计划间隔和轨道历元，将演示开始移至 2015-01-01 00:44:30 UTC。新计划中杭州先后使用 7 颗服务星。更换壳层、移动 UT 或自行选择时间窗后，请用自己的计划查看覆盖和换星时间。[S4 说明](examples/s4_handover/README.zh-CN.md)
- **UT 与扰动的影响**。公共示例沿用现有 UT 接入和 `link.set_perturbation_hook(...)` 入口。示例区域扰动从首份计划开始计时，仍在每轮 180–240 秒屏蔽区域内实际存在的 GS 链路，结束时恢复当时基础计划中的链路。自定义模型如依赖旧绝对 UTC、某颗卫星、特定接口或旧换星时刻，需对照新计划核对。保留自己的 S5、UT 轨迹和扰动实现；先在独立输出中重新生成，核对 `output/build.json`、`output/observations/handover-times.md` 和基础/执行 LinkPlan。已有运行记录可用原版本和配套产物复查。
- **共用执行栈**。规划器按发生变化的路由更新节点；默认每站星地连接上限由 4 提至 12，实际条数受可见性、容量和分配限制。多壳场景支持跨壳链路与 GS 分配。编译与 Runner 支持按节点准备及采用 BPF 转发表、批量端点配置和分区部署所需的通用操作。单机例子继续使用原命令。Python 与 SEED 依赖声明沿用原版本；升级后请保留需要的旧输出，从 `scene.py → emu.py → simu.py → run.py` 重建一次。首跑需能取得构建地图的基础镜像和既有 etcd 镜像。[执行说明](src/skyseed/runner/README.zh-CN.md)
