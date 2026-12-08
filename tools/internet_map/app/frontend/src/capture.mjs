// Keep the native packet log and recording controls; the service resolves interfaces.
export function capture(ui, source, {getNode, getState, flash}) {
    const originalPacket = source._packetEventHandler;
    const controls = document.createElement('span');
    controls.style.cssText = 'display:inline-flex;gap:8px;padding:4px';
    const record = document.createElement('button'), save = document.createElement('button');
    for (const button of [record, save]) button.className = 'el-button el-button--primary el-button--small';
    record.innerText = '开始录制 / Record';
    save.innerText = '保存记录 / Save';
    record.onclick = () => {
        ui.recordStartStop();
        record.innerText = ui._recording ? '停止录制 / Stop recording' : '重新录制 / New recording';
    };
    save.onclick = () => {
        const text = ui._events.map(event => JSON.stringify(event)).join('\n');
        const url = URL.createObjectURL(new Blob([text ? text + '\n' : ''], {type: 'application/x-ndjson'}));
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = `skyseed-capture-${new Date().toISOString().replaceAll(':', '-')}.jsonl`;
        anchor.click();
        setTimeout(() => URL.revokeObjectURL(url), 0);
    };
    controls.append(record, save);
    document.querySelector('.log-controls').appendChild(controls);
    return {
        packet(event) {
            const node = getNode(event.node_id);
            if (!node) return;
            const count = ui._events.length;
            originalPacket({source: node.container, data: event.text + '\r\n'});
            if (ui._events.length > count) {
                const end = node.interfaces.find(i => i.edge === event.link_id && i.name === event.interface);
                Object.assign(ui._events.at(-1), {received_at: event.observed_at, node: event.node_id,
                    name: node.name, container_name: node.container_name, map_updated: getState().updated,
                    elapsed: getState().elapsed, seconds: event.sim_time_ms / 1000, interface: end || null, link_id: event.link_id});
            }
            ui._flashQueue.add(node.container);
            if (event.link_id) flash(event.link_id);
        },
        close() { controls.remove(); },
    };
}
