// Map changes become visible when the Runner acknowledges the matching instructions.
function microseconds(stamp) {
    const fraction = stamp.match(/\.(\d+)/)?.[1] || '';
    return Date.parse(stamp) * 1000 + Number(fraction.padEnd(6, '0').slice(3, 6));
}

function changes() {
    return {links: new Set(), zones: new Set()};
}

class MapState {
    constructor(config, loadWindow = () => null, notify = () => {}) {
        this.notify = notify;
        this.loadWindow = loadWindow;
        this.window = null;
        this.windowStamp = null;
        this.config = config;
        this.start = microseconds(config.start);
        this.nodes = config.nodes;
        this.zones = config.zones;
        this.links = new Map();
        this.cursors = new Map();
        this.history = [];
        this.revision = 0;
        this.phase = 'preparing';
        this.origin = null;
        this.elapsed = 0;
        this.cycleStart = 0;
        this.replaying = Boolean(config.clock_per_cycle);
        this.service = null;
        for (const node of Object.values(this.nodes)) {
            node.interfaces = [];
            node.running = node.container_state === 'running';
        }
        for (const zone of Object.values(this.zones)) zone.serving = [];
    }

    selectWindow(stamp) {
        if (stamp && this.windowStamp !== stamp) {
            this.windowStamp = stamp;
            this.window = this.loadWindow(stamp);
        }
    }

    schedule(stamp) {
        const offset = microseconds(stamp) - this.start;
        const relative = this.windowStamp ? microseconds(stamp) - microseconds(this.windowStamp) : offset;
        if (this.window && (this.window.mode !== 'start' || relative === 0)) {
            return [this.window, microseconds(stamp) - microseconds(this.window.start)];
        }
        const period = this.config.period * 1e6;
        if (this.replaying && this.windowStamp && microseconds(this.windowStamp) > this.start) {
            return [this.config, period ? (relative % period || period) : relative];
        }
        return [this.config, period && offset >= period ? (offset % period || period) : offset];
    }

    offset(target, scheduled, count) {
        const last = this.cursors.get(target);
        const at = last?.scheduled === scheduled ? last.next : 0;
        this.cursors.set(target, {scheduled, next: at + count});
        return at;
    }

    setLink(id, endpoints, params, changed, time) {
        const previous = this.links.get(id);
        if (endpoints) {
            const ends = endpoints.map((end, i) => ({
                node: end.node_id, name: end.interface, mac: end.mac,
                addresses: end.address ? [end.address] : [], up: true,
                parameters: params.find(p => p.interface === end.interface) || previous?.ends[i].parameters || {},
            }));
            this.links.set(id, {id, ends});
        } else {
            this.links.delete(id);
        }
        changed.links.add(id);
        this.notify({type: endpoints ? (previous ? 'link.update' : 'link.add') : 'link.remove',
            link_id: id, ...(endpoints ? {link: this.links.get(id)} : {})}, time);
    }

    adopt(node, scheduled, count, changed, time) {
        const [source, offset] = this.schedule(scheduled);
        const group = source.routes[offset + '|' + node];
        if (!group) return;
        if (count === undefined) {
            // Linux acknowledges each operation; BPF supplies instruction counts.
            const index = this.offset('operation:' + node, scheduled, 1);
            count = group.operations[index];
        }
        const at = this.offset(node, scheduled, count);
        if (!Number.isInteger(count) || at + count > group.size) {
            throw new Error('Unmatched route receipt: ' + node + ' at ' + scheduled);
        }
        for (const [index, id, enabled] of group.changes) {
            if (index < at || index >= at + count) continue;
            const serving = this.zones[id].serving;
            if (enabled === serving.includes(node)) continue;
            if (enabled) serving.push(node);
            else serving.splice(serving.indexOf(node), 1);
            changed.zones.add(id);
            this.notify({type: 'zone.update', zone_id: id, serving: [...serving]}, time);
        }
    }

    apply(events) {
        const changed = changes();
        for (const e of events) {
            const phase = this.phase;
            switch (e.kind) {
                case 'ready':
                    if (this.config.manual_start) this.phase = 'ready';
                    break;
                case 'replay_prepare':
                    this.selectWindow(e.start_time);
                    this.origin = null;
                    this.elapsed = 0;
                    this.cycleStart = (microseconds(e.start_time) - this.start) / 1e6;
                    this.replaying = true;
                    this.phase = this.window?.mode === 'zero' ? 'resetting' : 'preparing';
                    break;
                case 'clock':
                    this.selectWindow(e.start_time);
                    this.origin = this.window?.mode === 'zero' ? null : e.origin;
                    this.elapsed = 0;
                    if (e.start_time) this.cycleStart = (microseconds(e.start_time) - this.start) / 1e6;
                    this.phase = this.window?.mode === 'zero' ? 'resetting' : 'running';
                    break;
                case 'drained':
                case 'stopped':
                    this.elapsed = this.origin === null ? this.elapsed : e.completed - this.origin;
                    this.origin = null;
                    this.phase = e.kind === 'drained' && this.window?.mode === 'zero' ? 'zero' : e.kind;
                    if (this.phase === 'zero') this.elapsed = 0;
                    break;
                case 'link': {
                    const id = JSON.stringify(e.target);
                    const at = this.offset(id, e.scheduled, 1);
                    const [source, offset] = this.schedule(e.scheduled);
                    const params = source.updates[offset + '|' + id]?.[at];
                    if (!params) throw new Error('Unmatched link receipt: ' + id + ' at ' + e.scheduled);
                    const ends = e.operation === 'withdraw' ? null : (source.links[id] || this.config.links[id]).endpoints;
                    this.setLink(id, ends, params, changed, e.completed);
                    break;
                }
                case 'route':
                    if (e.adoptions) {
                        for (const adoption of e.adoptions) {
                            for (const node of adoption.nodes) {
                                this.adopt(node, adoption.scheduled, adoption.instruction_counts[node], changed, e.completed);
                            }
                        }
                    } else {
                        this.adopt(e.target, e.scheduled, undefined, changed, e.completed);
                    }
                    break;
            }
            if (phase !== this.phase || e.kind === "clock") this.notify({type: "phase", phase: this.phase}, e.completed ?? e.origin ?? e.started);
        }
        this.commit(changed);
    }

    attach(peer, time) {
        if (peer === this.service) return;
        const a = this.config.attachment, changed = changes();
        if (this.service) this.setLink(JSON.stringify([a.node, this.service]), null, [], changed, time);
        if (peer) this.setLink(JSON.stringify([a.node, peer]), [
            {...a.local, node_id: a.node}, {...a.remote, node_id: peer},
        ], [], changed, time);
        this.service = peer;
        this.notify({type: "ut.attachment", node_id: a.node, serving: peer}, time);
        this.commit(changed);
    }

    commit(changed) {
        if (!changed.links.size && !changed.zones.size) return;
        this.history.push({rev: ++this.revision, ...changed});
        if (this.history.length > 128) this.history.shift();
    }

    clock(now = Number(process.hrtime.bigint()) / 1e9) {
        const elapsed = this.origin === null ? this.elapsed : Math.max(0, now - this.origin);
        const period = this.window?.mode === 'submit' ? this.window.duration : this.config.period;
        const separate = this.replaying;
        const seconds = period ? (separate ? Math.min(elapsed, period) : elapsed % period) : elapsed;
        const cycle = period ? 1 + Math.floor((this.cycleStart + (separate ? 0 : elapsed)) / period) : 1;
        return {elapsed, seconds, cycle,
            period, phase: this.phase, updated: Date.now() / 1000,
            service: this.service, revision: this.revision};
    }

    response(since) {
        const clock = this.clock();
        if (!Number.isInteger(since) || since > this.revision || since < (this.history[0]?.rev ?? 1) - 1) {
            return {...clock, layout: this.config.layout, nodes: this.nodes, zones: this.zones,
                links: [...this.links.values()]};
        }
        const links = {}, zones = {};
        for (const entry of this.history) {
            if (entry.rev <= since) continue;
            for (const id of entry.links) links[id] = this.links.get(id) || null;
            for (const id of entry.zones) zones[id] = this.zones[id].serving;
        }
        return {...clock, delta: {links, zones}};
    }
}
module.exports = {MapState};
