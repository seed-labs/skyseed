"""Seam ② — where a packet goes and what label stack it carries.

For the current flat backbone (B0) every path is one hop, so this module looks
trivial.  It exists anyway because it is the **interface** the UT/GS code talks
to: when the backbone grows into B1/B2 (multi-hop LSRs), only the provider
changes, not the callers.

The return type already carries a label stack, so a future two-level path
(outer label selects the satellite, inner selects the terminal) needs no
signature change — the single-label case is just a stack of length one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class MplsPath:
    """First hop plus the label stack to push, outermost first."""

    egress: str
    next_hop: str | None
    labels: tuple[int, ...] = ()

    @property
    def stack_depth(self) -> int:
        return len(self.labels)


class RouteProvider(Protocol):
    """What the agents need from the routing layer."""

    def mpls_path(self, source: str, destination: str) -> MplsPath | None:
        """Return the path, or None when the destination is unreachable."""


@dataclass
class StaticGZRouter:
    """Shortest-path routing over a static topology.

    ``links[node][peer] = (egress_interface, peer_address)``.  ``labels`` maps a
    destination node to the label the ingress must push towards it; a node
    without a label is reached by plain IP (diagnostic case).
    """

    links: dict[str, dict[str, tuple[str, str]]] = field(default_factory=dict)
    labels: dict[str, int] = field(default_factory=dict)

    def neighbours(self, node: str) -> dict[str, tuple[str, str]]:
        return self.links.get(node, {})

    def mpls_path(self, source: str, destination: str) -> MplsPath | None:
        if source == destination:
            return MplsPath(egress="lo", next_hop=None)
        if source not in self.links:
            return None

        # Breadth-first search: the backbone is small and unweighted, and BFS
        # gives the fewest hops without needing link metrics.
        previous: dict[str, str] = {}
        seen = {source}
        queue = deque([source])
        while queue:
            node = queue.popleft()
            for peer in self.neighbours(node):
                if peer in seen:
                    continue
                seen.add(peer)
                previous[peer] = node
                if peer == destination:
                    return self._path_from(previous, source, destination)
                queue.append(peer)
        return None

    def _path_from(self, previous: dict[str, str], source: str,
                   destination: str) -> MplsPath:
        first_hop = destination
        while previous[first_hop] != source:
            first_hop = previous[first_hop]
        egress, peer_address = self.neighbours(source)[first_hop]
        label = self.labels.get(destination)
        return MplsPath(egress=egress, next_hop=peer_address,
                        labels=() if label is None else (label,))
