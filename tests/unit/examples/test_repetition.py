"""A cycle boundary restores its initial network without rebuilding stable links."""
from datetime import datetime, timedelta, timezone

from skyseed import PlanCompiler
from skyseed.pc.link import ConnectionCandidate, LinkConfiguration, LinkProperties, LinkPlan, LinkOperation
from skyseed.pc.network import ForwardingRule, LogicalExit, RouteDestination, RoutePlan, RouteOperation
from skyseed.pc.physical import LinkCandidate
from skyseed.runner.plan_queue import groups
from examples.s4_handover.experiment.repetition import RepeatedPlans
from tests.unit.compiler.conftest import deployment


def test_repeat_restores_links_rules_and_properties_on_forward_clock(deployment):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(seconds=4)
    change = start + timedelta(seconds=2)
    def link(left, right, delay=.002):
        identity = (left, right)
        candidate = ConnectionCandidate(identity, {left: LinkCandidate(left, right), right: LinkCandidate(right, left)})
        properties = LinkProperties(identity, 1_000_000, delay, 0)
        return LinkConfiguration(candidate, properties, properties)
    links = LinkPlan(start, end, {}, (
        LinkOperation(start, 'establish', ('a', 'b'), link('a', 'b')),
        LinkOperation(start, 'establish', ('b', 'c'), link('b', 'c')),
        LinkOperation(change, 'update', ('a', 'b'), link('a', 'b', .01)),
        LinkOperation(change, 'withdraw', ('b', 'c')),
        LinkOperation(change, 'establish', ('a', 'c'), link('a', 'c')),
    ))
    zone = RouteDestination('endpoint', 'z')
    first = ForwardingRule(zone, 'pop_deliver', incoming_label=20)
    second = ForwardingRule(zone, 'swap', LogicalExit(('a', 'b'), 'a'), 20, 30)
    routes = RoutePlan(start, end, {}, (
        RouteOperation(start, 'a', 'install', first),
        RouteOperation(change, 'a', 'replace', second),
        RouteOperation(change, 'b', 'install', ForwardingRule(zone, 'pop_deliver', incoming_label=30)),
    ))
    repeat = RepeatedPlans(PlanCompiler(deployment).compile_plans(link_plans=[links], route_plans=[routes]))
    timeline = list(groups(repeat.iterate(cycles=3)))
    for seconds in (4, 8):
        boundary = next(group for group in timeline if group.timestamp == start + timedelta(seconds=seconds))
        assert {(op.target, op.kind) for op in boundary.links} == {
            (('a', 'b'), 'update'), (('b', 'c'), 'establish'), (('a', 'c'), 'withdraw')}
        stable = next(op for op in boundary.links if op.target == ('a', 'b'))
        assert [item.opcode for item in stable.instructions] == ['netem.replace', 'netem.replace']
        assert all(item.parameters['delay_us'] == 2000 for item in stable.instructions)
        assert {(op.target, op.kind, op.instructions[0].parameters['action']) for op in boundary.routes} == {
            ('a', 'replace', 'pop_deliver'), ('b', 'withdraw', 'pop_deliver')}
    assert timeline[-1].timestamp == start + timedelta(seconds=12)
    assert repeat.plans[0].start_time == start


def test_ut_receipts_repeat_without_growing_history():
    from examples.s4_handover.experiment.ut.attachment import Attachment
    attachment = Attachment.__new__(Attachment)
    attachment.config = {'period_seconds': 4, 'start_time': '2026-01-01T00:00:00+00:00'}
    attachment.current = None
    attachment.change_positions = {}
    attachment.changes = {'2026-01-01T00:00:04+00:00|a': [True, None, False]}
    active = set()
    for seconds in (4, 8, 12, 400):
        when = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
        event = {'adoptions': [{'scheduled': when.isoformat(), 'nodes': ['a'], 'instruction_counts': {'a': 1}}]}
        assert attachment.adopted_service(event, active) == 'a'
        attachment.current = 'a'
        assert attachment.adopted_service(event, active) == 'a'
        assert attachment.adopted_service(event, active) is None
    assert len(attachment.change_positions) == 1


def test_zero_retains_cyclic_neighbours_and_restarts_with_ordinary_deltas():
    from skyseed import Scene
    from skyseed.pc.compiler import BackendInstruction, PhysicalOperation, PhysicalPlan
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    scene = Scene()
    scene.create_constellation('c')
    scene.create_shell('s', constellation='c', altitude_km=550, inclination_deg=53, epoch=stamp)
    scene.create_orbit('o', shell='s', raan_deg=0)
    scene.create_orbit('other', shell='s', raan_deg=90)
    for node, angle in [('a',350),('c',20),('b',100),('d',190)]:
        scene.create_satellite(node, orbit='o', mean_anomaly_deg=angle)
    scene.create_satellite('e', orbit='other', mean_anomaly_deg=0)
    scene.create_ground_station('g', latitude_deg=0, longitude_deg=0)
    def establish(pair):
        return PhysicalOperation(stamp,'establish',pair,(BackendInstruction('veth.create',None,{'link_id':pair}),))
    ring = {('a','c'),('b','c'),('b','d'),('a','d')}
    extras = {('a','b'),('a','g'),('b','e')}
    end = stamp + timedelta(seconds=5)
    plan = PhysicalPlan(stamp, end, 'link','bpf','x',{'nodes':(), 'destinations':(), 'links':()},
        operations=tuple(establish(pair) for pair in sorted(ring | extras)))
    rep = RepeatedPlans([plan])
    zero = rep.zero(scene)
    assert set(zero['link']) == ring and zero['route'] == {}
    cold, = rep.cold(zero)
    assert {op.target for op in cold.initial_operations} == ring
    assert {op.target for op in cold.operations} == extras
    final, = rep.restart(rep.last, zero, end)
    assert {(op.target,op.kind) for op in final.operations} == {(pair,'withdraw') for pair in extras}
    assert final.start_time == end and all(op.timestamp == end for op in final.operations)
    resume, = rep.window(final.end_time,rep.difference(zero,rep.initial))
    assert {(op.target,op.kind) for op in resume.operations} == {(pair,'establish') for pair in extras}
    again, = rep.restart(zero,zero,final.end_time)
    assert not again.operations


def test_restart_releases_stale_port_before_reusing_a_recompiled_pair():
    from skyseed.pc.compiler import BackendInstruction, PhysicalOperation, PhysicalPlan
    stamp = datetime(2026,1,1,tzinfo=timezone.utc)
    pair = ('a','b')
    def interface(port):
        return (BackendInstruction('veth.create',None,{'link_id':pair,'port':port}),)
    plan = PhysicalPlan(stamp, stamp + timedelta(seconds=1), 'link','bpf','x',
                        {'nodes':(), 'links':(), 'destinations':()},
                        operations=(PhysicalOperation(stamp,'establish',pair,interface(7)),))
    rep = RepeatedPlans([plan])
    current = {'link':{pair:interface(3)},'route':{}}
    ops = rep.difference(current,rep.initial)['link']
    assert [op.kind for op in ops] == ['withdraw','establish']
    assert ops[0].instructions[-1].parameters['port'] == 3
    assert ops[1].instructions[0].parameters['port'] == 7
