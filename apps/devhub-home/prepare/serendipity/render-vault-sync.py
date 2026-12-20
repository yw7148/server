#!/usr/bin/env python3
"""Render a suspended sync bundle locally using approved non-secret metadata."""

import argparse
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

# Import only validation and transport constants. Rendering never calls the sync.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent / "vault-sync"))
from sync import KUBE_HOST, OCI_HOST, approved_target


NAME = "devhub-serendipity-vault-sync"
PRIVATE = tuple(IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def egress(address, port):
    return {"to": [{"ipBlock": {"cidr": f"{address}/32"}}], "ports": [{"protocol": "TCP", "port": port}]}


def overlay(source, uid, rv, api_ip, api_port, oci_ip):
    source, uid, rv, port = approved_target((source, uid, rv, api_port))
    api, oci = IPv4Address(api_ip), IPv4Address(oci_ip)
    if (not any(api in block for block in PRIVATE)
            or not oci.is_global or any((oci.is_multicast, oci.is_reserved, oci.is_loopback))):
        raise ValueError("Expected one private API and one public unicast OCI IPv4 address")
    return {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "resources": ["vault-sync"],
        "patches": [
            {"target": {"kind": "Job", "name": NAME}, "patch": json.dumps([
                {"op": "test", "path": "/spec/suspend", "value": True},
                {"op": "test", "path": "/spec/template/spec/containers/0/name", "value": "sync"},
                {"op": "replace", "path": "/spec/template/spec/containers/0/args",
                 "value": [source, uid, rv, str(port)]},
                {"op": "replace", "path": "/spec/template/spec/hostAliases", "value": [
                    {"ip": str(api), "hostnames": [KUBE_HOST]},
                    {"ip": str(oci), "hostnames": [OCI_HOST]},
                ]},
            ])},
            {"target": {"kind": "NetworkPolicy", "name": NAME}, "patch": json.dumps([
                {"op": "test", "path": "/spec/egress", "value": []},
                {"op": "replace", "path": "/spec/egress", "value": [egress(api, port), egress(oci, 443)]},
            ])},
        ],
    }


def render(manifest):
    tool = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]
    with TemporaryDirectory(prefix="vault-sync-render-") as path:
        staging = Path(path)
        files = staging / "vault-sync"
        files.mkdir()
        for name in ("access.yaml", "job.yaml", "kustomization.yaml", "sync.py"):
            shutil.copyfile(Path(__file__).parent / "vault-sync" / name, files / name)
        (staging / "kustomization.yaml").write_text(json.dumps(manifest))
        return subprocess.run(
            [*tool, path], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
        ).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", type=Path, required=True,
                        help="owner-only JSON file containing only source, uid, rv, api_ip, api_port and oci_ip")
    args = parser.parse_args()
    try:
        # The temporary render contains approval metadata only.
        fd = os.open(args.approval, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as approval:
            info = os.fstat(approval.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
                raise ValueError
            document = json.load(approval)
        required = {"source", "uid", "rv", "api_ip", "api_port", "oci_ip"}
        if not isinstance(document, dict) or document.keys() != required or not all(
                type(value) is str for value in document.values()):
            raise ValueError
        sys.stdout.buffer.write(render(overlay(**document)))
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        print("Render blocked: check protected approval metadata and local Kustomize", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
