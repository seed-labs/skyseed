// Correlate detail requests independently of unsolicited topology and packet events.
export function openLive(onMessage, onError) {
    const pending = new Map();
    let socket, reconnect, closed = false, next = 0;
    function connect() {
        const url = new URL('/api/v1/skyseed/stream', location.href);
        url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
        socket = new WebSocket(url);
        socket.onmessage = ({data}) => {
            const frame = JSON.parse(data);
            const query = pending.get(frame.request_id);
            if (query) {
                pending.delete(frame.request_id);
                if (frame.type === 'error') query.reject(new Error(frame.message));
                else query.resolve(frame);
            } else onMessage(frame);
        };
        socket.onclose = () => {
            for (const query of pending.values()) query.reject(new Error('Live connection closed'));
            pending.clear();
            if (!closed) {
                onError('Reconnecting…');
                reconnect = setTimeout(connect, 1000);
            }
        };
    }
    connect();
    return {
        request(type, fields) {
            if (socket.readyState !== 1) return Promise.reject(new Error('Live connection is not ready'));
            const request_id = String(++next);
            return new Promise((resolve, reject) => {
                pending.set(request_id, {resolve, reject});
                socket.send(JSON.stringify({type, request_id, ...fields}));
            });
        },
        close() { closed = true; clearTimeout(reconnect); socket.close(); },
    };
}
