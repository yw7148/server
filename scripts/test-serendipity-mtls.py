#!/usr/bin/env python3
"""Verify inactive GitOps stages, the offline Tunnel plan and synthetic TLS fixtures."""

from copy import deepcopy
import json
from pathlib import Path
import re
import runpy
import shutil
import socket
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
PREPARE = ROOT / "apps/devhub-home/prepare/serendipity"
MTLS = PREPARE / "mtls"
TUNNEL = runpy.run_path(str(MTLS / "tunnel-config.py"))
ROLE = "devhub.youngwon.me/serendipity-mtls"
IMAGE = "serendipity.invalid/gateway"
GATEWAY = "devhub-home-gateway"
CLOUDFLARED = "devhub-cloudflared"
HOP_ONE_SERVER = "serendipity-gateway.devhub.svc.cluster.local"
HOP_ONE_CLIENT = "serendipity-relay.devhub.svc.cluster.local"
HOP_TWO_SERVER = "serendipity-web.devhub.svc.cluster.local"
HOP_TWO_CLIENT = "serendipity-gateway-client.devhub.svc.cluster.local"
REQUEST_TARGET = "/api/devhub/lab/serendipity/ideas"


def render(relative):
    command = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]
    return subprocess.check_output([*command, str(ROOT / relative)])


def documents(relative):
    raw = subprocess.check_output(
        ["ruby", "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.load_stream(STDIN.read))"],
        input=render(relative),
    )
    return {(obj["kind"], obj["metadata"]["name"]): obj for obj in json.loads(raw)}


def pod(obj):
    return obj["spec"]["template"]


def labels(obj):
    return pod(obj)["metadata"]["labels"]


def containers(obj):
    return {c["name"]: c for c in pod(obj)["spec"]["containers"]}


def matches(selector, candidate):
    return all(candidate.get(key) == value for key, value in selector.items())


class GitOps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ethos = documents("apps/devhub-home/overlays/ethos-preparation")
        cls.network = documents(MTLS / "01-network")
        cls.gateway = documents(MTLS / "02-gateway")
        cls.relay = documents(MTLS / "03-relay")

    def test_network_stage_preserves_every_existing_resource(self):
        self.assertEqual({k: self.network[k] for k in self.ethos}, self.ethos)
        self.assertEqual(self.network.keys() - self.ethos.keys(), {
            ("Service", "serendipity-gateway"),
            ("NetworkPolicy", "serendipity-relay-to-gateway"),
            ("NetworkPolicy", "serendipity-gateway-from-relay"),
            ("NetworkPolicy", "serendipity-web-from-gateway"),
        })
        service = self.network["Service", "serendipity-gateway"]
        self.assertEqual(service["metadata"]["namespace"], "devhub")
        self.assertEqual(service["spec"]["type"], "ClusterIP")
        self.assertEqual(service["spec"]["ports"], [{"name": "mtls", "port": 8443, "protocol": "TCP", "targetPort": 8443}])
        self.assertFalse(matches(service["spec"]["selector"], labels(self.ethos["Deployment", GATEWAY])))
        self.assertTrue(matches(service["spec"]["selector"], labels(self.gateway["Deployment", GATEWAY])))
        for directory in ("argocd", "apps/devhub-home/overlays/prod", "apps/devhub-home/overlays/ethos-preparation",
                          PREPARE / "gateway"):
            self.assertNotIn(b"serendipity-mtls", render(directory))

    def test_only_expected_deployments_change_and_legacy_ports_and_probes_remain(self):
        gateway_key, tunnel_key = ("Deployment", GATEWAY), ("Deployment", CLOUDFLARED)
        self.assertEqual({k for k in self.network if self.network[k] != self.gateway[k]}, {gateway_key})
        self.assertEqual({k for k in self.gateway if self.gateway[k] != self.relay[k]}, {tunnel_key})
        for stage in (self.network, self.gateway, self.relay):
            self.assertEqual(stage.keys(), self.network.keys())
        old_gateway = containers(self.ethos[gateway_key])["gateway"]
        runtime = containers(self.gateway[gateway_key])["gateway"]
        self.assertEqual(runtime["readinessProbe"], old_gateway["readinessProbe"])
        self.assertEqual(runtime["securityContext"], old_gateway["securityContext"])
        self.assertTrue(all(entry in runtime["env"] for entry in old_gateway["env"]))
        self.assertTrue(all(port in runtime["ports"] for port in old_gateway["ports"]))
        self.assertEqual(containers(self.relay[tunnel_key])["cloudflared"], containers(self.ethos[tunnel_key])["cloudflared"])
        for key in (gateway_key, tunnel_key):
            self.assertEqual(self.relay[key]["spec"]["strategy"]["rollingUpdate"], {"maxSurge": 1, "maxUnavailable": 0})

    def test_role_image_and_read_only_mounts(self):
        gateway = self.relay["Deployment", GATEWAY]
        cloudflared = self.relay["Deployment", CLOUDFLARED]
        for obj, name, role, sides in (
            (gateway, "gateway", "gateway", ("ingress", "egress")),
            (cloudflared, "serendipity-relay", "relay", ("egress",)),
        ):
            spec = pod(obj)["spec"]
            container = containers(obj)[name]
            self.assertEqual(labels(obj)[ROLE], role)
            self.assertEqual(container["image"], IMAGE)
            env = {item["name"]: item for item in container["env"]}
            self.assertEqual(env["SERENDIPITY_MTLS_ROLE"]["value"], role)
            if role == "relay":
                self.assertEqual(set(env), {"SERENDIPITY_MTLS_ROLE"})
                self.assertNotIn("ports", container)
                self.assertNotIn("readinessProbe", container)
                self.assertNotIn("volumeMounts", containers(obj)["cloudflared"])
            else:
                key = env["DEVHUB_SERENDIPITY_CLIENT_KEY"]["valueFrom"]["secretKeyRef"]
                self.assertEqual(key, {"name": "serendipity-client-key-approval-required",
                                       "key": "DEVHUB_SERENDIPITY_CLIENT_KEY"})
            self.assertFalse(spec["automountServiceAccountToken"])
            self.assertFalse(spec["enableServiceLinks"])
            self.assertNotIn("hostAliases", spec)
            self.assertFalse(spec.get("hostNetwork", False))
            self.assertEqual(spec["securityContext"]["fsGroup"], 10000)
            self.assertEqual(container["volumeMounts"], [
                {"name": f"serendipity-{role}-{side}", "mountPath": f"/run/serendipity/tls/{side}", "readOnly": True}
                for side in sides
            ])
            mounted = {item["name"]: item["secret"] for item in spec["volumes"]}
            for side in sides:
                name = f"serendipity-{role}-{side}"
                self.assertEqual(mounted[name], {"secretName": name, "defaultMode": 0o440,
                                 "items": [{"key": field, "path": field} for field in ("ca.crt", "tls.crt", "tls.key")]})

    def test_network_rules_allow_only_role_pairs_and_8443(self):
        gateway_labels = {"app.kubernetes.io/name": GATEWAY, ROLE: "gateway"}
        relay_labels = {"app.kubernetes.io/name": CLOUDFLARED, ROLE: "relay"}
        web_labels = {"app": "devhub", "devhub.youngwon.me/auth-mode": "gateway", ROLE: "web"}
        for name, direction, peer_field, selected, peer in (
            ("serendipity-relay-to-gateway", "egress", "to", relay_labels, gateway_labels),
            ("serendipity-gateway-from-relay", "ingress", "from", gateway_labels, relay_labels),
            ("serendipity-web-from-gateway", "ingress", "from", web_labels, gateway_labels),
        ):
            obj = self.network["NetworkPolicy", name]
            self.assertEqual(obj["metadata"]["namespace"], "devhub")
            self.assertEqual(obj["spec"], {
                "podSelector": {"matchLabels": selected}, "policyTypes": [direction.title()],
                direction: [{peer_field: [{"podSelector": {"matchLabels": peer}}],
                             "ports": [{"protocol": "TCP", "port": 8443}]}],
            })
            self.assertFalse(matches(selected, {key: value for key, value in selected.items() if key != ROLE}))

    def test_operator_overlay_pins_the_same_digest_for_both_roles(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / "apps/devhub-home", root / "devhub-home")
            digest = "sha256:" + "1" * 64
            (root / "kustomization.yaml").write_text(json.dumps({
                "apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
                "resources": ["devhub-home/prepare/serendipity/mtls/03-relay"],
                "images": [{"name": IMAGE, "newName": "yw7148/gateway-server", "digest": digest}],
                "patches": [{"patch": json.dumps({
                    "apiVersion": "apps/v1", "kind": "Deployment",
                    "metadata": {"name": GATEWAY, "namespace": "devhub"},
                    "spec": {"template": {"spec": {"containers": [{"name": "gateway", "env": [{
                        "name": "DEVHUB_SERENDIPITY_CLIENT_KEY",
                        "valueFrom": {"secretKeyRef": {"name": "fixture-gateway-key", "key": "fixture-field"}},
                    }]}]}}},
                })}],
            }))
            result = documents(root)
            for deployment, container in ((GATEWAY, "gateway"), (CLOUDFLARED, "serendipity-relay")):
                self.assertEqual(containers(result["Deployment", deployment])[container]["image"],
                                 f"yw7148/gateway-server@{digest}")
            gateway_vars = containers(result["Deployment", GATEWAY])["gateway"]["env"]
            self.assertIn({"name": "DEVHUB_SERENDIPITY_CLIENT_KEY",
                           "valueFrom": {"secretKeyRef": {"name": "fixture-gateway-key", "key": "fixture-field"}}},
                          gateway_vars)
            self.assertEqual(containers(result["Deployment", CLOUDFLARED])["serendipity-relay"]["env"],
                             [{"name": "SERENDIPITY_MTLS_ROLE", "value": "relay"}])


class Tunnel(unittest.TestCase):
    def setUp(self):
        self.id = "10000000-0000-4000-8000-000000000001"
        self.baseline = {
            "originRequest": {"connectTimeout": "12s"},
            "warp-routing": {"enabled": False},
            "ingress": [
                {"hostname": "fixture.invalid", "service": "http_status:451"},
                {"hostname": TUNNEL["HOST"], "service": TUNNEL["LEGACY"],
                 "originRequest": {"httpHostHeader": TUNNEL["HOST"], "access": {"required": True}}},
                {"service": "http_status:404"},
            ],
        }

    def snapshot(self, config=None, version=41):
        return TUNNEL["Snapshot"](self.id, version, self.baseline if config is None else config)

    def test_adds_one_exact_rule_without_losing_access_or_rewriting_host(self):
        base = self.snapshot()
        changed = TUNNEL["plan"](base, self.snapshot(deepcopy(self.baseline)))["config"]
        rule = {"hostname": TUNNEL["HOST"], "path": "^/api/devhub/lab/serendipity/ideas$",
                "service": "http://127.0.0.1:18081", "originRequest": {"access": {"required": True}}}
        self.assertEqual(changed["ingress"], [self.baseline["ingress"][0], rule, *self.baseline["ingress"][1:]])
        self.assertEqual({k: v for k, v in changed.items() if k != "ingress"},
                         {k: v for k, v in self.baseline.items() if k != "ingress"})
        for path in (REQUEST_TARGET + "/", REQUEST_TARGET + "suffix", "/prefix" + REQUEST_TARGET):
            self.assertIsNone(re.fullmatch(rule["path"], path))
        self.assertIsNotNone(re.fullmatch(rule["path"], REQUEST_TARGET))
        applied = self.snapshot(changed, 42)
        self.assertEqual(TUNNEL["rollback"](base, applied, self.snapshot(deepcopy(changed), 42)),
                         {"config": self.baseline})
        TUNNEL["verify_rollback"](base, applied, self.snapshot(deepcopy(self.baseline), 43))

    def test_empty_origin_request_equivalence_is_limited_to_the_inserted_rule(self):
        baseline = deepcopy(self.baseline)
        baseline["ingress"][1]["originRequest"].pop("access")
        baseline["ingress"][-1]["originRequest"] = {}
        before = self.snapshot(baseline)
        planned = TUNNEL["plan"](before, before)["config"]
        self.assertNotIn("originRequest", planned["ingress"][1])
        self.assertEqual(planned["ingress"][2:], baseline["ingress"][1:])
        materialized = deepcopy(planned)
        materialized["ingress"][1]["originRequest"] = {}
        omits, empty = (self.snapshot(config, 42) for config in (planned, materialized))
        TUNNEL["verify"](before, empty)
        for recorded, fresh in ((omits, empty), (empty, omits), (empty, empty)):
            candidate = TUNNEL["rollback"](before, recorded, fresh)
            self.assertEqual(candidate, {"config": baseline})
            TUNNEL["verify_rollback"](before, recorded, self.snapshot(candidate["config"], 43))

        # No normalization of the original rules, defaults or restored baseline.
        for alter in (
            lambda c: c["ingress"][0].update(originRequest={}),
            lambda c: c["ingress"][1].update(originRequest=None),
            lambda c: c["ingress"][1].update(originRequest=[]),
            lambda c: c["ingress"][1].update(originRequest={"httpHostHeader": TUNNEL["HOST"]}),
            lambda c: c["ingress"][1].update(unexpected=True),
            lambda c: c["ingress"][2].pop("originRequest"),
            lambda c: c["ingress"][-1].pop("originRequest"),
            lambda c: c["originRequest"].update(connectTimeout="13s"),
        ):
            changed = deepcopy(materialized)
            alter(changed)
            self.assertNotEqual(changed, materialized)
            with self.assertRaises(ValueError):
                TUNNEL["verify"](before, self.snapshot(changed, 42))
            with self.assertRaises(ValueError):
                TUNNEL["rollback"](before, empty, self.snapshot(changed, 42))
        with self.assertRaises(ValueError):
            TUNNEL["rollback"](before, empty, self.snapshot(materialized, 43))
        restore_drift = deepcopy(baseline)
        restore_drift["ingress"][-1].pop("originRequest")
        with self.assertRaises(ValueError):
            TUNNEL["verify_rollback"](before, empty, self.snapshot(restore_drift, 43))
        self.assertEqual(materialized["ingress"][1]["originRequest"], {})
        self.assertNotIn("originRequest", planned["ingress"][1])

    def test_nonempty_origin_request_cannot_be_dropped_or_normalized(self):
        before = self.snapshot()
        planned = TUNNEL["plan"](before, before)["config"]
        expected = self.snapshot(planned, 42)
        self.assertEqual(planned["ingress"][1]["originRequest"], {"access": {"required": True}})
        for override in ({}, {"access": {}}, {"access": {"required": False}}):
            changed = deepcopy(planned)
            changed["ingress"][1]["originRequest"] = override
            with self.assertRaises(ValueError):
                TUNNEL["verify"](before, self.snapshot(changed, 42))
            with self.assertRaises(ValueError):
                TUNNEL["rollback"](before, expected, self.snapshot(changed, 42))

    def test_refuses_drift_versions_or_unexpected_hosts_and_origins(self):
        before = self.snapshot()
        changed = TUNNEL["plan"](before, before)["config"]
        applied = self.snapshot(changed, 42)
        for current in (self.snapshot(version=42), self.snapshot({**self.baseline, "other": 1})):
            with self.assertRaises(ValueError):
                TUNNEL["plan"](before, current)
        for current in (self.snapshot(changed, 43), self.snapshot({**changed, "other": 1}, 42)):
            with self.assertRaises(ValueError):
                TUNNEL["rollback"](before, applied, current)
        for restored in (self.snapshot(version=44), self.snapshot(changed, 43)):
            with self.assertRaises(ValueError):
                TUNNEL["verify_rollback"](before, applied, restored)
        for edit in (
            lambda c: c["ingress"].insert(0, {"hostname": "*.youngwon.me", "service": "http_status:403"}),
            lambda c: c["ingress"].insert(0, {"hostname": TUNNEL["HOST"], "path": "^/.*", "service": "http_status:403"}),
            lambda c: c["ingress"].insert(2, deepcopy(c["ingress"][1])),
            lambda c: c["ingress"][1].update(service="http_status:400"),
            lambda c: c["ingress"][1]["originRequest"].update(httpHostHeader="another.invalid"),
            lambda c: c["originRequest"].update(httpHostHeader=TUNNEL["HOST"]),
            lambda c: c["ingress"].pop(),
            lambda c: c["ingress"][-1].update(service="http_status:200"),
            lambda c: c["ingress"][-1].update(hostname="fixture.invalid"),
            lambda c: c["ingress"].insert(2, {"service": "http_status:403"}),
        ):
            fixture = deepcopy(self.baseline)
            edit(fixture)
            with self.assertRaises(ValueError):
                TUNNEL["add_route"](fixture)

    def test_cli_fails_without_emitting_configuration_for_changed_snapshot(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, version in (("before", 41), ("fresh", 42)):
                (root / name).write_text(json.dumps({"success": True, "errors": [], "result": {
                    "source": "cloudflare", "tunnel_id": self.id, "version": version, "config": self.baseline,
                }}))
            outcome = subprocess.run(
                ["python3", str(MTLS / "tunnel-config.py"), "plan", str(root / "before"), str(root / "fresh")],
                capture_output=True,
            )
            self.assertEqual(outcome.returncode, 1)
            self.assertEqual(outcome.stdout, b"")
            self.assertNotIn(b"fixture.invalid", outcome.stderr)


def openssl(*arguments):
    return subprocess.run(["openssl", *map(str, arguments)], capture_output=True, check=True, timeout=15).stdout


def key_for(path):
    openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", path)
    if not path.read_bytes().startswith(b"-----BEGIN PRIVATE KEY-----\n"):
        raise AssertionError("Synthetic key must use PKCS#8")


class Certificates:
    def __init__(self, directory):
        self.root = directory
        self.serial = 100

    def ca(self, name):
        key, cert = (self.root / f"{name}.{ext}" for ext in ("key", "crt"))
        key_for(key)
        extensions = self.root / f"{name}.conf"
        extensions.write_text("[req]\ndistinguished_name=dn\n[dn]\n[ca_ext]\n"
                              "basicConstraints=critical,CA:TRUE,pathlen:0\n"
                              "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n")
        openssl("req", "-x509", "-new", "-key", key, "-sha256", "-days", 7, "-subj", f"/CN={name}",
                "-config", extensions, "-extensions", "ca_ext", "-out", cert)
        return cert, key

    def leaf(self, name, ca, role, sans, days=1, cn="fixture.invalid"):
        key, cert, csr, extensions = (self.root / f"{name}.{ext}" for ext in ("key", "crt", "csr", "conf"))
        key_for(key)
        config = "[req]\ndistinguished_name=dn\n[dn]\n[leaf_ext]\n"
        config += "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        config += f"extendedKeyUsage={role}Auth\n"
        if sans:
            config += "subjectAltName=" + ",".join(f"DNS:{value}" for value in sans) + "\n"
        extensions.write_text(config)
        openssl("req", "-new", "-key", key, "-subj", f"/CN={cn}", "-config", extensions, "-out", csr)
        self.sign(csr, cert, ca, extensions, days)
        return cert, key

    def sign(self, csr, cert, ca, extensions, days):
        self.serial += 1
        openssl("x509", "-req", "-in", csr, "-CA", ca[0], "-CAkey", ca[1],
                "-set_serial", self.serial, "-sha256", "-days", days, "-extfile", extensions,
                "-extensions", "leaf_ext", "-out", cert)

    def trust(self, name, *roots):
        path = self.root / f"{name}.pem"
        path.write_bytes(b"".join(cert.read_bytes() for cert, _key in roots))
        return path


def tls_context(mode, leaf, trust):
    context = ssl.SSLContext(mode)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.set_alpn_protocols(["http/1.1"])
    if mode == ssl.PROTOCOL_TLS_CLIENT:
        # Exact SAN verification is performed before any HTTP on both peers.
        context.check_hostname = False
    context.load_verify_locations(cafile=trust)
    if leaf is not None:
        context.load_cert_chain(*leaf)
    return context


def check_peer(connection, identity):
    if (connection.getpeercert().get("subjectAltName") != (("DNS", identity),)
            or connection.selected_alpn_protocol() != "http/1.1"
            or connection.version() not in ("TLSv1.2", "TLSv1.3")):
        raise ssl.SSLError("Unexpected synthetic TLS peer")


def exchange(server_leaf, client_leaf, server_trust, client_trust, server_san, client_san, method):
    server = tls_context(ssl.PROTOCOL_TLS_SERVER, server_leaf, server_trust)
    client = tls_context(ssl.PROTOCOL_TLS_CLIENT, client_leaf, client_trust)
    host = TUNNEL["HOST"] if method == "OPTIONS" else f"{server_san}:8443"
    body = b"" if method == "OPTIONS" else b'{"synthetic":true}'
    headers = [f"{method} {REQUEST_TARGET} HTTP/1.1", f"Host: {host}", "Connection: close"]
    if method == "OPTIONS":
        headers.extend(("Origin: https://devhub.youngwon.me", "Access-Control-Request-Method: POST"))
    else:
        headers.extend(("Content-Type: application/json", f"Content-Length: {len(body)}"))
    expected = "\r\n".join([*headers, "", ""]).encode() + body
    received = []
    success = False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)

        def serve():
            try:
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(2)
                    with server.wrap_socket(connection, server_side=True) as channel:
                        check_peer(channel, client_san)
                        with channel.makefile("rb") as request:
                            data = b""
                            for _ in range(8):
                                line = request.readline(1024)
                                data += line
                                if line == b"\r\n" or not line:
                                    break
                            received.append(data + request.read(len(body)))
                        if received[-1] == expected:
                            channel.sendall(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
            except (OSError, ValueError):
                pass

        worker = Thread(target=serve)
        worker.start()
        try:
            with socket.create_connection(listener.getsockname(), timeout=2) as connection:
                with client.wrap_socket(connection, server_hostname=server_san) as channel:
                    check_peer(channel, server_san)
                    channel.sendall(expected)
                    with channel.makefile("rb") as response:
                        success = response.readline(1024) == b"HTTP/1.1 204 No Content\r\n"
        except (OSError, ValueError):
            pass
        finally:
            worker.join(4)
            if worker.is_alive():
                raise AssertionError("Synthetic TLS peer did not exit")
    return success and received == [expected]


class SyntheticTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.fixtures = Certificates(Path(folder.name))
        cls.first = cls.fixtures.ca("fixture-first")
        cls.second = cls.fixtures.ca("fixture-second")
        cls.first_trust = cls.fixtures.trust("trust-first", cls.first)
        cls.second_trust = cls.fixtures.trust("trust-second", cls.second)
        cls.first_server = cls.fixtures.leaf("first-server", cls.first, "server", [HOP_ONE_SERVER])
        cls.first_client = cls.fixtures.leaf("first-client", cls.first, "client", [HOP_ONE_CLIENT])
        cls.second_server = cls.fixtures.leaf("second-server", cls.second, "server", [HOP_TWO_SERVER])
        cls.second_client = cls.fixtures.leaf("second-client", cls.second, "client", [HOP_TWO_CLIENT])

    def first_hop(self, server_leaf=None, client_leaf=None, server_trust=None, client_trust=None):
        return exchange(server_leaf or self.first_server, client_leaf or self.first_client,
                        server_trust or self.first_trust, client_trust or self.first_trust,
                        HOP_ONE_SERVER, HOP_ONE_CLIENT, "OPTIONS")

    def test_two_distinct_chains_and_four_leafs_with_expected_usage(self):
        leaves = (self.first_server, self.first_client, self.second_server, self.second_client)
        self.assertEqual(len({cert.read_bytes() for cert, _ in leaves}), 4)
        self.assertEqual(len({key.read_bytes() for _, key in leaves}), 4)
        self.assertNotEqual(self.first_trust.read_bytes(), self.second_trust.read_bytes())
        for (cert, _), role in zip(leaves, ("Server", "Client", "Server", "Client")):
            details = openssl("x509", "-in", cert, "-noout", "-text").decode()
            self.assertRegex(details, rf"X509v3 Extended Key Usage:\s*\n\s*TLS Web {role} Authentication\s*\n")
        self.assertTrue(self.first_hop())
        self.assertTrue(exchange(self.second_server, self.second_client, self.second_trust, self.second_trust,
                                 HOP_TWO_SERVER, HOP_TWO_CLIENT, "POST"))
        self.assertFalse(self.first_hop(client_leaf=self.second_client))
        self.assertFalse(self.first_hop(server_leaf=self.second_server))
        self.assertFalse(exchange(self.first_server, None, self.first_trust, self.first_trust,
                                  HOP_ONE_SERVER, HOP_ONE_CLIENT, "OPTIONS"))

    def test_exact_san_no_cn_wildcards_or_extra_names_and_wrong_eku_fail(self):
        cases = (
            ("wrong-san", "server", ["other.invalid"], HOP_ONE_SERVER),
            ("cn-only", "server", [], HOP_ONE_SERVER),
            ("wildcard", "server", ["*.devhub.svc.cluster.local"], "fixture.invalid"),
            ("multiple", "server", [HOP_ONE_SERVER, "other.invalid"], "fixture.invalid"),
            ("wrong-eku", "client", [HOP_ONE_SERVER], "fixture.invalid"),
        )
        for name, eku, sans, cn in cases:
            with self.subTest(name=name):
                leaf = self.fixtures.leaf(name, self.first, eku, sans, cn=cn)
                self.assertFalse(self.first_hop(server_leaf=leaf))
        wrong_client = self.fixtures.leaf("wrong-client", self.first, "client", [HOP_TWO_CLIENT])
        wrong_client_eku = self.fixtures.leaf("wrong-client-eku", self.first, "server", [HOP_ONE_CLIENT])
        self.assertFalse(self.first_hop(client_leaf=wrong_client))
        self.assertFalse(self.first_hop(client_leaf=wrong_client_eku))

    def test_expiry_and_two_independent_ca_rotation_windows(self):
        now = int(time.time())
        for server, client, old, names, method in (
            (self.first_server, self.first_client, self.first, (HOP_ONE_SERVER, HOP_ONE_CLIENT), "OPTIONS"),
            (self.second_server, self.second_client, self.second, (HOP_TWO_SERVER, HOP_TWO_CLIENT), "POST"),
        ):
            prefix = method.lower()
            old_trust = self.fixtures.trust(f"{prefix}-old", old)
            purpose_pair = ((server, "sslserver"), (client, "sslclient"))
            for (cert, _), purpose in purpose_pair:
                openssl("verify", "-attime", now, "-purpose", purpose, "-CAfile", old_trust, cert)
                with self.assertRaises(subprocess.CalledProcessError):
                    openssl("verify", "-attime", now + 2 * 86400, "-purpose", purpose, "-CAfile", old_trust, cert)
            new = self.fixtures.ca(f"{prefix}-ca-next")
            overlap = self.fixtures.trust(f"{prefix}-overlap", old, new)
            new_trust = self.fixtures.trust(f"{prefix}-next", new)
            new_server = self.fixtures.leaf(f"{prefix}-server-next", new, "server", [names[0]])
            new_client = self.fixtures.leaf(f"{prefix}-client-next", new, "client", [names[1]])
            self.assertTrue(exchange(server, new_client, overlap, overlap, *names, method))
            self.assertTrue(exchange(new_server, client, overlap, overlap, *names, method))
            self.assertTrue(exchange(new_server, new_client, new_trust, new_trust, *names, method))
            self.assertFalse(exchange(server, new_client, new_trust, new_trust, *names, method))
            self.assertFalse(exchange(new_server, client, new_trust, new_trust, *names, method))
            self.assertTrue(exchange(server, client, overlap, overlap, *names, method))


if __name__ == "__main__":
    unittest.main()
