// The VM viewer owns this socket. Its workers report the actual namespace count.
const net = require('node:net');
const readline = require('node:readline');

class DistributedCapture {
    constructor(path) {
        this.path = path;
        this.pending = Promise.resolve();
        this.active = null;
    }

    set(filter, listener) {
        const next = this.pending.then(() => this.change(filter, listener));
        this.pending = next.catch(() => {});
        return next;
    }

    async change(filter, listener) {
        if (this.active?.filter === filter) return this.active.count;
        if (this.active) this.active.socket.destroy();
        this.active = null;
        if (!filter) return 0;
        return new Promise((resolve, reject) => {
            const socket = net.createConnection(this.path);
            const session = {filter, socket, count: 0};
            const failed = error => {
                if (this.active === session) this.active = null;
                reject(error);
                socket.destroy();
            };
            socket.once('connect', () => socket.write(JSON.stringify({filter}) + '\n'));
            socket.on('error', failed);
            socket.once('close', () => failed(new Error('VM capture closed')));
            const lines = readline.createInterface({input: socket});
            lines.on('line', line => {
                try {
                    const message = JSON.parse(line);
                    if (message.error) throw new Error(message.error);
                    if (Number.isInteger(message.ready)) {
                        session.count = message.ready;
                        this.active = session;
                        resolve(session.count);
                    } else if (message.source && message.data) {
                        listener(message.source, message.data);
                    }
                } catch (error) { failed(error); }
            });
        });
    }
}
module.exports = {DistributedCapture};
