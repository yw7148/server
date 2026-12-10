#!/usr/bin/env python3
"""Install a dedicated Docker Hub read-only pull credential without echoing it."""
import base64
import getpass
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

NAMESPACE = "devhub"
SECRET = "devhub-registry"
REPO = "yw7148/devhub-api"
ACCOUNT = "yw7148"
REGISTRY = "https://index.docker.io/v1/"
HOST = "youngwon-home-mini"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


def kubectl(*args, manifest=None, capture=True):
    return subprocess.run(
        ["kubectl", "-n", NAMESPACE, *args],
        input=json.dumps(manifest) if manifest is not None else None,
        text=True, stdout=subprocess.PIPE if capture else None,
        check=True,
    ).stdout


def secret_metadata():
    return kubectl("get", "secret", SECRET, "--ignore-not-found",
                   "-o", "jsonpath={.type}").strip()


def validate_registry(pat, digest, platform_digest):
    # Credentials and the scoped bearer token stay in process memory; no CLI args/files.
    basic = base64.b64encode(f"{ACCOUNT}:{pat}".encode()).decode()
    query = urllib.parse.urlencode({"service": "registry.docker.io", "scope": f"repository:{REPO}:pull"})
    try:
        request = urllib.request.Request("https://auth.docker.io/token?" + query,
                                         headers={"Authorization": "Basic " + basic})
        with urllib.request.urlopen(request, timeout=15) as response:
            bearer = json.load(response)["token"]
        request = urllib.request.Request(
            f"https://registry-1.docker.io/v2/{REPO}/manifests/{digest}",
            headers={"Authorization": "Bearer " + bearer,
                     "Accept": "application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            if response.headers.get("Docker-Content-Digest") != digest:
                raise RuntimeError("Registry index digest differs from the approved candidate.")
            index = json.load(response)
        if not any(m.get("digest") == platform_digest and
                   m.get("platform", {}).get("os") == "linux" and
                   m.get("platform", {}).get("architecture") == "amd64"
                   for m in index.get("manifests", [])):
            raise RuntimeError("Approved amd64 platform digest missing from the candidate index.")
    except (urllib.error.URLError, KeyError, ValueError):
        raise RuntimeError("Docker Hub authenticated candidate read failed; no Secret created.") from None
    print("Authenticated Docker Hub candidate index and amd64 digest verified.")


def install(digest, platform_digest):
    if secret_metadata():
        raise RuntimeError("devhub-registry already exists; no replacement performed, use probe after verifying its ownership.")
    if not sys.stdin.isatty():
        raise RuntimeError("Use an interactive ssh -t session; refusing token input without a terminal.")
    pat = getpass.getpass("Docker Hub dedicated READ-ONLY PAT (not the CI push token): ")
    if not pat or any(c.isspace() for c in pat):
        raise RuntimeError("Empty or invalid token input; no Secret created.")
    validate_registry(pat, digest, platform_digest)
    auth = base64.b64encode(f"{ACCOUNT}:{pat}".encode()).decode()
    config = {"auths": {REGISTRY: {"username": ACCOUNT, "password": pat, "auth": auth}}}
    manifest = {"apiVersion": "v1", "kind": "Secret",
                "metadata": {"name": SECRET, "namespace": NAMESPACE},
                "type": "kubernetes.io/dockerconfigjson",
                "data": {".dockerconfigjson": base64.b64encode(json.dumps(config).encode()).decode()}}
    # kubectl receives the manifest through stdin; do not use apply/last-applied or print it.
    kubectl("create", "-f", "-", "-o", "name", manifest=manifest, capture=False)
    if secret_metadata() != "kubernetes.io/dockerconfigjson":
        raise RuntimeError("Expected pull Secret type not found.")


def pod_manifest(name, digest):
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "namespace": NAMESPACE},
            "spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,
                     "enableServiceLinks": False, "nodeSelector": {"kubernetes.io/hostname": HOST},
                     "imagePullSecrets": [{"name": SECRET}],
                     "containers": [{"name": "check", "image": f"docker.io/{REPO}@{digest}",
                                     "imagePullPolicy": "Always", "command": ["node", "--version"],
                                     "securityContext": {"allowPrivilegeEscalation": False,
                                                         "capabilities": {"drop": ["ALL"]}},
                                     "resources": {"requests": {"cpu": "10m", "memory": "32Mi"},
                                                   "limits": {"memory": "128Mi"}}}]}}


def probe(digest, platform_digest, dry_run=False):
    name = "devhub-candidate-pull-check-" + uuid.uuid4().hex[:8]
    manifest = pod_manifest(name, digest)
    if dry_run:
        kubectl("create", "--dry-run=server", "-f", "-", "-o", "name", manifest=manifest, capture=False)
        return
    if secret_metadata() != "kubernetes.io/dockerconfigjson":
        raise RuntimeError("Expected Docker Hub pull Secret is absent; do not use a push credential.")
    kubectl("create", "-f", "-", "-o", "name", manifest=manifest, capture=False)
    try:
        kubectl("wait", "--for=jsonpath={.status.phase}=Succeeded", f"pod/{name}", "--timeout=180s", capture=False)
        pod = json.loads(kubectl("get", "pod", name, "-o", "json"))
        status = pod["status"]["containerStatuses"][0]
        image_id = status.get("imageID", "")
        if (pod["spec"]["nodeName"] != HOST or
                status.get("state", {}).get("terminated", {}).get("exitCode") != 0 or
                not any(image_id.endswith(d) for d in (digest, platform_digest))):
            raise RuntimeError("Pull check did not resolve to the approved digest on the home node.")
        print("Home candidate pull succeeded, approved imageID:", image_id)
        kubectl("logs", name, capture=False)
    finally:
        # Delete only our disposable no-PVC/no-Service test Pod.
        kubectl("delete", "pod", name, "--ignore-not-found", "--wait=true", capture=False)


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in ("install", "probe", "dry-run") or not all(
            DIGEST.fullmatch(v) for v in sys.argv[2:]):
        raise RuntimeError("Usage: devhub-registry-pull.py install|probe|dry-run <index sha256:...> <amd64 sha256:...>")
    mode, digest, platform_digest = sys.argv[1:]
    if mode == "install":
        install(digest, platform_digest)
        probe(digest, platform_digest)
    else:
        probe(digest, platform_digest, dry_run=mode == "dry-run")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        sys.exit(1)
