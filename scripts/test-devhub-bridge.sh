#!/usr/bin/env bash
set -euo pipefail

# Isolated Docker network and disposable TLS credentials; never contacts prod.
cd "$(dirname "$0")/.."
image='nginx:stable-alpine@sha256:8eb04fe3b385090e9aa02961f77398ad09b6bf33ab07f6669a5bb7acce22c0d3'
tmp="$(mktemp -d)"
prefix="devhub-bridge-test-$$"
cleanup() {
  docker rm -f "$prefix-untrusted" "$prefix-wrong" "$prefix-client" "$prefix-server" "$prefix-backend" >/dev/null 2>&1 || true
  docker network rm "$prefix" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT
mkdir -p "$tmp/server" "$tmp/client" "$tmp/untrusted"

make_ca() {
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=$1" \
    -keyout "$tmp/$1.key" -out "$tmp/$1.crt" >/dev/null 2>&1
}
make_leaf() {
  local name="$1" ca="$2" directory="$3" purpose="$4"
  openssl req -newkey rsa:2048 -nodes -subj "/CN=$name" \
    -keyout "$directory/tls.key" -out "$tmp/$name.csr" >/dev/null 2>&1
  printf 'basicConstraints=critical,CA:FALSE\nextendedKeyUsage=%s\nsubjectAltName=DNS:%s\n' "$purpose" "$name" >"$tmp/$name.ext"
  openssl x509 -req -days 1 -in "$tmp/$name.csr" \
    -CA "$tmp/$ca.crt" -CAkey "$tmp/$ca.key" -CAcreateserial \
    -extfile "$tmp/$name.ext" -out "$directory/tls.crt" >/dev/null 2>&1
}
make_ca server-ca
make_ca client-ca
make_ca untrusted-ca
make_leaf devhub-bridge.internal server-ca "$tmp/server" serverAuth
make_leaf devhub-gateway.internal client-ca "$tmp/client" clientAuth
make_leaf untrusted.internal untrusted-ca "$tmp/untrusted" clientAuth
cp "$tmp/server-ca.crt" "$tmp/untrusted/server-ca.crt"
cp "$tmp/client-ca.crt" "$tmp/server/client-ca.crt"
cp "$tmp/server-ca.crt" "$tmp/client/server-ca.crt"
# These are disposable test keys only. Production mounts use fsGroup + 0440.
chmod 755 "$tmp" "$tmp/server" "$tmp/client" "$tmp/untrusted"
chmod 444 "$tmp"/{server,client,untrusted}/*

cat >"$tmp/backend.conf" <<'NGINX'
pid /tmp/nginx.pid;
error_log stderr;
events {}
http {
    access_log off;
    client_body_temp_path /tmp/client_body;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    server {
        listen 8080;
        location / {
            return 200 "method=$request_method auth=$http_authorization cookie=$http_cookie user=$http_x_user_id";
        }
    }
}
NGINX
cp apps/devhub-bridge/overlays/prod/nginx.conf "$tmp/server.conf"
sed 's#https://100\.74\.36\.29:30881#https://devhub-bridge.internal:8443#' \
  apps/devhub-gateway/overlays/prod/nginx.conf >"$tmp/client.conf"
sed 's/proxy_ssl_name devhub-bridge.internal;/proxy_ssl_name wrong.invalid;/' \
  "$tmp/client.conf" >"$tmp/wrong.conf"
if grep -q '100\.74\.36\.29' "$tmp/client.conf"; then
  echo 'Refusing to run: local substitution failed' >&2
  exit 1
fi

docker pull "$image" >/dev/null
docker network create --internal "$prefix" >/dev/null
start() {
  local name="$1" alias="$2" config="$3"
  shift 3
  docker run -d --name "$prefix-$name" --network "$prefix" --network-alias "$alias" \
    --user 101:101 --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /tmp:rw,uid=101,gid=101,mode=0700 \
    -v "$config:/etc/nginx/nginx.conf:ro" "$@" \
    --entrypoint nginx "$image" -g 'daemon off;' >/dev/null
}
start backend devhub "$tmp/backend.conf"
start server devhub-bridge.internal "$tmp/server.conf" -v "$tmp/server:/run/bridge-tls:ro"
start client gateway-client "$tmp/client.conf" -v "$tmp/client:/run/gateway-tls:ro"
start wrong gateway-wrong "$tmp/wrong.conf" -v "$tmp/client:/run/gateway-tls:ro"
start untrusted gateway-untrusted "$tmp/client.conf" -v "$tmp/untrusted:/run/gateway-tls:ro"

for ((attempt=0; attempt<15; attempt++)); do
  if docker exec "$prefix-client" wget -q -T 3 -O /dev/null http://127.0.0.1:8082/healthz; then
    break
  fi
  if (( attempt == 14 )); then
    docker logs "$prefix-client" >&2
    docker logs "$prefix-server" >&2
    exit 1
  fi
  sleep 1
done
body=$(docker exec "$prefix-client" wget -q -O - \
  --header 'Authorization: test-token' --header 'Cookie: example=1' \
  --header 'X-User-Id: test-id' http://127.0.0.1:8082/api/summary)
[[ "$body" == 'method=GET auth= cookie= user=' ]]
body=$(docker exec "$prefix-client" wget -q -O - --post-data 'mock=1' http://127.0.0.1:8082/api/tasks)
[[ "$body" == 'method=POST auth= cookie= user=' ]]

expect_status() {
  local container="$1" status="$2" url="$3"
  shift 3
  local result
  result=$(docker exec "$prefix-$container" wget -S -T 3 -O /dev/null "$@" "$url" 2>&1 || true)
  if ! grep -Eq "HTTP/[0-9.]+ $status" <<<"$result"; then
    printf 'Expected HTTP %s: %s\n' "$status" "$result" >&2
    exit 1
  fi
}
expect_status client 404 http://127.0.0.1:8082/api/other
expect_status client 403 http://127.0.0.1:8082/api/summary --post-data mock
expect_status wrong 502 http://127.0.0.1:8082/healthz
expect_status untrusted 400 http://127.0.0.1:8082/healthz
# With no client certificate, the mTLS listener refuses the request.
expect_status backend 400 https://devhub-bridge.internal:8443/healthz --no-check-certificate
if docker exec "$prefix-backend" wget -q -T 3 -O /dev/null http://gateway-client:8082/healthz; then
  echo 'Client proxy must not listen on the Pod network' >&2
  exit 1
fi
echo 'Devhub bridge: mTLS, server identity, loopback, allowed routes and header stripping passed'
