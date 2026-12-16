"""Static destination table for multi-destination / multi-homing scenarios.

A destination is an IPv4 prefix reached through one or more ground stations.
Each host record carries the GS and a static GS -> destination latency (ms):

    destinations:
      - name: echo-anchor
        prefix: 10.150.10.10/32
        hosts:
          - {gs: starlink-gateway-..., latency_ms: 5.0}

One host is single-homed; two or more hosts are multi-homed.  This module only
normalises and validates the configuration.  Ordering a destination's hosts
(by latency, then by the zone's candidate set and current ISL reachability) is
the P5-1 follow-up.
"""
from __future__ import annotations

import ipaddress


def validate_destinations(entries):
    """Return the canonical destination table; raise ValueError on bad input."""
    if not isinstance(entries, (list, tuple)):
        raise ValueError("destinations must be a list")
    table = []
    seen_prefixes = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError("destinations[{}] must be a mapping".format(index))
        try:
            network = ipaddress.ip_network(str(entry["prefix"]), strict=False)
        except KeyError as error:
            raise ValueError("destinations[{}] has no prefix".format(index)) from error
        except ValueError as error:
            raise ValueError("destinations[{}] prefix is invalid: {}".format(index, error)) from error
        prefix = str(network)
        if prefix in seen_prefixes:
            raise ValueError("destination prefix {} is listed twice".format(prefix))
        seen_prefixes.add(prefix)
        hosts = entry.get("hosts")
        if not isinstance(hosts, (list, tuple)) or not hosts:
            raise ValueError("destination {} must list at least one host".format(prefix))
        normalized_hosts = []
        seen_gs = set()
        for host in hosts:
            if not isinstance(host, dict):
                raise ValueError("destination {} host must be a mapping".format(prefix))
            gs = host.get("gs")
            if not isinstance(gs, str) or not gs:
                raise ValueError("destination {} host needs a gs id".format(prefix))
            if gs in seen_gs:
                raise ValueError("destination {} lists {} twice".format(prefix, gs))
            seen_gs.add(gs)
            try:
                latency = float(host["latency_ms"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(
                    "destination {} host {} needs a numeric latency_ms".format(prefix, gs)) from error
            if latency < 0:
                raise ValueError(
                    "destination {} host {} latency_ms must be non-negative".format(prefix, gs))
            normalized_hosts.append({"gs": gs, "latency_ms": latency})
        normalized_hosts.sort(key=lambda item: (item["latency_ms"], item["gs"]))
        name = str(entry.get("name") or prefix)
        table.append({
            "name": name,
            "prefix": prefix,
            "hosts": normalized_hosts,
            "multi_hosted": len(normalized_hosts) > 1,
        })
    return table


def latency_map(table):
    """Return ``{prefix: {gs: latency_ms}}`` for the later ordering step."""
    return {entry["prefix"]: {host["gs"]: host["latency_ms"]
                              for host in entry["hosts"]}
            for entry in table}


def order_destinations(table, candidates, reachable=None):
    """Order each destination's hosts by latency, filtered by candidate/reachable GSs."""
    candidates = set(candidates)
    allowed = candidates if reachable is None else set(reachable)
    return {entry["prefix"]: [host["gs"] for host in entry["hosts"]
                              if host["gs"] in candidates and host["gs"] in allowed]
            for entry in table}


def classification(table):
    """Count single- and multi-homed destinations for acceptance checks."""
    multi = [entry for entry in table if entry["multi_hosted"]]
    return {
        "total": len(table),
        "single_hosted": len(table) - len(multi),
        "multi_hosted": len(multi),
        "prefixes": [entry["prefix"] for entry in table],
        "multi_hosted_prefixes": [entry["prefix"] for entry in multi],
    }
