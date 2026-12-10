#!/usr/bin/env python3
"""Root-reviewed, dedicated pre-DNAT guard for the Devhub bridge NodePort."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

CONTROL = "100.113.82.40"
HOME = "100.74.36.29"
IFACE = "tailscale0"
PORT = 30881
TABLE = "devhub_bridge_guard"
PRIORITY = -150
SELF = Path(__file__).resolve()
INSTALLED = Path("/usr/local/sbin/devhub-bridge-firewall")
DIRECTORY = Path("/etc/devhub-bridge-guard")
RULES = DIRECTORY / "rules.nft"
FINGERPRINT = DIRECTORY / "table.sha256"
UNIT = Path("/etc/systemd/system/devhub-bridge-guard.service")
RULE_TEXT = SELF.with_name("devhub-bridge-guard.nft")
RULE_HASH = "2eb8a805b3c909230f0bf7a07a658f6d6f223dd1bb74b122b7586735f79b058b"
UNIT_TEXT = """[Unit]
Description=Devhub dedicated pre-DNAT NodePort guard
After=local-fs.target nftables.service ufw.service
Before=k3s.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/devhub-bridge-firewall activate
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""


def run(*args, capture=True):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None).stdout


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def value(tokens, option):
    try:
        return tokens[tokens.index(option) + 1]
    except (ValueError, IndexError):
        return None


def chains(text):
    result = {}
    for line in text.splitlines():
        if line.startswith("-A "):
            tokens = shlex.split(line)
            result.setdefault(tokens[1], []).append(tokens[2:])
    return result


def nodeport_path(rules, port, service, target_port):
    entries = [rule for rule in rules.get("KUBE-NODEPORTS", [])
               if value(rule, "--dport") == str(port)]
    if not entries:
        return None
    require(len(entries) == 1 and
            (value(entries[0], "--comment") or "").startswith(service),
            f"NodePort {port} is not the expected service; refusing changes.")
    target = value(entries[0], "-j")
    require(target and target.startswith("KUBE-"), f"Unknown NodePort {port} jump.")
    queue = [(target, ["KUBE-SERVICES", "KUBE-NODEPORTS", target])]
    visited = set()
    while queue:
        chain, path = queue.pop(0)
        if chain in visited:
            continue
        visited.add(chain)
        for rule in rules.get(chain, []):
            jump = value(rule, "-j")
            if jump == "DNAT":
                destination = value(rule, "--to-destination") or ""
                if destination.endswith(f":{target_port}"):
                    return " -> ".join(path + [f"DNAT :{target_port}"])
            elif jump in rules and jump not in visited:
                queue.append((jump, path + [jump]))
    raise RuntimeError(f"No expected DNAT :{target_port} found from NodePort {port}.")


def services():
    # Discover only service ports, not any credential/payload.
    items = json.loads(run("kubectl", "get", "services", "-A", "-o", "json"))["items"]
    assigned = [(obj["metadata"]["namespace"], obj["metadata"]["name"], p.get("nodePort"))
                for obj in items for p in obj["spec"].get("ports", []) if p.get("nodePort")]
    devhub = [obj["spec"] for obj in items
              if obj["metadata"]["namespace"] == "devhub" and obj["metadata"]["name"] == "devhub"]
    bridge = [obj["spec"] for obj in items
              if obj["metadata"]["namespace"] == "devhub" and obj["metadata"]["name"] == "devhub-bridge"]
    return assigned, devhub, bridge


def preflight(require_new_absent=False):
    require("nf_tables" in run("iptables", "--version"), "Expected iptables-nft backend; inspect host before proceeding.")
    interface = json.loads(run("ip", "-4", "-j", "addr", "show", "dev", IFACE))
    require(any(a.get("local") == HOME and a.get("prefixlen") == 32
                for obj in interface for a in obj.get("addr_info", [])),
            "Expected home Tailnet IPv4 address is not assigned to tailscale0.")
    route = json.loads(run("ip", "-4", "-j", "route", "get", CONTROL))[0]
    require(route.get("dev") == IFACE and route.get("prefsrc", route.get("src")) == HOME,
            "Expected control route/source was not found.")
    nat = chains(run("iptables-save", "-t", "nat"))
    for chain in ("PREROUTING", "OUTPUT"):
        require(any(value(r, "-j") == "KUBE-SERVICES" for r in nat.get(chain, [])),
                f"Actual {chain} -> KUBE-SERVICES path not found.")
    require(any(value(r, "-j") == "KUBE-NODEPORTS" and value(r, "--dst-type") == "LOCAL"
                for r in nat.get("KUBE-SERVICES", [])), "Actual local-destination NodePort jump not found.")
    nft_nat = json.loads(run("nft", "-j", "list", "table", "ip", "nat"))["nftables"]
    for hook in ("prerouting", "output"):
        candidates = [item["chain"] for item in nft_nat if "chain" in item
                      and item["chain"].get("hook") == hook and item["chain"].get("type") == "nat"]
        require(len(candidates) == 1 and candidates[0]["prio"] == -100 and PRIORITY < candidates[0]["prio"],
                f"Expected kube-proxy {hook} dstnat priority -100 not found.")
    legacy = nodeport_path(nat, 30880, "devhub/devhub:", 8080)
    bridge = nodeport_path(nat, PORT, "devhub/devhub-bridge:", 8443)
    assigned, devhub_specs, bridge_specs = services()
    require(len(devhub_specs) == 1 and any(p.get("port") == 8080 for p in devhub_specs[0].get("ports", [])),
            "Expected devhub service port metadata does not match.")
    legacy_owners = [entry for entry in assigned if entry[2] == 30880]
    if legacy:
        require(legacy_owners == [("devhub", "devhub", 30880)] and devhub_specs[0].get("type") == "NodePort",
                "Legacy Devhub NodePort metadata does not match.")
    else:
        require(not require_new_absent and not legacy_owners and devhub_specs[0].get("type") == "ClusterIP",
                "Legacy path missing outside the verified post-cutover ClusterIP state.")
    new = [entry for entry in assigned if entry[2] == PORT]
    require(not new or new == [("devhub", "devhub-bridge", PORT)], "NodePort 30881 is assigned to an unexpected service.")
    if require_new_absent:
        require(not new and not bridge and not bridge_specs,
                "30881 already exists; stage the guard before creating the bridge Service.")
        require(not run("ss", "-H", "-ltn", "sport = :30881").strip(),
                "Existing host listener owns TCP 30881; refusing to affect it.")
        require(not any(value(r, "--dport") == str(PORT) for rules in nat.values() for r in rules),
                "Unexpected existing NAT rule matches 30881; inspect before applying.")
    if bridge_specs:
        require(len(bridge_specs) == 1 and bridge_specs[0].get("type") == "NodePort" and
                bridge_specs[0].get("externalTrafficPolicy") == "Local" and
                any(p.get("port") == 8443 and p.get("nodePort") == PORT for p in bridge_specs[0].get("ports", [])),
                "Bridge Service is not the expected source-preserving NodePort Local contract.")
    require(bool(new) == bool(bridge) == bool(bridge_specs), "Bridge Service and actual NodePort DNAT do not agree.")
    print(f"Confirmed {IFACE} {HOME}/32, route to {CONTROL}; iptables-nft, nat hooks -100.")
    print("Legacy 30880:", legacy or "removed (Devhub ClusterIP post-cutover)")
    print("Bridge 30881:", bridge or "not programmed (expected before bridge sync)")
    filter_rules = chains(run("iptables-save", "-t", "filter"))
    print("Existing FORWARD jump order:", " -> ".join(filter(None, (value(r, "-j") for r in filter_rules.get("FORWARD", [])))))
    ufw_status = run("ufw", "status").splitlines()[0]
    require(ufw_status == "Status: active", "Existing UFW is no longer active; review before proceeding.")
    print("UFW:", ufw_status)
    return new


def rule_file():
    path = RULES if SELF == INSTALLED else RULE_TEXT
    require(path.is_file() and not path.is_symlink(), "Reviewed rule file missing or a symlink.")
    require(hashlib.sha256(path.read_bytes()).hexdigest() == RULE_HASH, "Reviewed rule file digest mismatch.")
    return path


def table_json():
    p = subprocess.run(["nft", "-j", "list", "table", "inet", TABLE],
                       text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        # A missing table is distinguishable from an inaccessible/broken nft API.
        names = json.loads(run("nft", "-j", "list", "tables"))["nftables"]
        require(not any(i.get("table", {}).get("family") == "inet" and
                        i.get("table", {}).get("name") == TABLE for i in names),
                "Guard table exists but could not be inspected.")
        return None
    return json.loads(p.stdout)["nftables"]


def table_digest(table):
    def strip(item):
        if isinstance(item, list):
            return [strip(x) for x in item if not (isinstance(x, dict) and "metainfo" in x)]
        if isinstance(item, dict):
            return {key: ({} if key == "counter" else strip(val))
                    for key, val in item.items() if key not in ("handle", "index")}
        return item
    return hashlib.sha256(json.dumps(strip(table), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verified_table():
    table = table_json()
    require(table is not None and FINGERPRINT.is_file() and not FINGERPRINT.is_symlink(),
            "Installed guard table/fingerprint missing.")
    require(FINGERPRINT.read_text().strip() == table_digest(table), "Guard table differs from recorded reviewed rules.")
    return table


def print_counters(table):
    for item in table:
        rule = item.get("rule")
        if not rule:
            continue
        counters = [e["counter"] for e in rule.get("expr", []) if "counter" in e]
        print(rule.get("comment", rule["chain"]), counters)


def write_new(path, data, mode):
    require(not path.is_symlink(), f"Refusing symlink {path}")
    if path.exists():
        require(path.is_file() and path.read_bytes() == data, f"Existing {path} differs; refusing overwrite.")
        require(path.stat().st_uid == 0 and path.stat().st_mode & 0o777 == mode,
                f"Existing {path} ownership/mode differs.")
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(data)


def activate():
    path = rule_file()
    if table_json() is not None:
        verified_table()
        return
    run("nft", "-c", "-f", str(path), capture=False)
    run("nft", "-f", str(path), capture=False)
    table = table_json()
    require(table is not None, "Guard table was not created.")
    write_new(FINGERPRINT, (table_digest(table) + "\n").encode(), 0o600)
    verified_table()


def apply():
    preflight(require_new_absent=True)
    path = rule_file()
    if table_json() is not None:
        verified_table()
    else:
        run("nft", "-c", "-f", str(path), capture=False)
    require(not DIRECTORY.is_symlink(), "Refusing symlink installation directory.")
    DIRECTORY.mkdir(mode=0o700, exist_ok=True)
    require(DIRECTORY.stat().st_uid == 0 and DIRECTORY.stat().st_mode & 0o777 == 0o700,
            "Unexpected guard directory owner/mode.")
    write_new(INSTALLED, SELF.read_bytes(), 0o755)
    write_new(RULES, path.read_bytes(), 0o600)
    write_new(UNIT, UNIT_TEXT.encode(), 0o644)
    # Activate first, then persist. No reload or flush of UFW/k3s/other tables.
    run(str(INSTALLED), "activate", capture=False)
    run("systemctl", "daemon-reload", capture=False)
    run("systemctl", "enable", "--now", UNIT.name, capture=False)
    verify()


def verify():
    preflight()
    table = verified_table()
    require(run("systemctl", "is-enabled", UNIT.name).strip() == "enabled", "Guard boot unit not enabled.")
    require(run("systemctl", "is-active", UNIT.name).strip() == "active", "Guard boot unit not active.")
    print_counters(table)
    print("Guard verified; recheck after firewall reload or reboot. Allowed traffic still traverses existing UFW/k3s rules.")


def rollback():
    # Refuse removal if a service still owns 30881, even if NAT rules are temporarily absent.
    require(not any(entry[2] == PORT for entry in services()[0]),
            "Refusing rollback while any Service owns 30881; remove bridge Service first.")
    nat = chains(run("iptables-save", "-t", "nat"))
    require(not any(value(r, "--dport") == str(PORT) for r in nat.get("KUBE-NODEPORTS", [])),
            "Refusing rollback while NodePort 30881 is programmed.")
    if table_json() is not None:
        verified_table()
    if UNIT.exists():
        require(not UNIT.is_symlink() and UNIT.read_bytes() == UNIT_TEXT.encode(), "Unexpected unit file; refusing removal.")
    if INSTALLED.exists():
        require(not INSTALLED.is_symlink() and INSTALLED.read_bytes() == SELF.read_bytes(), "Unexpected installed script.")
    if RULES.exists():
        require(not RULES.is_symlink() and hashlib.sha256(RULES.read_bytes()).hexdigest() == RULE_HASH,
                "Unexpected installed rules.")
    if UNIT.exists():
        run("systemctl", "disable", "--now", UNIT.name, capture=False)
    if table_json() is not None:
        run("nft", "delete", "table", "inet", TABLE, capture=False)
    for path in (UNIT, INSTALLED, RULES, FINGERPRINT):
        if path.exists():
            require(not path.is_symlink(), f"Refusing symlink {path}")
            path.unlink()
    if DIRECTORY.exists():
        DIRECTORY.rmdir()
    run("systemctl", "daemon-reload", capture=False)
    print("Removed only dedicated guard table/unit/files; existing firewall untouched.")


def main():
    require(os.geteuid() == 0, "Run with sudo in the authenticated home-server session.")
    require(len(sys.argv) == 2 and sys.argv[1] in ("check", "apply", "verify", "rollback", "activate"),
            "Usage: devhub-bridge-firewall.py check|apply|verify|rollback")
    action = sys.argv[1]
    if action == "check":
        preflight(require_new_absent=True)
        path = rule_file()
        if table_json() is None:
            run("nft", "-c", "-f", str(path), capture=False)
            print("Kernel rule syntax checked; no firewall changes.")
        else:
            verified_table()
            print("Existing reviewed guard verified; no firewall changes.")
    elif action == "activate":
        require(SELF == INSTALLED, "activate is reserved for the installed root-owned script.")
        activate()
    else:
        globals()[action]()


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        sys.exit(1)
