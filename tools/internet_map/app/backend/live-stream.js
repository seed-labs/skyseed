// One ordered event stream per running experiment. A reconnect starts with a fresh snapshot.
const mono = () => Number(process.hrtime.bigint()) / 1e9;

class LiveStream {
    constructor(run, state, snapshot, inspect, setFilter) {
        Object.assign(this, {run, state, snapshot, inspect, setFilter});
        this.sockets = new Set();
        this.seq = 0;
        this.pending = [];
        this.byContainer = new Map(Object.entries(state.nodes).map(([id, n]) => [n.container, id]));
        this.ports = new Map();
        this.linkEnds = new Map();
        this.indexes = new Map();
        this.fragments = new Map();
    }

    notify(event, time = mono(), observed = Date.now()) {
        if (event.type.startsWith('link.')) {
            const old = this.linkEnds.get(event.link_id) || [];
            const ends = event.link?.ends || [];
            for (const end of old) {
                if (!ends.some(e => e.node === end.node && e.name === end.name)) {
                    this.ports.get(end.node)?.delete(end.name);
                    this.indexes.delete(end.node);
                }
            }
            if (event.link) this.linkEnds.set(event.link_id, ends);
            else this.linkEnds.delete(event.link_id);
            for (const end of ends) {
                if (!this.ports.has(end.node)) this.ports.set(end.node, new Map());
                const ports = this.ports.get(end.node);
                if (!ports.has(end.name)) this.indexes.delete(end.node);
                ports.set(end.name, event.link_id);
            }
        }
        const seq = ++this.seq;
        if (!this.sockets.size) return;
        const clock = this.state.clock(time);
        const wall = observed + (time - mono()) * 1000;
        this.pending.push({...event, seq, cycle: clock.cycle, sim_time_ms: Math.round(clock.seconds * 1000),
            observed_at: new Date(wall).toISOString()});
        if (!this.scheduled) this.scheduled = setImmediate(() => this.flush());
    }

    send(socket, data) {
        if (socket.readyState !== 1) return;
        if (socket.bufferedAmount > 32 * 1024 * 1024) socket.close(1013, 'Reconnect for a current snapshot');
        else socket.send(data);
    }

    flush() {
        clearImmediate(this.scheduled);
        this.scheduled = null;
        if (!this.pending.length) return;
        const data = JSON.stringify({type: 'events', run_id: this.run, events: this.pending});
        this.pending = [];
        for (const socket of this.sockets) this.send(socket, data);
    }

    connect(socket) {
        this.flush();
        this.send(socket, JSON.stringify({type: 'snapshot', version: 1, run_id: this.run, seq: this.seq, state: this.snapshot()}));
        this.sockets.add(socket);
        socket.on('close', () => this.sockets.delete(socket));
        socket.on('message', async raw => {
            let request_id;
            try {
                const msg = JSON.parse(raw.toString());
                request_id = msg.request_id;
                if (msg.type === 'node.get' && Object.hasOwn(this.state.nodes, msg.node_id)) {
                    const details = await this.inspect(msg.node_id);
                    this.send(socket, JSON.stringify({type: 'node.details', request_id, node_id: msg.node_id, ...details}));
                } else if (msg.type === 'capture.set' && typeof msg.filter === 'string') {
                    const result = await this.setFilter(msg.filter);
                    this.send(socket, JSON.stringify({type: 'capture.status', request_id, ...result}));
                } else throw new Error('Unknown request or node');
            } catch (error) {
                this.send(socket, JSON.stringify({type: 'error', request_id, message: error.message}));
            }
        });
    }

    packet(container, chunk) {
        if (!this.sockets.size) return;
        const node = this.byContainer.get(container);
        if (!node) return;
        const lines = ((this.fragments.get(node) || '') + chunk.toString()).split(/\r?\n/);
        this.fragments.set(node, lines.pop());
        for (const line of lines) {
            // tcpdump runs in UTC; resolve its HH:MM:SS.ffffff to the closest UTC day.
            const match = /^(\d\d:\d\d:\d\d\.\d+)\s+(.*)/.exec(line);
            if (!match) continue;
            const now = Date.now(), date = new Date(now).toISOString().slice(0, 10);
            let wall = Date.parse(date + 'T' + match[1] + 'Z');
            wall += Math.round((now - wall) / 86400000) * 86400000;
            const time = mono() + (wall - now) / 1000;
            const named = /^(\S+)\s+(?:In|Out|B|M|P)\s/.exec(match[2]);
            const index = /\bifindex\s+(\d+)\b/.exec(line);
            const report = (name, id) => this.notify({type: 'packet', node_id: node, interface: name ?? null,
                link_id: id ?? null, text: line}, time);
            const ports = this.ports.get(node);
            if (named) {
                report(named[1], ports?.get(named[1]));
            } else if (!index) {
                const macs = new Set(match[2].toLowerCase().match(/\b(?:[a-f0-9]{2}:){5}[a-f0-9]{2}\b/g));
                const matches = macs.size ? [...(ports || [])].filter(([, id]) =>
                    this.linkEnds.get(id)?.some(end => macs.has(end.mac?.toLowerCase()))) : [];
                const [name, id] = matches.length === 1 ? matches[0] : [];
                report(name, id);
            } else {
                let lookup = this.indexes.get(node);
                if (!lookup) {
                    lookup = this.inspect(node).then(info => new Map(info.interfaces.map(i => [i.index, i.name])));
                    this.indexes.set(node, lookup);
                }
                lookup.then(names => {
                    const name = names.get(Number(index[1]));
                    report(name, this.indexes.get(node) === lookup ? ports?.get(name) : null);
                }, () => {
                    if (this.indexes.get(node) === lookup) this.indexes.delete(node);
                    report(null, null);
                });
            }
        }
    }
}
module.exports = {LiveStream};
