#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
# Isolated disposable Linux network namespace; never uses the real home node.
image=devhub-firewall-test:ubuntu-24.04
docker build -t "$image" - <<'DOCKERFILE'
FROM ubuntu:24.04
RUN apt-get update -qq && apt-get install -y --no-install-recommends iproute2 nftables iptables python3 wget >/dev/null && rm -rf /var/lib/apt/lists/*
DOCKERFILE
docker run --rm --privileged --network none \
  -v "$PWD/scripts/devhub-bridge-guard.nft:/devhub-bridge-guard.nft:ro" \
  -v "$PWD/scripts/devhub-bridge-firewall.py:/devhub-bridge-firewall.py:ro" \
  --entrypoint sh "$image" -ec '
    ip link set lo up
    ip netns add ts
    ip netns add lan
    ip netns add pod
    for ns in ts lan pod; do ip netns exec "$ns" ip link set lo up; done
    ip link add tailscale0 type veth peer name peer0
    ip link set peer0 netns ts
    ip addr add 100.74.36.29/32 dev tailscale0
    ip link set tailscale0 up
    ip netns exec ts ip addr add 100.113.82.40/32 dev peer0
    ip netns exec ts ip addr add 100.122.207.38/32 dev peer0
    ip netns exec ts ip link set peer0 up
    ip netns exec ts ip route add 100.74.36.29/32 dev peer0 src 100.113.82.40
    ip route add 100.113.82.40/32 dev tailscale0 src 100.74.36.29
    ip route add 100.122.207.38/32 dev tailscale0

    ip link add lan0 type veth peer name peer0
    ip link set peer0 netns lan
    ip addr add 172.30.1.43/24 dev lan0
    ip link set lan0 up
    ip netns exec lan ip addr add 172.30.1.99/24 dev peer0
    ip netns exec lan ip link set peer0 up

    ip link add cni0 type veth peer name peer0
    ip link set peer0 netns pod
    ip addr add 10.42.0.1/24 dev cni0
    ip link set cni0 up
    ip netns exec pod ip addr add 10.42.0.2/24 dev peer0
    ip netns exec pod ip link set peer0 up
    ip netns exec pod ip route add default via 10.42.0.1
    sysctl -w net.ipv4.ip_forward=1 >/dev/null
    mkdir /tmp/mock
    echo bridge-ok >/tmp/mock/index.html
    ip netns exec pod python3 -m http.server 8443 --bind 0.0.0.0 --directory /tmp/mock >/dev/null &
    ip netns exec pod python3 -m http.server 8080 --bind 0.0.0.0 --directory /tmp/mock >/dev/null &
    for i in $(seq 1 10); do
      listeners=$(ip netns exec pod ss -ltn)
      if echo "$listeners" | grep -q ":8443" && echo "$listeners" | grep -q ":8080"; then break; fi
      sleep 1
    done
    echo "$listeners" | grep -q ":8443"
    echo "$listeners" | grep -q ":8080"

    # Model actual kube-proxy iptables DNAT path in a disposable namespace.
    iptables -t nat -N KUBE-SERVICES
    iptables -t nat -N KUBE-NODEPORTS
    iptables -t nat -N KUBE-EXT-LEGACY
    iptables -t nat -N KUBE-EXT-BRIDGE
    iptables -t nat -A PREROUTING -j KUBE-SERVICES
    iptables -t nat -A OUTPUT -j KUBE-SERVICES
    iptables -t nat -A KUBE-SERVICES -m addrtype --dst-type LOCAL -j KUBE-NODEPORTS
    iptables -t nat -A KUBE-NODEPORTS -p tcp --dport 30880 -m comment --comment "devhub/devhub:http" -j KUBE-EXT-LEGACY
    iptables -t nat -A KUBE-EXT-LEGACY -p tcp -j DNAT --to-destination 10.42.0.2:8080
    iptables -t filter -L >/dev/null
    # Mock only Kubernetes/UFW status; preflight reads actual simulated kernel chains.
    printf "%s\n" "#!/bin/sh" "cat /tmp/services.json" >/usr/local/bin/kubectl
    python3 -c "import json; print(json.dumps(dict(items=[dict(metadata=dict(namespace=\"devhub\",name=\"devhub\"),spec=dict(type=\"NodePort\",ports=[dict(port=8080,nodePort=30880)]))])))" >/tmp/services.json
    printf "%s\n" "#!/bin/sh" "echo Status: active" >/usr/local/bin/ufw
    printf "%s\n" "#!/bin/sh" "case \$1 in is-enabled) echo enabled;; is-active) echo active;; esac" >/usr/local/bin/systemctl
    chmod +x /usr/local/bin/kubectl /usr/local/bin/ufw /usr/local/bin/systemctl
    python3 /devhub-bridge-firewall.py check
    python3 /devhub-bridge-firewall.py apply
    iptables -t nat -A KUBE-NODEPORTS -p tcp --dport 30881 -m comment --comment "devhub/devhub-bridge:mtls" -j KUBE-EXT-BRIDGE
    iptables -t nat -A KUBE-EXT-BRIDGE -p tcp -j DNAT --to-destination 10.42.0.2:8443
    python3 -c "import json; print(json.dumps(dict(items=[dict(metadata=dict(namespace=\"devhub\",name=\"devhub\"),spec=dict(type=\"NodePort\",ports=[dict(port=8080,nodePort=30880)])),dict(metadata=dict(namespace=\"devhub\",name=\"devhub-bridge\"),spec=dict(type=\"NodePort\",externalTrafficPolicy=\"Local\",ports=[dict(port=8443,nodePort=30881)]))])))" >/tmp/services.json

    expect_ok() {
      if ! test "$(ip netns exec "$1" wget --tries=1 -T 3 -qO- "http://$2/")" = bridge-ok; then
        ip netns exec "$1" wget --tries=1 -T 3 -SO- "http://$2/" || true
        nft list table inet devhub_bridge_guard
        iptables -t nat -nvL
        iptables -nvL FORWARD
        ip netns exec pod ss -ltn
        exit 1
      fi
    }
    expect_drop() {
      if ip netns exec "$1" wget --tries=1 -T 2 -qO- "http://$2/" 2>/dev/null; then
        echo "unexpected allowed connection" >&2; exit 1
      fi
    }
    expect_ok ts 100.74.36.29:30881
    expect_ok ts 100.74.36.29:30880
    ip netns exec ts ip route replace 100.74.36.29/32 dev peer0 src 100.122.207.38
    expect_drop ts 100.74.36.29:30881
    expect_ok ts 100.74.36.29:30880
    expect_drop lan 172.30.1.43:30881
    expect_ok lan 172.30.1.43:30880
    if wget --tries=1 -T 2 -qO- http://100.74.36.29:30881/ 2>/dev/null; then
      echo "unexpected allowed host-local connection" >&2; exit 1
    fi
    test "$(wget --tries=1 -T 3 -qO- http://100.74.36.29:30880/)" = bridge-ok
    python3 /devhub-bridge-firewall.py verify
    # Verification remains usable after the expected final ClusterIP cutover.
    iptables -t nat -D KUBE-NODEPORTS -p tcp --dport 30880 -m comment --comment "devhub/devhub:http" -j KUBE-EXT-LEGACY
    python3 -c "import json; print(json.dumps(dict(items=[dict(metadata=dict(namespace=\"devhub\",name=\"devhub\"),spec=dict(type=\"ClusterIP\",ports=[dict(port=8080)])),dict(metadata=dict(namespace=\"devhub\",name=\"devhub-bridge\"),spec=dict(type=\"NodePort\",externalTrafficPolicy=\"Local\",ports=[dict(port=8443,nodePort=30881)]))])))" >/tmp/services.json
    python3 /devhub-bridge-firewall.py verify
    iptables -t nat -A KUBE-NODEPORTS -p tcp --dport 30880 -m comment --comment "devhub/devhub:http" -j KUBE-EXT-LEGACY
    if python3 /devhub-bridge-firewall.py rollback; then
      echo "rollback should refuse while a Service owns 30881" >&2; exit 1
    fi
    iptables -t nat -D KUBE-NODEPORTS -p tcp --dport 30881 -m comment --comment "devhub/devhub-bridge:mtls" -j KUBE-EXT-BRIDGE
    python3 -c "import json; print(json.dumps(dict(items=[dict(metadata=dict(namespace=\"devhub\",name=\"devhub\"),spec=dict(type=\"NodePort\",ports=[dict(port=8080,nodePort=30880)]))])))" >/tmp/services.json
    python3 /devhub-bridge-firewall.py rollback
    iptables -t nat -A KUBE-NODEPORTS -p tcp --dport 30881 -m comment --comment "devhub/devhub-bridge:mtls" -j KUBE-EXT-BRIDGE
    expect_ok lan 172.30.1.43:30881
    expect_ok lan 172.30.1.43:30880
    echo "Isolated pre-DNAT firewall, legacy path preservation and rollback passed."
  '
