"""Link selection that keeps the bootstrap satellite's anchor link alive.

The reference policy caps a ground station at four simultaneous ground links
ranked by elevation.  The bootstrap pair is chosen for the terminal, not for
the GS, so it can fall outside that top four even though the feeder is usable.
The control plane needs that one feeder from the first second: REGISTER has no
business address and can only travel UT -> satellite -> anchor.  This model
adds the bootstrap pair to the reference selection without changing the
capacity of any other link.
"""
from __future__ import annotations

from skyseed.pc.link import RetainFirstLinkSelectionModel


class AnchoredLinkSelection(RetainFirstLinkSelectionModel):
    def __init__(self, *, forced=(), **settings):
        super().__init__(**settings)
        self._forced = tuple(frozenset(pair) for pair in forced)

    def select_links(self, scene, timestamp, candidates):
        selected = list(super().select_links(scene, timestamp, candidates))
        if not self._forced:
            return tuple(selected)
        present = {frozenset(candidate.endpoints) for candidate in selected}
        for candidate in candidates:
            pair = frozenset(candidate.endpoints)
            if pair in self._forced and pair not in present and candidate.bidirectional:
                selected.append(candidate)
                present.add(pair)
        return tuple(selected)
