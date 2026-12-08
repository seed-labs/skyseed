const fs = require('node:fs');
const path = require('node:path');
const Docker = require('dockerode');
const {LiveStream} = require('./live-stream');
const {MapState} = require('./state');
const {randomUUID} = require('node:crypto');
const {followFile, followStore} = require('./receipts');

const root = '/run/skyseed';
const config = JSON.parse(fs.readFileSync(path.join(root, 'map-config.json')));
const {run} = config;
const state = new MapState(config, stamp => {
    if (!config.resident_controls) return null;
    const file = path.join(root, 'map-window-' + stamp + '.json');
    return fs.existsSync(file) ? JSON.parse(fs.readFileSync(file)) : null;
}, (event, time) => live.notify(event, time));
let live;
exports.packet = (id, data) => live?.packet(id, data);
const inventory = Object.values(config.nodes).map(node => ({
    Id: node.container, Names: ['/' + node.container_name], Labels: {
        'org.seedsecuritylabs.seedemu.meta.nodename': node.name, ...node.labels,
    },
    State: node.container_state, NetworkSettings: {Networks: {}},
}));
const known = new Set(inventory.map(node => node.Id));
exports.inventory = async () => inventory;
exports.resolve = id => {
    if (known.has(id)) return id;
    const matches = inventory.filter(node => node.Id.startsWith(id));
    if (matches.length !== 1) throw new Error('Unknown or ambiguous map container: ' + id);
    return matches[0].Id;
};

// Every container stays on its original engine for its entire lifetime.
const docker = new Docker();
if (config.docker_hosts) {
    const engines = config.docker_hosts.map(socketPath => new Docker({socketPath}));
    const owners = new Map(Object.values(config.nodes).map(n => [n.container, n.docker_host]));
    docker.getContainer = id => {
        const full = exports.resolve(id);
        return engines[owners.get(full)].getContainer(full);
    };
    docker.listNetworks = async () => (await Promise.all(engines.map(engine => engine.listNetworks()))).flat();
}
exports.docker = docker;
exports.distributed = Boolean(config.docker_hosts);

async function interfaces(container) {
    const exec = await container.exec({Cmd: ['ip', '-j', 'address'], AttachStdout: true, AttachStderr: true, Tty: true});
    const stream = await exec.start({Tty: true}), bytes = [];
    for await (const chunk of stream) bytes.push(chunk);
    return JSON.parse(Buffer.concat(bytes)).map(item => ({
        name: item.ifname, index: item.ifindex, mac: item.address, up: item.flags.includes('UP'),
        addresses: item.addr_info.map(address => address.local + '/' + address.prefixlen),
    }));
}

exports.install = app => {
    let failure = null, journalReady = false, attachmentReady = !config.attachment?.journal;
    const ready = () => journalReady && attachmentReady && !failure;
    const status = error => { failure = error; };
    const apply = events => state.apply(events);
    const caughtUp = () => { journalReady = true; };
    const follow = config.store ? followStore(config.store, apply, status, caughtUp)
                                : followFile(path.join(root, 'execution.jsonl'), apply, status, caughtUp);
    follow.catch(error => status(error.message));
    const samples = config.positions ? Object.entries(JSON.parse(fs.readFileSync('/positions.json')))
        .map(([stamp, nodes]) => [Date.parse(stamp), stamp, nodes]).sort((a, b) => a[0] - b[0]) : [];

    if (config.resident_controls) {
        app.post('/api/v1/skyseed/control/:action', (req, res) => {
            const {action} = req.params;
            if (!['repeat', 'restart'].includes(action) && !(action === 'start' && config.manual_start)) return res.sendStatus(404);
            if (req.get('X-SkySEED-Run') !== run) return res.sendStatus(409);
            if (config.manual_start && !(action === 'start' ? state.phase === 'ready' : ['drained', 'zero'].includes(state.phase))) return res.sendStatus(409);
            try {
                const name = Date.now() + '000000-' + randomUUID();
                const dest = path.join('/run/skyseed-inbox', name);
                fs.writeFileSync(dest + '.tmp', JSON.stringify({action}), {flag: 'wx'});
                fs.renameSync(dest + '.tmp', dest + '.json');
                res.status(202).json({ok: true, result: name});
            } catch (error) {
                res.status(503).json({ok: false, result: error.message});
            }
        });
    }
    app.get('/api/v1/skyseed/ready', (_req, res) => res.set('X-SkySEED-Run', run).status(failure ? 500 : ready() ? 200 : 503).type('text').send(failure || run));
    function snapshot(since) {
        if (failure) throw new Error(failure);
        const resourceFile = path.join(root, 'map-resources.json');
        const resources = fs.existsSync(resourceFile) ? JSON.parse(fs.readFileSync(resourceFile)) : undefined;
        return {run, ...state.response(since), resources, controls: Boolean(config.resident_controls),
            manual_start: Boolean(config.manual_start)};
    }

    async function inspect(id) {
        const container = docker.getContainer(config.nodes[id].container), info = await container.inspect();
        const result = {container_state: info.State.Status, interfaces: info.State.Running ? await interfaces(container) : []};
        const when = Date.parse(config.start) + state.clock().seconds * 1000;
        const sample = samples.findLast(item => item[0] <= when);
        if (sample) Object.assign(result, {position_m: sample[2][id], position_time: sample[1]});
        return result;
    }

    live = new LiveStream(run, state, snapshot, inspect, filter => exports.setFilter(filter));
    app.ws('/api/v1/skyseed/stream', socket => {
        if (!ready()) return socket.close(1013, 'Catching up; reconnect for the snapshot');
        try { live.connect(socket); }
        catch (error) { socket.close(1011, 'Snapshot unavailable'); }
    });
    const attachment = config.attachment;
    if (attachment?.journal) {
        followFile(path.join(root, attachment.journal), rows => {
            for (const row of rows) if (row.kind === 'attachment') state.attach(row.node, row.monotonic);
        }, () => {}, () => { attachmentReady = true; }).catch(error => status(error.message));
    } else if (attachment) {
        const refresh = () => {
            try { state.attach(JSON.parse(fs.readFileSync(path.join(root, attachment.file)))[attachment.field]); }
            catch (error) { status(error.message); }
        };
        fs.watch(root, (_, name) => { if (name === attachment.file) refresh(); });
        refresh();
    }
    setInterval(() => {
        if (!live.sockets.size) return;
        try {
            const {delta, ...clock} = snapshot(state.revision);
            const frame = JSON.stringify({type: 'clock', run_id: run, clock});
            for (const socket of live.sockets) live.send(socket, frame);
        } catch (error) {
            for (const socket of live.sockets) socket.close(1011, 'State unavailable');
        }
    }, 1000).unref();

    app.get('/api/v1/skyseed', (req, res) => {
        try { res.json({ok: true, result: snapshot(req.query.run === run ? Number(req.query.since) : null)}); }
        catch (error) { res.status(503).json({ok: false, result: error.message}); }
    });
    app.get('/api/v1/skyseed/node/:id', async (req, res) => {
        const id = req.params.id;
        if (!Object.hasOwn(config.nodes, id)) return res.sendStatus(404);
        try { res.json({ok: true, result: await inspect(id)}); }
        catch (error) { res.status(503).json({ok: false, result: error.message}); }
    });
    app.get('/api/v1/network', (req, res) => res.json({ok: true, result: []}));
};
