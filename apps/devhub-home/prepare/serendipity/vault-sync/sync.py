"""Transfer one approved OCI CURRENT version to one pre-existing Secret."""

import base64
from http.client import HTTPSConnection
import json
import logging
from pathlib import Path
import re
import resource
import ssl
import sys
from uuid import UUID


DESTINATION = "/api/v1/namespaces/devhub/secrets/devhub-serendipity"
DESTINATION_KEY = "SERENDIPITY_OPENAI_SERVICE_KEY"
REGION = "ap-chuncheon-1"


def approved_target(arguments):
    source_id, version, uid, resource_version = arguments
    if not re.fullmatch(r"ocid1\.vaultsecret\.oc1\.ap-chuncheon-1\.[a-z0-9]{16,128}", source_id):
        raise ValueError("Invalid Vault source")
    if not re.fullmatch(r"[1-9][0-9]{0,17}", version):
        raise ValueError("Invalid approved version")
    if str(UUID(uid)) != uid or not re.fullmatch(r"[!-~]{1,128}", resource_version):
        raise ValueError("Invalid destination preconditions")
    if resource_version == "APPROVAL_REQUIRED":
        raise ValueError("Destination was not selected")
    return source_id, int(version), uid, resource_version


def read_bundle(source_id, stage):
    # The image already runs this SDK for the existing SQLite backup.
    import oci

    account = oci.config.from_file("/oci/config")
    config = {name: account[name] for name in ("user", "tenancy", "fingerprint")}
    config.update(region=REGION, key_file="/oci/signing-key.pem", log_requests=False)
    client = oci.secrets.SecretsClient(config, timeout=(5, 10), retry_strategy=oci.retry.NoneRetryStrategy())
    return client.get_secret_bundle(source_id, stage=stage).data


def make_patch(bundle, source_id, version, uid, resource_version):
    if (bundle.secret_id != source_id or bundle.version_number != version
            or "CURRENT" not in bundle.stages):
        raise ValueError("Unexpected Vault version")
    content = bundle.secret_bundle_content
    if content.content_type != "BASE64" or not isinstance(content.content, str) or len(content.content) > 4096:
        raise ValueError("Unexpected Vault content type or size")
    decoded = base64.b64decode(content.content, validate=True)
    if not re.fullmatch(rb"sk-(?!admin-)[A-Za-z0-9_-]{20,}", decoded):
        raise ValueError("Unexpected service key format")
    return [
        {"op": "test", "path": "/metadata/uid", "value": uid},
        {"op": "test", "path": "/metadata/resourceVersion", "value": resource_version},
        {
            "op": "replace",
            "path": f"/data/{DESTINATION_KEY}",
            "value": base64.b64encode(decoded).decode("ascii"),
        },
    ]


def patch_secret(patch):
    tls = ssl.create_default_context(cafile="/kube-api/ca.crt")
    token = Path("/kube-api/token").read_text().strip()
    connection = HTTPSConnection("kubernetes.default.svc", timeout=10, context=tls)
    try:
        connection.request("PATCH", DESTINATION, body=json.dumps(patch).encode("ascii"), headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json-patch+json",
        })
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError("Destination rejected patch")
            # Even a successful response can contain Secret data. Do not read its body.
    finally:
        connection.close()


def run(arguments, fetch=read_bundle, write=patch_secret):
    try:
        source_id, version, uid, resource_version = approved_target(arguments)
    except Exception:
        print("Sync blocked: invalid approval metadata", file=sys.stderr)
        return 1
    try:
        bundle = fetch(source_id, "CURRENT")
        patch = make_patch(bundle, source_id, version, uid, resource_version)
    except Exception:
        print("Sync blocked: source unavailable or disallowed", file=sys.stderr)
        return 1
    try:
        write(patch)
    except Exception:
        print("Sync unconfirmed: verify destination metadata before retrying", file=sys.stderr)
        return 1
    print("Sync confirmed")
    return 0


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    logging.disable(logging.CRITICAL)
    sys.exit(run(sys.argv[1:]))
