"""Generate fixed display regions from the Scene hierarchy."""
from collections import defaultdict
import math


def display_nodes(scene):
    nodes, fleet = {}, {}
    headings = []
    for satellite in scene.get_satellites():
        orbit = satellite.orbit
        constellation, shell, plane = (
            (orbit.shell.constellation.group_id, orbit.shell.group_id, orbit.group_id)
            if orbit else ("Ungrouped", "Ungrouped", "Ungrouped")
        )
        fleet.setdefault(constellation, {}).setdefault(shell, {}).setdefault(plane, []).append(satellite)

    right, bottom = 0, 0
    for constellation, shells in fleet.items():
        start_y = bottom + 500
        blocks = []
        for shell, planes in shells.items():
            radius = max(180, max(map(len, planes.values())) * 44 / (2 * math.pi))
            pitch = 2 * radius + 180
            columns = math.ceil(math.sqrt(len(planes)))
            rows = math.ceil(len(planes) / columns)
            width = columns * pitch
            height = rows * pitch + 670
            blocks.append((shell, planes, radius, pitch, columns, width, height))
        shelf_width = max(max(block[5] for block in blocks),
                          math.sqrt(sum(block[5] * block[6] for block in blocks) * 1.6))
        shell_x, shelf_y, shelf_height, constellation_width = 0, start_y, 0, 0
        for shell, planes, radius, pitch, columns, width, height in blocks:
            if shell_x and shell_x + width > shelf_width:
                shell_x, shelf_y, shelf_height = 0, shelf_y + shelf_height + 420, 0
            heading_y = shelf_y + 400
            headings.append(dict(name=shell, x=shell_x + width / 2, y=heading_y, size=76,
                                 tier="shell", bounds=[shell_x, shelf_y, width, height]))
            for plane_index, (plane, satellites) in enumerate(planes.items()):
                cx = shell_x + (plane_index % columns + .5) * pitch
                cy = heading_y + (plane_index // columns + .5) * pitch + 200
                for index, satellite in enumerate(satellites):
                    angle = math.tau * index / len(satellites)
                    nodes[satellite.node_id] = {
                        "name": satellite.name, "role": "Satellite", "group": plane,
                        "membership": f"{constellation} / {shell} / {plane}" if satellite.orbit else "",
                        "slot": index + 1, "x": cx + radius * math.cos(angle),
                        "y": cy + radius * math.sin(angle),
                    }
            shelf_height = max(shelf_height, height)
            constellation_width = max(constellation_width, shell_x + width)
            shell_x += width + 480
        right = max(right, constellation_width)
        headings.append(dict(name=constellation, x=constellation_width / 2, y=start_y - 250, size=120))
        bottom = shelf_y + shelf_height + 420

    regions = defaultdict(list)
    for station in scene.get_ground_stations():
        region = (station.data.get("country_or_territory") or station.data.get("country")
                  or station.data.get("region") or station.group_id or "Ungrouped")
        regions[region].append(station)
    left = right + 420
    group_columns = max(1, math.ceil(math.sqrt(len(regions) / 2)))
    station_columns = max(1, math.ceil(math.sqrt(max(map(len, regions.values()), default=0))))
    group_width = station_columns * 220 + 240
    row_top = row_bottom = 0
    region_height = min(bottom / max(1, math.ceil(len(regions) / group_columns)), group_width * 1.5)
    for index, (region, stations) in enumerate(sorted(regions.items())):
        if index % group_columns == 0:
            row_top = row_bottom
        cell_x = left + index % group_columns * group_width
        columns = math.ceil(math.sqrt(len(stations)))
        x = cell_x + (group_width - (columns - 1) * 220) / 2
        height = max(region_height, math.ceil(len(stations) / columns) * 130 + 480)
        headings.append(dict(name=region, x=cell_x + group_width / 2, y=row_top + 240, size=42,
                             tier="region", bounds=[cell_x, row_top, group_width - 60, height - 70]))
        for slot, station in enumerate(stations):
            nodes[station.node_id] = {
                "name": station.name, "role": "GS", "group": station.group_id,
                "location": f"{station.latitude_deg:.4f}°, {station.longitude_deg:.4f}°",
                "x": x + slot % columns * 220, "y": row_top + 490 + slot // columns * 130,
            }
        row_bottom = max(row_bottom, row_top + height)
    bottom = max(bottom, row_bottom)
    layout = {
        "ut": {"x": -390, "y": bottom / 2},
        "zones": {"x": 0, "y": bottom + 280, "columns": max(1, int(right // 350)), "dx": 350, "dy": 160},
        "headings": [
            {"name": "UT", "x": -390, "y": -160},
            {"name": "GS", "x": left + group_columns * group_width / 2, "y": -320, "size": 100},
            *headings,
        ],
    }
    return nodes, layout
