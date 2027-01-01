#!/usr/bin/env python3
"""Prepare or verify one Serendipity ingress change using local JSON snapshots."""

import argparse
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from uuid import UUID


HOST = "devhub-api.youngwon.me"
PATH = "^/api/devhub/lab/serendipity/ideas$"
LEGACY = "http://devhub-home-gateway.devhub.svc.cluster.local:80"
RELAY = "http://127.0.0.1:18081"


def require(condition):
    if not condition:
        raise ValueError("Unexpected or changed Tunnel configuration")


@dataclass(frozen=True)
class Snapshot:
    tunnel_id: str
    version: int
    config: dict


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def invalid_constant(_value):
    raise ValueError("Invalid JSON constant")


def load_snapshot(path):
    envelope = json.loads(Path(path).read_text(), object_pairs_hook=unique_object, parse_constant=invalid_constant)
    require(envelope["success"] is True and not envelope["errors"])
    result = envelope["result"]
    tunnel_id, version, config = (result[key] for key in ("tunnel_id", "version", "config"))
    require(result["source"] == "cloudflare" and str(UUID(tunnel_id)) == tunnel_id)
    require(type(version) is int and version >= 0 and type(config) is dict)
    return Snapshot(tunnel_id, version, config)


def could_match_host(hostname):
    if not hostname:
        return True
    hostname = hostname.casefold().rstrip(".")
    if "*" in hostname:
        suffix = hostname[2:] if hostname.startswith("*.") else hostname
        # An unsupported wildcard arrangement cannot prove non-overlap.
        return suffix == hostname or "*" in suffix or HOST.endswith("." + suffix) or HOST == suffix
    return hostname == HOST


def add_route(config):
    rules = config["ingress"]
    require(type(rules) is list and len(rules) >= 2)
    for rule in rules:
        require(type(rule) is dict and isinstance(rule.get("service"), str)
                and isinstance(rule.get("hostname", ""), str)
                and (rule.get("path") is None or isinstance(rule["path"], str))
                and rule["service"] != RELAY)
    require(rules[-1]["service"] == "http_status:404"
            and not rules[-1].get("hostname") and not rules[-1].get("path"))
    require(not any(rule.get("hostname") in (None, "", "*") and not rule.get("path")
                    for rule in rules[:-1]))
    broad = [index for index, rule in enumerate(rules)
             if rule.get("hostname") == HOST and not rule.get("path")]
    require(len(broad) == 1)
    index = broad[0]
    require(rules[index]["service"] == LEGACY)
    # Refuse even an earlier path rule if it could shadow this host. This
    # avoids pretending that Python's regex dialect can prove Go RE2 overlap.
    require(not any(could_match_host(rule.get("hostname")) for rule in rules[:index]))
    require(not any(rule.get("path") == PATH and could_match_host(rule.get("hostname"))
                    for rule in rules))
    origin_defaults = config.get("originRequest", {})
    require(type(origin_defaults) is dict and origin_defaults.get("httpHostHeader") in (None, ""))
    selected = deepcopy(rules[index])
    overrides = selected.get("originRequest", {})
    require(type(overrides) is dict and overrides.get("httpHostHeader") in (None, "", HOST))
    # Preserve route-specific settings, including Access, apart from the
    # original rule's Host override. The new route sends the request Host.
    overrides.pop("httpHostHeader", None)
    if not overrides:
        selected.pop("originRequest", None)
    selected.update(path=PATH, service=RELAY)
    wanted = deepcopy(config)
    wanted["ingress"].insert(index, selected)
    return wanted


def same_config(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def same_snapshot(left, right):
    return (left.tunnel_id == right.tunnel_id and left.version == right.version
            and same_config(left.config, right.config))


def plan(approved, current):
    require(same_snapshot(approved, current))
    return {"config": add_route(approved.config)}


def verify(before, after):
    require(after.tunnel_id == before.tunnel_id and after.version == before.version + 1)
    expected = add_route(before.config)
    if same_config(after.config, expected):
        return
    # The API can materialize an omitted originRequest as an empty object.
    # Only the newly inserted route may use the alternate representation.
    inserted = next(rule for rule in expected["ingress"] if rule["service"] == RELAY)
    require("originRequest" not in inserted)
    inserted["originRequest"] = {}
    require(same_config(after.config, expected))


def rollback(before, applied, current):
    verify(before, applied)
    verify(before, current)
    return {"config": deepcopy(before.config)}


def verify_rollback(before, applied, restored):
    verify(before, applied)
    require(restored.tunnel_id == before.tunnel_id and restored.version == applied.version + 1)
    require(same_config(restored.config, before.config))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("plan", "verify", "rollback", "verify-rollback"))
    parser.add_argument("baseline")
    parser.add_argument("observed")
    parser.add_argument("fresh", nargs="?")
    args = parser.parse_args()
    try:
        require(bool(args.fresh) == (args.phase in ("rollback", "verify-rollback")))
        before = load_snapshot(args.baseline)
        observed = load_snapshot(args.observed)
        if args.phase == "verify":
            verify(before, observed)
            print("Tunnel change verified")
            return 0
        if args.phase == "verify-rollback":
            verify_rollback(before, observed, load_snapshot(args.fresh))
            print("Tunnel rollback verified")
            return 0
        result = plan(before, observed) if args.phase == "plan" else rollback(before, observed, load_snapshot(args.fresh))
        print(json.dumps(result, indent=2))
    except (OSError, KeyError, TypeError, ValueError):
        print("Blocked: Tunnel snapshot, scope, version or configuration did not match", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
