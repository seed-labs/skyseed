const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {once} = require('node:events');
const {DistributedCapture} = require('../../../tools/internet_map/app/backend/distributed-capture');

(async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'map-capture-'));
    const socket = path.join(dir, 'capture.sock');
    const filters = [];
    const server = net.createServer(client => {
        client.once('data', bytes => {
            const {filter} = JSON.parse(bytes);
            filters.push(filter);
            if (filter === 'invalid') client.end(JSON.stringify({error: 'invalid filter'}) + '\n');
            else client.write('{"ready":2}\n{"source":"a","data":"packet"}\n');
        });
    });
    try {
        server.listen(socket);
        await once(server, 'listening');
        const capture = new DistributedCapture(socket);
        const seen = [], receive = (node, data) => seen.push([node, data]);
        await assert.rejects(capture.set('invalid', receive), /invalid filter/);
        assert.equal(await capture.set('not ip6', receive), 2);
        assert.equal(await capture.set('not ip6', receive), 2);
        assert.deepEqual(filters, ['invalid', 'not ip6']);
        assert.deepEqual(seen, [['a', 'packet']]);
        assert.equal(await capture.set('', receive), 0);
        assert.equal(capture.active, null);
    } finally {
        await new Promise(resolve => server.close(resolve));
        fs.rmSync(dir, {recursive: true, force: true});
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
