// Runner event display; SEED owns the graph, panels, log and terminals.
import {openLive} from './live.mjs';
import {capture} from './capture.mjs';

export async function start(ui, source, config) {
    let state = null, selected = null, fitted = false, stopped = false;
    let edgeStyles = new Map(), byContainer = new Map(), relatedZones = new Map(), orbitLabels = [];
    const flashes = new Map(), watched = new Map();
    const storageKey = 'skyseed.watchedZones';
    let linkMap = new Map(), nodeDetails = null;
    const zoneId = id => `zone:${id}`;
    const controls = document.createElement('div');
    controls.style.cssText = 'padding:6px 14px;font-size:13px';
    const status = document.createElement('div');
    status.style.whiteSpace = 'pre-line';
    status.innerText = 'Connecting to network…';
    const allLinks = document.createElement('input');
    allLinks.type = 'checkbox';
    const label = document.createElement('label');
    label.append(allLinks, ' 显示全部连接 / Show all links');
    const resourcesPanel = document.createElement('div');
    resourcesPanel.style.cssText = 'display:none;position:fixed;right:12px;bottom:12px;padding:7px 12px;' +
        'background:rgba(255,255,255,.94);border:1px solid #dce4e8;border-radius:4px;line-height:1.5;' +
        'white-space:pre-line;pointer-events:none;font:12px/1.5 system-ui,sans-serif;color:#334455';
    const manual = document.createElement('div');
    manual.className = 'skyseed-run-actions';
    manual.setAttribute('role', 'group');
    manual.setAttribute('aria-label', '实验控制');
    manual.hidden = true;
    const receipt = document.createElement('span');
    receipt.setAttribute('role', 'status');
    let commandPhase = null, detailsDirty = false, lastResourceSample;
    const commandButtons = new Map();
    for (const [action, title, hint] of [
        ['start', '开始', '从已就绪的第一拍开始计时'],
        ['repeat', '重跑一轮', '恢复计划首拍，再运行一个完整周期'],
        ['restart', '回到初始状态', '仅保留同轨前后链路，停在骨干态等待'],
    ]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = action === 'restart' ? 'el-button' : 'el-button el-button--primary';
        button.textContent = title;
        button.title = hint;
        button.addEventListener('click', async () => {
            button.disabled = true;
            try {
                const response = await fetch('/api/v1/skyseed/control/' + action, {
                    method: 'POST', headers: {'X-SkySEED-Run': state.run},
                });
                if (!response.ok) throw new Error('HTTP ' + response.status);
                commandPhase = [state.phase, state.cycle];
                receipt.textContent = title + '已排队';
            } catch (error) {
                receipt.textContent = title + '失败 · ' + error.message;
                button.disabled = false;
            }
        });
        commandButtons.set(action, button);
        manual.append(button);
    }
    manual.append(receipt);
    controls.append(status, label, manual, resourcesPanel);
    document.querySelector('.tabs-panel').appendChild(controls);

    function pair(data, label, value) {
        if (value !== undefined && value !== null && value !== '') data[label] = String(value);
    }

    function link(text, attributes, className = 'skyseed-action') {
        const element = document.createElement('a');
        element.href = '#';
        element.className = className;
        element.innerText = text;
        for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
        return element.outerHTML;
    }

    function actions(nodes) {
        return {title: 'Actions', data: Object.fromEntries(nodes.map(node => [node.container,
            link(`Launch console · ${node.name}`, {
                params: JSON.stringify({nodeId: node.container, label: node.name})
            }, 'console-action')]))};
    }

    function command(text) {
        return [text + ' ', link('复制 / Copy', {'data-skyseed-copy': text})];
    }

    function zonePicker(ids) {
        const select = document.createElement('select');
        select.setAttribute('data-skyseed-zones', '');
        select.setAttribute('aria-label', '选择关注的 Zone / Choose Zone');
        select.style.cssText = 'width:100%;padding:6px';
        const option = document.createElement('option');
        option.value = '';
        option.innerText = `选择关注的 Zone / Choose Zone (${ids.length})`;
        select.appendChild(option);
        for (const id of ids) {
            const zone = state.zones[id];
            const entry = document.createElement('option');
            entry.value = id;
            entry.innerText = `${watched.has(id) ? '★ ' : ''}${id} · ${zone.prefix || '未分配 IP'} · ` +
                (zone.serving.length ? zone.serving.map(id => state.nodes[id].name).join(', ') : '当前无服务星 / No service');
            select.appendChild(entry);
        }
        return {title: 'Actions', data: {zones: select.outerHTML}};
    }

    function details() {
        if (!state || !selected) return [];
        const result = [], data = {};
        const zone = selected.startsWith('zone:') && state.zones[selected.slice(5)];
        if (zone) {
            const id = selected.slice(5), address = zone.prefix.split('/')[0];
            result.push({title: `Zone · ${id}`, data});
            pair(data, 'Zone IP', zone.prefix || '未分配 / Unassigned');
            pair(data, 'Location', zone.location);
            pair(data, 'Serving satellite', zone.serving.map(id => state.nodes[id].name).join(', ') || '当前无服务星 / No service');
            if (address) data['GS → Zone'] = command(`ping ${address}`);
            const serviceActions = actions(zone.serving.map(id => state.nodes[id]));
            serviceActions.data.watch = link('取消关注 / Unwatch', {'data-skyseed-unwatch': id});
            result.push(serviceActions);
            for (const ground of zone.ground_stations) {
                const node = state.nodes[ground], data = {};
                const ip = node.identity_address.split('/')[0];
                pair(data, 'GS IP', ip || '未分配 / Unassigned');
                if (address && ip) data['Satellite → GS'] = command(`ping -I ${address} ${ip}`);
                data.Console = ['', actions([node]).data[node.container]];
                result.push({title: `GS · ${node.name}`, data});
            }
            return result;
        }
        const node = byContainer.get(selected);
        if (node) {
            result.push({title: `${node.role}: ${node.name}`, data}, actions([node]));
            pair(data, 'Container', node.container_name);
            pair(data, 'State', (nodeDetails?.container === node.container && nodeDetails.container_state) || node.container_state || (node.running ? 'Running' : 'Stopped'));
            pair(data, 'Identity IP', node.identity_address);
            pair(data, 'Group', node.membership || node.group);
            pair(data, 'Slot', node.slot);
            pair(data, 'Location', node.location);
            if (nodeDetails?.container === node.container && nodeDetails.position_m) {
                pair(data, 'Model ECEF · km', nodeDetails.position_m.map(value => (value / 1000).toFixed(1)).join(', '));
                pair(data, 'Position sample', nodeDetails.position_time);
            }
            const zones = relatedZones.get(selected) || [];
            if (zones.length) result.push(zonePicker(zones));
            if (node.role === 'UT') {
                pair(data, 'Zone', node.zone);
                pair(data, 'Serving satellite', state.service ? state.nodes[state.service].name : '—');
                for (const [id, ip] of Object.entries(node.ground_stations || {})) pair(data, state.nodes[id].name, ip);
            }
            const addresses = {};
            result.push({title: 'Interfaces', data: addresses});
            for (const item of (nodeDetails?.container === node.container ? nodeDetails.interfaces : node.interfaces)) {
                const end = node.interfaces.find(end => end.name === item.name);
                const peer = end ? ` → ${state.nodes[end.peer].name} · ${end.peer_interface}` : '';
                pair(addresses, `${item.name} · ${item.up ? 'UP' : 'DOWN'}`,
                    `${item.addresses.join(', ') || '—'}${peer}`);
            }
        } else {
            const edge = edgeStyles.get(selected);
            if (edge?.zone) {
                const zone = state.zones[edge.zone];
                result.push({title: 'Zone 服务关系 / Zone service', data: {'Zone': edge.zone, 'Zone IP': zone.prefix}},
                    actions(zone.serving.map(id => state.nodes[id])));
            } else {
                const link = linkMap.get(selected);
                if (!link) result.push({title: '连接已移除 / Link removed', data});
                else {
                    result.push(actions(link.ends.map(end => state.nodes[end.node])));
                    for (const end of link.ends) {
                        const data = {};
                        result.push({title: state.nodes[end.node].name, data});
                        pair(data, 'Interface', end.name);
                        pair(data, 'IP', end.addresses.join(', '));
                        pair(data, 'State', end.up ? 'UP' : 'DOWN');
                        if (end.parameters.delay_us !== undefined) {
                            pair(data, 'Delay', `${end.parameters.delay_us / 1000} ms`);
                            pair(data, 'Loss', `${end.parameters.drop ? 100 : end.parameters.loss_percent}%`);
                        }
                    }
                }
            }
        }
        return result;
    }

    function edgeStyle(edge) {
        const flashing = flashes.has(edge.id);
        const adjacent = edge.from === selected || edge.to === selected || edge.id === selected;
        return {...edge, hidden: !(allLinks.checked || edge.access || edge.zone || adjacent || flashing),
            ...(flashing ? {width: 4, color: {color: '#ff951a', highlight: '#ff951a', hover: '#ff951a'}} : {})};
    }

    function refreshEdges() {
        ui._edges.update([...edgeStyles.values()].map(edgeStyle));
    }

    function select(id) {
        if (selected === id) return;
        const touched = new Set();
        for (const selection of [selected, id]) {
            if (edgeStyles.has(selection)) touched.add(selection);
            for (const end of byContainer.get(selection)?.interfaces || []) touched.add(end.edge);
        }
        selected = id;
        if (allLinks.checked) return;
        const updates = [];
        for (const key of touched) {
            const edge = edgeStyles.get(key);
            if (edge && !edge.access && !edge.zone) updates.push(edgeStyle(edge));
        }
        if (updates.length) ui._edges.update(updates);
    }

    function remember() {
        localStorage.setItem(storageKey, JSON.stringify([...watched]));
    }

    function showZone(id) {
        if (!watched.has(id)) {
            let slot = 0;
            const used = new Set(watched.values());
            while (used.has(slot)) slot++;
            watched.set(id, slot);
            ui._nodes.update(zoneVertex(id, slot));
            const edges = [], removed = [];
            updateWatched(id, edges, removed);
            if (edges.length) ui._edges.update(edges);
            remember();
        }
        select(zoneId(id));
        showStatus();
        ui._graph.selectNodes([selected]);
        config.details.value = details();
        config.detailsDialogVisible.value = true;
    }

    const onChange = event => {
        if (event.target.matches('[data-skyseed-zones]') && event.target.value) showZone(event.target.value);
    };
    const onAction = event => {
        const target = event.target.closest('.skyseed-action');
        if (!target) return;
        event.preventDefault();
        if (target.hasAttribute('data-skyseed-unwatch')) {
            const id = target.getAttribute('data-skyseed-unwatch');
            select(null);
            watched.delete(id);
            const edges = watchedEdges.get(id) || [];
            for (const key of edges) edgeStyles.delete(key);
            if (edges.length) ui._edges.remove(edges);
            watchedEdges.delete(id);
            ui._nodes.remove([zoneId(id)]);
            remember();
            config.detailsDialogVisible.value = false;
            showStatus();
        } else if (target.hasAttribute('data-skyseed-copy')) {
            navigator.clipboard.writeText(target.getAttribute('data-skyseed-copy')).catch(error => { status.innerText = error.message; });
        }
    };
    document.addEventListener('change', onChange);
    document.addEventListener('click', onAction);
    allLinks.addEventListener('change', () => {
        const updates = [];
        for (const edge of edgeStyles.values()) {
            if (edge.zone || edge.access || flashes.has(edge.id)) continue;
            const hidden = edgeStyle(edge).hidden;
            if (ui._edges.get(edge.id)?.hidden !== hidden) updates.push({id: edge.id, hidden});
        }
        if (updates.length) ui._edges.update(updates);
    });

    async function inspectNode(node) {
        return live.request('node.get', {node_id: node.identity});
    }

    ui._updateInfoPlateWith = async id => {
        select(id);
        ui._curretNode = ui._nodes.get(id);
        nodeDetails = null;
        const node = byContainer.get(id);
        if (node) {
            try {
                const facts = await inspectNode(node);
                if (selected === id) nodeDetails = {container: id, ...facts};
            } catch (error) { status.innerText = error.message; }
        }
        return details();
    };

    const pulses = new Set(), expired = new Set();
    let flashBatch;
    function scheduleFlashes() {
        if (flashBatch !== undefined) return;
        flashBatch = setTimeout(() => {
            flashBatch = undefined;
            const changed = new Set(expired);
            expired.clear();
            for (const id of pulses) {
                if (!edgeStyles.has(id)) continue;
                if (flashes.has(id)) clearTimeout(flashes.get(id));
                else changed.add(id);
                flashes.set(id, setTimeout(() => {
                    flashes.delete(id);
                    expired.add(id);
                    scheduleFlashes();
                }, 2500));
            }
            pulses.clear();
            const updates = [...changed].map(id => edgeStyles.get(id)).filter(Boolean).map(edgeStyle);
            if (updates.length) ui._edges.update(updates);
        }, 24);
    }

    const recorder = capture(ui, source, {
        getNode: id => state?.nodes[id], getState: () => state,
        flash: id => {
            if (stopped || !edgeStyles.has(id)) return;
            pulses.add(id);
            scheduleFlashes();
        },
    });
    source.skyseedStream = true;
    await ui.start();
    ui._macMapping = {};
    ui._graph.setOptions({physics: false, edges: {smooth: false},
        nodes: {font: {size: 14}}, interaction: {hover: true, dragNodes: false}});
    ui.allLoadingInstance?.close();
    ui._graph.on('beforeDrawing', context => {
        context.save();
        const zoom = ui._graph.getScale();
        context.font = Math.max(24, 9 / zoom) + 'px sans-serif';
        context.fillStyle = '#31445a';
        context.textAlign = 'center';
        if (zoom >= .12) for (const orbit of orbitLabels) context.fillText(orbit.name, orbit.x, orbit.y);
        context.font = '30px sans-serif';
        context.fillStyle = '#75429b';
        if (state) {
            for (const heading of state.layout.headings) {
                if (heading.bounds) {
                    context.strokeStyle = heading.tier === 'region' ? '#b8d5cb' : '#c8d8eb';
                    context.lineWidth = .8 / zoom;
                    context.strokeRect(...heading.bounds);
                }
                const labelSize = heading.tier === 'region' ? 10 : heading.tier === 'shell' ? 12 : 15;
                context.font = '500 ' + Math.max(heading.size || 30, labelSize / zoom) + 'px sans-serif';
                context.fillStyle = heading.tier === 'region' ? '#285e51' : '#425b78';
                if (heading.bounds) context.fillText(heading.name, heading.x, heading.y, heading.bounds[2] * .94);
                else context.fillText(heading.name, heading.x, heading.y);
            }
            context.font = '30px sans-serif';
            const zone = state.layout.zones;
            if (watched.size) context.fillText('关注的 Zone / Watched Zones', zone.x + 200, zone.y - 100);
        }
        context.restore();
    });
    ui._graph.off('doubleClick');
    ui._graph.on('doubleClick', event => {
        const node = byContainer.get(event.nodes[0]);
        if (ui._clickTimer) clearTimeout(ui._clickTimer);
        if (node) ui.createWindow(node.container, node.name);
        else if (event.nodes[0]?.startsWith('zone:')) showZone(event.nodes[0].slice(5));
    });
    ui._graph.on('click', event => {
        if (event.nodes.length) return;
        select(event.edges[0] || null);
        if (selected) {
            config.details.value = details();
            config.detailsDialogVisible.value = true;
        }
    });

    function linkStyle(link) {
        const [left, right] = link.ends;
        const blocked = link.ends.some(end => !end.up || end.parameters.drop || end.parameters.loss_percent === 100);
        const access = [left, right].some(end => state.nodes[end.node].role === 'UT');
        const color = blocked ? '#d65050' : access ? '#d79626' : '#8da4b8';
        return {id: link.id, from: state.nodes[left.node].container, to: state.nodes[right.node].container,
            access, width: access ? 2.5 : 1, dashes: blocked, color: {color, highlight: color, hover: color},
            title: `${state.nodes[left.node].name} · ${left.name}\n↔ ${state.nodes[right.node].name} · ${right.name}`};
    }

    function setLink(id, link) {
        const old = linkMap.get(id);
        if (old) for (const end of old.ends) {
            const node = state.nodes[end.node];
            node.interfaces = node.interfaces.filter(item => item.edge !== id);
        }
        if (!link) { linkMap.delete(id); return; }
        linkMap.set(id, link);
        for (const [index,end] of link.ends.entries()) {
            const peer = link.ends[1-index];
            const node = state.nodes[end.node];
            node.interfaces = [...node.interfaces, {...end, edge: id, peer: peer.node,
                peer_interface: peer.name, peer_mac: peer.mac}];
        }
    }

    function updateWatched(id, updates, removed) {
        const previous = watchedEdges.get(id) || [];
        const keys = new Set();
        for (const satellite of state.zones[id].serving) {
            const edge = serviceEdge(id, satellite);
            keys.add(edge.id);
            if (edgeStyles.has(edge.id)) continue;
            edgeStyles.set(edge.id, edge);
            updates.push(edgeStyle(edge));
        }
        for (const key of previous) {
            if (keys.has(key)) continue;
            edgeStyles.delete(key);
            removed.push(key);
        }
        watchedEdges.set(id, [...keys]);
        if (Boolean(previous.length) !== Boolean(keys.size)) {
            ui._nodes.update({id: zoneId(id), color: {background: '#eadcf8', border: keys.size ? '#8153a2' : '#b91c1c'}});
        }
    }
    const watchedEdges = new Map();
    function serviceEdge(id,satellite) {
        return {id:'service:'+id+':'+satellite,from:zoneId(id),to:state.nodes[satellite].container,
            zone:id,width:1.5,dashes:true,color:{color:'#9969ba',highlight:'#75429b',hover:'#75429b'},
            title:'Zone 服务关系 / Zone service'};
    }

    function zoneVertex(id, slot) {
        const region = state.layout.zones;
        const zone = state.zones[id], prefix = zone.prefix;
        return {id: zoneId(id), type: 'network', collapsed: false, shape: 'diamond', size: 24, font: {size: 22},
            label: `${id}\n${prefix || '未分配 IP'}`, title: '关注的 Zone / Watched Zone',
            x: region.x + slot % region.columns * region.dx, y: region.y + Math.floor(slot / region.columns) * region.dy, fixed: true, physics: false,
            color: {background: '#eadcf8', border: zone.serving.length ? '#8153a2' : '#b91c1c'},
            object: {Id: zoneId(id), meta: {emulatorInfo: {name: id, scope: 'Zone', prefix, type: 'local'},
                relation: {parent: new Set()}}}};
    }

    function render() {
        const nodes = Object.values(state.nodes).map(node => {
            const meta = {name: node.name, displayname: node.name, role: node.role, asn: node.asn,
                nets: node.interfaces.flatMap(item => item.addresses.map(address => ({name: item.name, address})))};
            const object = {Id: node.container, Names: ['/' + node.container_name], Labels: node.labels || {}, NetworkSettings: {Networks: {}},
                meta: {emulatorInfo: meta, relation: {parent: new Set()}}};
            const vertex = {id: node.container, type: 'node', object, collapsed: false,
                label: node.role === 'Satellite' ? String(node.slot) : node.name,
                shape: node.role === 'Satellite' ? 'circle' : 'box', size: 12,
                ...(node.role === 'Satellite' ? {margin: 1, widthConstraint: {minimum: 24},
                    heightConstraint: {minimum: 24}, chosen: {label: false}} : {}),
                color: {background: node.role === 'UT' ? '#f7b955' : node.role === 'GS' ? '#9bd3bc' : '#a4c8e8',
                    border: node.running ? '#31445a' : '#b91c1c'},
                title: `${node.name}\n${node.identity_address}`, physics: false};
            if (!fitted || !ui._nodes.get(node.container)) Object.assign(vertex, {x: node.x, y: node.y, fixed: true});
            return vertex;
        });
        source.setLiveNodes(nodes.map(node => node.object));
        ui.allService.value = [...source.services];
        for (const [id, slot] of watched) nodes.push(zoneVertex(id, slot));
        const ids = new Set(nodes.map(node => node.id));
        ui._nodes.remove(ui._nodes.getIds().filter(id => !ids.has(id)));
        ui._nodes.update(nodes);
        const edges = [...linkMap.values()].map(linkStyle);
        for (const id of watched.keys()) {
            const services=state.zones[id].serving.map(satellite=>serviceEdge(id,satellite));
            edges.push(...services);
            watchedEdges.set(id,services.map(edge=>edge.id));
        }
        edgeStyles = new Map(edges.map(edge => [edge.id, edge]));
        for (const [id, timer] of flashes) {
            if (!edgeStyles.has(id)) { clearTimeout(timer); flashes.delete(id); }
        }
        ui._edges.remove(ui._edges.getIds().filter(id => !edgeStyles.has(id)));
        refreshEdges();
        if (!fitted) {
            ui._graph.fit();
            const panel = document.querySelector('.tabs-panel');
            const height = globalThis.innerHeight;
            if (ui._graph.moveTo && height > 300) {
                const reserved = Math.min(height * .32, panel.getBoundingClientRect().bottom + 44);
                ui._graph.moveTo({position: ui._graph.getViewPosition(), scale: ui._graph.getScale() * (1 - reserved / height),
                    offset: {x: 0, y: reserved / 2}});
            }
            fitted = true;
        }
        detailsDirty = true;
        showStatus();
    }

    function showStatus() {
        manual.hidden = !state.controls;
        if (commandPhase && (state.phase !== commandPhase[0] || state.cycle !== commandPhase[1])) {
            receipt.textContent = '';
            commandPhase = null;
        }
        for (const [action, button] of commandButtons) {
            button.hidden = action === 'start' ? !state.manual_start || state.phase !== 'ready' :
                Boolean(state.manual_start && state.phase === 'ready');
            button.disabled = Boolean((state.manual_start && commandPhase) || (state.manual_start &&
                !(action === 'start' ? state.phase === 'ready' : action === 'restart' ?
                    state.phase === 'drained' : ['drained', 'zero'].includes(state.phase))));
        }
        const phase = {ready: '首拍就绪 · 等待开始', zero: '同轨骨干态', resetting: '正在恢复同轨骨干'}[state.phase] || state.phase;
        const summary = `${phase} · ${state.seconds.toFixed(1)} s${state.period ? ' · cycle '+state.cycle : ''}` +
            (state.service ? '\nUT → '+state.service : '') + `\n${byContainer.size} containers · ${linkMap.size} links · ` +
            `${watched.size} 关注的 Zone / watched Zones`;
        if (status.textContent !== summary) status.textContent = summary;
        const resources = state.resources;
        if (resources && resources.at !== lastResourceSample) {
            lastResourceSample = resources.at;
            const gib = bytes => (bytes / 2 ** 30).toFixed(1);
            const cores = value => value == null ? '…' : value.toFixed(2);
            const stamp = new Date(resources.at).toLocaleTimeString();
            resourcesPanel.style.display = 'block';
            let text = `整机 CPU ${resources.host_cpu_percent.toFixed(1)}%（${resources.logical_cpus} 逻辑核）` +
                ` · 已用 ${gib(resources.host_total - resources.host_available)} / ${gib(resources.host_total)} GiB`;
            for (const [key, label] of [['nodes', '卫星 + GS'], ['helper', 'Runner helper']]) {
                const group = resources[key];
                if (group) text += `\n${label} · CPU ${cores(group.cpu_cores)} 核 · 内存 ${gib(group.memory_bytes)} GiB`;
            }
            for (const vm of resources.virtual_machines || []) {
                text += `\n${vm.name} · CPU ${cores(vm.cpu_cores)} / ${vm.cpus} 核 · 已用 ${gib(vm.used)} / ${gib(vm.total)} GiB`;
            }
            resourcesPanel.textContent = text + ` · 采样 ${stamp}`;
        }
        // Do not replace an open native Zone selector while the user chooses.
        if (detailsDirty && config.detailsDialogVisible.value && !document.activeElement?.matches('[data-skyseed-zones]')) {
            config.details.value = details();
            detailsDirty = false;
        }
    }

    async function update(changeSet) {
        try {
            if (stopped) return;
            const {delta,...change} = changeSet;
            if (delta) {
                const oldService = state.service;
                Object.assign(state,change);
                if (oldService !== state.service && byContainer.get(selected)?.role === 'UT') detailsDirty = true;
                let refreshSelected = false;
                const changedEdges = [], removedEdges = [];
                for (const [id,link] of Object.entries(delta.links)) {
                    const old = linkMap.get(id);
                    const touchesSelected = (old || link)?.ends.some(end => state.nodes[end.node].container === selected);
                    if (id === selected || touchesSelected) detailsDirty = true;
                    if (touchesSelected && Boolean(old) !== Boolean(link)) refreshSelected = true;
                    setLink(id,link);
                    if (link) {
                        const edge = linkStyle(link);
                        const previous = edgeStyles.get(id);
                        edgeStyles.set(id,edge);
                        if (!previous || previous.from !== edge.from || previous.to !== edge.to ||
                            previous.title !== edge.title || previous.dashes !== edge.dashes) changedEdges.push(edgeStyle(edge));
                    } else {
                        edgeStyles.delete(id);
                        if (old) removedEdges.push(id);
                    }
                }
                for (const [id,serving] of Object.entries(delta.zones)) {
                    const zone = state.zones[id];
                    if (selected === zoneId(id) || relatedZones.get(selected)?.includes(id) ||
                        serving.some(sat => state.nodes[sat].container === selected)) detailsDirty = true;
                    for (const sat of zone.serving) {
                        const container = state.nodes[sat].container;
                        relatedZones.set(container,(relatedZones.get(container) || []).filter(z=>z!==id));
                    }
                    zone.serving=serving;
                    for (const sat of serving) {
                        const container=state.nodes[sat].container;
                        relatedZones.set(container,[...(relatedZones.get(container)||[]),id]);
                    }
                    if (watched.has(id)) updateWatched(id, changedEdges, removedEdges);
                }
                if (removedEdges.length) ui._edges.remove(removedEdges);
                if (changedEdges.length) ui._edges.update(changedEdges);
                if (refreshSelected && config.detailsDialogVisible.value) {
                    const node = byContainer.get(selected);
                    if (node) {
                        nodeDetails = null;
                        const facts = await inspectNode(node);
                        if (selected === node.container) nodeDetails = {container: selected, ...facts};
                    }
                }
                showStatus();
                return;
            }
            if (state && state.run !== change.run) {
                fitted = false;
                selected = null;
                nodeDetails = null;
                watched.clear();
                watchedEdges.clear();
                config.detailsDialogVisible.value = false;
            }
            state = change;
            linkMap=new Map();
            for (const node of Object.values(state.nodes)) node.interfaces=[];
            for (const link of state.links) setLink(link.id,link);
            delete state.links;
            byContainer = new Map(Object.entries(state.nodes).map(([identity, node]) => [node.container, Object.assign(node,{identity})]));
            relatedZones = new Map();
            for (const [id, zone] of Object.entries(state.zones)) {
                for (const node of [...zone.ground_stations, ...zone.serving]) {
                    const container = state.nodes[node].container;
                    if (!relatedZones.has(container)) relatedZones.set(container, []);
                    relatedZones.get(container).push(id);
                }
            }
            const ut = Object.values(state.nodes).find(node => node.role === 'UT');
            if (state.zones[ut?.zone]) relatedZones.set(ut.container, [ut.zone]);
            if (!fitted) {
                const orbits = new Map();
                for (const node of Object.values(state.nodes)) {
                    if (node.role !== 'Satellite') continue;
                    const path = node.membership || node.group;
                    if (!orbits.has(path)) orbits.set(path, {name: node.group, x: 0, y: 0, count: 0});
                    const orbit = orbits.get(path);
                    orbit.x += node.x;
                    orbit.y += node.y;
                    orbit.count++;
                }
                orbitLabels = [...orbits.values()].map(orbit => ({name: orbit.name,
                    x: orbit.x / orbit.count, y: orbit.y / orbit.count}));
                try {
                    const saved = localStorage.getItem(storageKey);
                    const entries = saved === null ? [] : JSON.parse(saved);
                    for (const [id, slot] of entries) if (state.zones[id]) watched.set(id, slot);
                } catch { watched.clear(); }
                // Restore extra watches without letting an old list hide the current UT Zone.
                if (state.zones[ut?.zone] && !watched.has(ut.zone)) {
                    let slot = 0;
                    const used = new Set(watched.values());
                    while (used.has(slot)) slot++;
                    watched.set(ut.zone, slot);
                }
            }
            render();
        } catch (error) {
            status.innerText = String(error.message || error);
        }
    }
    let seq;
    const live = openLive(frame => {
        if (stopped) return;
        if (frame.type === 'snapshot') {
            seq = frame.seq;
            update(frame.state);
        } else if (frame.type === 'clock' && state) {
            Object.assign(state, frame.clock);
            showStatus();
        } else if (frame.type === 'events' && state) {
            const links = {}, zones = {};
            for (const event of frame.events) {
                if (event.seq !== ++seq) {
                    status.innerText = 'Stream sequence gap; reload the map';
                    return;
                }
                if (event.type === 'packet') recorder.packet(event);
                else if (event.type.startsWith('link.')) links[event.link_id] = event.link || null;
                else if (event.type === 'zone.update') zones[event.zone_id] = event.serving;
                else if (event.type === 'ut.attachment') state.service = event.serving;
                else if (event.type === 'phase') state.phase = event.phase;
            }
            if (Object.keys(links).length || Object.keys(zones).length) update({delta: {links, zones}});
        }
    }, message => { status.innerText = message; });
    source.setSniffFilter = async filter => (await live.request('capture.set', {filter})).currentFilter;
    return () => {
        stopped = true;
        live.close();
        clearTimeout(flashBatch);
        flashes.forEach(clearTimeout);
        document.removeEventListener('change', onChange);
        document.removeEventListener('click', onAction);
        recorder.close();
        controls.remove();
    };
}
