# Starlink Gen1 双壳可视化示例

[English](README.md) · [可视化接入](../../docs/visualization/README.zh-CN.md) · [更新记录](../../CHANGELOG.md)

同一星座 `Starlink-Gen1` 下有完整的 S4（348 星）和 S5（172 星），另有 [205 个地面站](../../data/starlink/gateway-capacity/scale-sites-2026-11-30.json)、732 个逻辑 Zone 和一个杭州 UT。内置地图按星座、壳层、轨道面排卫星，按国家或地区排 GS。运行时有 726 个可视节点，另有 Runner 和地图等辅助容器。

完成[开发环境安装](../../README.zh-CN.md)后，在本示例目录执行：

```bash
python scene.py
python emu.py
python simu.py
python run.py
```

前三步生成本目录的 Scene、SEED 部署和十分钟计划。想先离线看，可在 `simu.py` 后执行 `python view.py`。看到 InternetMap2 地址后，打开 `http://localhost:8080/pro/map`；远程运行时可用 VS Code 转发 8080 端口。点卫星看所属轨道和槽位，点 UT 看关联 GS 地址，双击 UT 进入终端。地图 Filter 可输入 `not ip6` 并提交，再向选定 GS 发 ping 观察路径。Ctrl+C 从运行终端收尾。

本例的 Python 脚本从同一仓库的 [S4 示例](../s4_handover/README.zh-CN.md) 导入共用实现，结果写入本例的 `output/`。在同一 Docker 主机上先结束一个例子再运行另一个。静态布局开发只需完成 `emu.py`，即可读取 Compose labels。十分钟运行窗和区域扰动说明见[更新记录](../../CHANGELOG.md)。
