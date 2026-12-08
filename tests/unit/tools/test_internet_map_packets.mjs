import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import stream from '../../../tools/internet_map/app/backend/live-stream.js';

const replies = [], nodes = {a: {container: 'container-A'}};
let inspections = 0;
const inspect = async () => {
    inspections++;
    return {interfaces: [{name: 'ssfirst', index: 21}]};
};
const live = new stream.LiveStream('run', {nodes, clock: () => ({seconds: 3, cycle: 1})},
    () => ({nodes}), inspect, async filter => ({currentFilter: filter}));
const socket = Object.assign(new EventEmitter(), {readyState: 1, send: msg => replies.push(JSON.parse(msg))});
function link(type, id, peer, name, mac) {
    live.notify({type, link_id: id, link: {id, ends: [{node: 'a', name, mac}, {node: peer, name, mac: '02:22:22:33:44:66'}]}});
}
link('link.add', 'a-b', 'b', 'ssfirst', '02:11:22:33:44:55');
live.connect(socket);
assert.equal(replies[0].type, 'snapshot');
assert.equal(replies[0].seq, 1);
link('link.add', 'a-c', 'c', 'sssecond', '02:11:22:33:44:77');
const packet = text => live.packet('container-A', text);
packet('tcpdump: listening on any\n12:00:01.12');
packet('3 ssfirst In ifindex 21 MPLS (label 31)\n12:00:02.123 sssecond Out IP 192.0.2.2 > 198.18.0.1\n');
packet('12:00:03.123 In 02:11:22:33:44:55 MPLS\n12:00:03.124 In 02:22:22:33:44:66 IP\n');
packet('12:00:04.123 ssremoved In ifindex 99 IP\n12:00:05.123 ifindex 21 IP\n');
await new Promise(resolve => setImmediate(resolve));
link('link.update', 'a-b', 'b', 'ssfirst', '02:11:22:33:44:55');
packet('12:00:06.123 ifindex 21 IP\n');
await new Promise(resolve => setImmediate(resolve));
live.notify({type: 'link.remove', link_id: 'a-b'});
link('link.add', 'a-b', 'b', 'ssfirst', '02:11:22:33:44:55');
live.flush();
const events = replies.flatMap(f => f.events || []);
assert.deepEqual(events.filter(e => e.type === 'packet').map(e => e.link_id),
    ['a-b', 'a-c', 'a-b', null, null, 'a-b', 'a-b']);
assert.equal(inspections, 1, 'tc parameter update preserves the interface index cache');
assert.deepEqual(events.slice(-2).map(e => e.type), ['link.remove', 'link.add']);
events.forEach((e,i) => { assert.equal(e.seq,i+2); assert.equal(e.sim_time_ms,3000); assert.ok(Date.parse(e.observed_at)); });
socket.emit('message', JSON.stringify({type:'node.get', request_id:'q1', node_id:'a'}));
await new Promise(resolve => setImmediate(resolve));
assert.equal(replies.at(-1).request_id, 'q1');
assert.equal(replies.at(-1).interfaces[0].index,21);
console.log('Snapshot, ordered events, split SLL/SLL2 packets, MAC/ifindex lookup and a node request passed.');
