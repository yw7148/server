# Devhub 운영 연결 — 승인 전 검증 및 승격 순서

> **역사적 OCI/홈 mTLS bridge 기록 — 현재 30881/OCI bridge 절차 실행 금지.** 최신 운영 경로 및 gate는 [홈 Cloudflare Tunnel runbook](devhub-home-tunnel-rollout.md)을 따른다. Docker Hub pull helper만 계속 사용한다. 기존 자원은 별도 정리 승인까지 보존한다.

## 연결 및 보안 계약

```text
devhub.youngwon.me (Vercel SPA; frontend 담당)
    → auth.youngwon.me (Auth Server / OIDC Code + S256 PKCE, devhub-web)
    → devhub-api.youngwon.me /api/* (OCI Traefik / public TLS)
        → devhub-gateway:80 (OCI portfolio namespace의 독립 Gateway)
            → 127.0.0.1:8082 (동일 Pod, client mTLS proxy)
                → home node Tailnet :30881 (mTLS, NodePort Local)
                    → devhub-bridge:8443 (홈 Devhub namespace)
                        → devhub:8080 (ClusterIP / gateway mode)
                            → Hermes localhost (기존 서비스 키)
```

- Portfolio는 기존 API 호스트, Gateway deployment, backend ClusterIP 및 NetworkPolicy를 변경하지 않는다. Blog는 Vercel의 Astro server output으로, 이 GitOps 클러스터를 경유하지 않는다.
- auth-server prod overlay는 검증된 릴리스 0.0.5 및 Devhub public OIDC client 설정을 반영한다. 기존 Portfolio admin/user client와 issuer/JWKS는 유지한다. Devhub Gateway 릴리스는 0.0.4로 기존 Portfolio Gateway 0.0.3과 독립적이다.
- Gateway는 별도 `devhub-api` audience와 명시적인 owner subject(`google:<Google sub>`)를 검증한다. 기존 관리자와 같은 사람이라고 가정하지 않는다. Hermes 키를 프런트엔드/Gateway에 배포하지 않는다.
- 기존 NodePort 30880 트래픽은 홈 노드에서 SNAT되어 backend에서 노드 IP로 보인다. Tailnet node IP만으로는 Gateway Pod 신원을 증명할 수 없으므로 mTLS가 필수다. 새 bridge는 별도 30881 NodePort(공용 DNS/Ingress 없음), Local 트래픽 정책, OCI control Tailnet IP /32 ingress 정책, 전용 client CA 검증을 사용한다. Gateway proxy는 loopback에만 바인딩하고 전용 server CA와 서버 SAN `devhub-bridge.internal`을 검증한다. Bridge는 /healthz, GET /api/summary, GET/POST /api/tasks 외 경로를 전달하지 않고 사용자 Authorization/Cookie/X-User-Id를 제거한다.
- `devhub-from-bridge`는 `app=devhub`와 `devhub.youngwon.me/auth-mode=gateway`가 모두 있는 Pod의 8080에 같은 namespace의 bridge Pod만 허용한다. 기존 legacy Pod에는 영향을 주지 않는다. Devhub repo가 gateway mode Pod의 기본 ingress 격리를 소유하고, GitOps가 추가 allow를 소유한다. 임의 사용자가 bridge 라벨을 지정하거나 Pod/Secret을 생성·수정/exec할 권한이 없어야 한다. 호스트 root 및 cluster admin은 기존과 마찬가지로 신뢰 경계다.
- 홈 NodePort는 Kubernetes가 노드 주소에 노출하므로 **Tailnet ACL 및 홈 호스트 방화벽에서 30881을 Tailnet 인터페이스와 허용된 OCI control 출발지로 제한하고 실측하기 전에는 사설 endpoint 활성화 금지**. NodePort/NetworkPolicy 구현에 따라 IP NAT 시점이 다르므로 /32가 실제 ingress에서 보이는지 확인한다. 포트나 CIDR을 넓혀 장애를 우회하지 않는다. mTLS client 키 없이 도달 가능한 경우라도 애플리케이션에는 접근할 수 없어야 한다.
- OCI control Pod의 홈 경로만 실제 통신을 확인했으므로 새 Gateway는 control node에 1 replica로 고정한다. Worker-2의 Pod egress 문제를 해결하고 각 새 replica 경로 및 ingress 정책을 검증한 뒤에만 노드 선택/replica 수를 변경한다. control 장애 시 Devhub API가 중단되는 현재 한계가 있다.
- 새 Argo Application 두 개는 자동 sync하지 않는다. Home bridge는 별도 제한된 AppProject를 사용한다. OCI Gateway는 기존 Portfolio namespace를 사용하여 기존 ClusterSecretStore namespace 허용 범위를 확장하지 않는다. Gateway readiness는 local process뿐 아니라 mTLS 경유 backend /healthz도 확인한다. 새로운 운영 secret은 실제 값을 Git에 넣지 않는다.

## 최초 읽기 전용 실측 (2026-12-10 KST; #16 병합 전)

| 대상 | 확인 결과 |
| --- | --- |
| server main / Argo root | `82b9433`, synced/healthy |
| Portfolio / Auth API | Portfolio backend 0.0.6 2/2, Gateway 0.0.3 2/2, Auth 0.0.4 1/1; OCI Traefik Ingress 2개, cert-manager TLS certificate Ready, ESO auth Ready |
| DNS/HTTPS | youngwon.me 및 portfolio.youngwon.me Vercel 307 → /ko; blog.youngwon.me Vercel 200; portfolio-api 및 auth 호스트 DNS/TLS 정상; Portfolio 관리자 조회 무토큰 401, auth discovery 및 JWKS 200; devhub.youngwon.me/devhub-api.youngwon.me DNS 없음 |
| Home Devhub | Argo devhub는 private repo의 `deploy` branch `636e43e` (main과 동일) 자동 prune/selfHeal; Pod 2/2 (Hermes pinned digest, web python:3.12-alpine), Service NodePort 30880 → 8080, /api/summary readiness 정상, gateway mode 기본 격리 미적용 |
| Home → OCI 네트워크 | 양 클러스터의 Service 및 Pod CIDR 겹침; 직접 ClusterIP/Pod IP 라우팅 불가. 기존 Tailnet 30880 GET /api/summary를 OCI control 및 worker-2 호스트에서 200, control의 기존 Gateway Pod에서 200, worker-2의 Gateway Pod에서 반복 timeout. 홈 backend 관측 source는 홈 CNI node IP (기존 NodePort Cluster SNAT) |
| OCI 노드 | control/worker-2 Ready, worker-1 NotReady; control allocatable 1 CPU / 약 5.5 GiB, 당시 할당 requests 300m/396Mi; 새 Gateway+proxy requests 125m/288Mi |
| Home 전제 | 기존 devhub/hermes PVC Bound, credentials Secret gateway key 존재(값 미조회); devhub-registry Secret 미존재, 기존 devhub AppProject NetworkPolicy 미허용 |
| 출시 이미지 | 기존 Auth 0.0.4/Gateway 0.0.3 Docker Hub manifest 확인; 최초 실측 당시 Auth 0.0.5/Gateway 0.0.4 미발행; 이후 두 이미지 발행 및 digest 확인(아래). Devhub API GHCR 패키지 조회 404(가용성/권한 미검증), 당시 CI는 main push에서 자동 발행/승격(이후 명시적 promote로 변경) |

## 승인 후 준비 및 릴리스 확인 (2026-12-10 KST)

- Auth 0.0.5 ([release CI](https://github.com/yw7148/youngwon-auth-server/actions/runs/48342020241), commit `012bedee`) immutable digest `sha256:f324b7b3618da29137a30d99f28bbec5fba18ae2e266e88078e8bcee36ad1cd8`; Gateway 0.0.4 ([release CI](https://github.com/yw7148/gateway-server/actions/runs/48341913513), commit `fc8f4189`) immutable digest `sha256:4a86706ecff5cc82be7c298ee0cedbe7e98945b8f7a3a7a5d7d3f974652ea6a9`. 두 이미지 모두 공개 registry의 linux/amd64 및 linux/arm64 index를 독립적으로 확인하여 overlay에 digest 고정.
- 홈 devhub AppProject에 `networking.k8s.io/NetworkPolicy`만 허용했고 legacy revision 및 30880 서비스는 유지됨을 확인. 전용 client/server CA 및 인증서 검증 후 홈 `devhub-bridge-tls` Secret만 사전 생성; bridge Pod/NodePort는 생성하지 않음.
- Terraform Vault 메타데이터 소유권에 필요한 4개 이름은 [terraform #4](https://github.com/yw7148/terraform/pull/4)로 준비. 운영 operator 환경/권한을 확보한 뒤 기존 seed/import 절차를 진행하고 owner 값 및 인증서 체인을 검증해야 한다. InstancePrincipal 읽기 전용 권한을 확장하지 않는다.
- [server #16](https://github.com/yw7148/server/pull/16) merge `8de66085`: auth-server 0.0.5 digest 실제 imageID 및 rollout Ready, Argo root/auth Synced/Healthy. Public discovery/JWKS 200, 정확한 Devhub origin preflight 200/ACAO, 다른 origin 403, Devhub client의 가짜 code에 invalid_grant 400, Portfolio 관리자 요청 무토큰 401. 기존 Portfolio backend/Gateway 2/2 및 home legacy Devhub 유지. 두 Devhub Application은 OutOfSync/Missing (manual, 미배포).
- Devhub #7을 #6 head에 병합, 새 명시적 candidate/promote workflow 반영. [후보 run 48343824775](https://github.com/yw7148/devhub/actions/runs/48343824775)의 GHCR private 후보 `ghcr.io/yw7148/devhub-api@sha256:47fd4f715cc7acd2122beb02609ca254f341f84d7e2a14183b7be44936fdc14d` (amd64/arm64, 익명 pull 차단)와 최종 main [verify run 48344434840](https://github.com/yw7148/devhub/actions/runs/48344434840)의 main SHA `00dad157eff0bd8569fc957fb00ed0bc52729222`의 Git tree `17b2507608dae9accfa8369bde1d0e4ac5d8a785`가 일치. Main push verify 성공, candidate/verify-promotion/promote skipped; deploy branch 및 home Argo는 legacy `636e43e` Synced/Healthy, 30880과 두 PVC 유지. SQLite online backup 및 복원 integrity 검증 완료; 승격 직전 진행 작업 수 재확인.
- 운영 홈 devhub namespace에는 `devhub-registry` 및 Pod/ServiceAccount pullSecret 없음. 지정 OCI Vault instance principal의 14 ACTIVE 이름 메타데이터에서 Devhub/registry 항목 없음 확인(내용 미조회). 기존 GitHub CLI credential에 read:packages 없음, registry token 요청 200 후 후보 manifest HEAD 404. 실제 private GHCR 전용 read credential/pull, Tailnet ACL/홈 방화벽, OCI Vault operator 쓰기 권한 및 검증된 owner subject, 실제 사설 경로는 여전히 운영 승격 gate다. PKI Secret 존재만으로 readiness를 주장하지 않는다.

## 운영 권한 재확인 및 Vault 준비 완료 (2026-12-10 KST)

- 기존 홈 운영자 checkout의 OCI CLI/Terraform으로 실제 Vault/KMS 상태와 state를 읽기 전용 확인했다. Operator IAM 기존 권한 확인 후 [terraform #4](https://github.com/yw7148/terraform/pull/4) `4d42349`를 병합하고 기존 seed/import-only 절차로 네 Devhub 항목을 생성·adopt했다. Import plan/apply는 4 imported, 0 added/changed/destroyed, 후속 일반 plan no changes; state의 runtime metadata 18개(Devhub 4개) 확인. 기존 IAM/secret payload는 변경하지 않았다.
- 사용자 확정 소유자(기존 configured Portfolio 관리자와 동일)의 검증된 단일 subject를 사용했다. GitOps `devhub-gateway-prod`의 owner와 TLS ExternalSecret 두 개만 selective sync하여 실제 ESO Ready 및 생성된 두 Secret을 확인했다. Gateway Deployment/Service/Ingress 및 홈 bridge는 아직 미배포다.
- 홈 UFW service는 active이나 해당 `sudo -n ufw status verbose`, iptables/nft 읽기는 인증 요구로 실패했다. Tailnet의 기존 개인 계정 관리 UI/편집 가능 JSON editor 접근을 확인했고 현재 all-to-all grant다. 동일한 broad grant에 narrow allow를 추가하는 것만으로는 접근 제한이 되지 않는다. 기존 서비스 경로를 보존하면서 30881에 대한 실제 host firewall 및 effective Tailnet 정책을 검증하기 전 bridge를 sync하지 않는다.
- Cloudflare 기존 로그인 옵션으로 비밀번호 단계 통과 후 authenticator MFA에서 멈췄다. Zone DNS 편집 권한은 MFA 이후 확인해야 하며 Devhub 두 도메인은 아직 NXDOMAIN이다.
- GitHub 개인 계정의 private Devhub package settings, source repo 접근 상속 및 Actions 권한을 확인했다. 운영용 classic PAT는 계정 UI에 없음; 기존 홈 Secret도 미생성이다. Package를 public으로 바꾸거나 broad repo token을 재사용하지 않고 최소 read:packages 전용 자격을 구성한 후 후보 digest 실제 pull을 검증한다.

## 최신 Docker Hub 후보·프론트 DNS 및 홈 방화벽 준비 (2026-12-10 KST)

- Vercel team의 devhub-frontend project custom domain 소유권 verified 및 project-specific rank 1 CNAME을 확인했다. Cloudflare 활성 zone에 충돌 없이 `devhub.youngwon.me → a4b614ce566d539a.vercel-dns-017.com` DNS-only CNAME을 생성했으며 양 권위 NS와 Vercel configuredBy=CNAME/misconfigured=false를 확인했다. Vercel 인증서 발급 후 실제 HTTPS /, /workspace, /auth/callback 모두 200/TLS verify 0. API DNS는 아직 미설정이고 공개 Portfolio 링크는 API/owner E2E까지 보류한다.
- Devhub의 GHCR 후보 및 이전 main SHA는 역사적 증거이며 **현 운영 승격에 사용하지 않는다**. 최신 private Docker Hub 후보: `docker.io/yw7148/devhub-api@sha256:5afc7101f2689678705e4e73d8c80db69b0691b2a0dc3d2c0042995c046b808b`; [candidate run 48450948266](https://github.com/yw7148/devhub/actions/runs/48450948266) attempt 1, main `c911b8e58aeadda2955991a4d5f74b22cd2dc3f0`, tree `500d219a6cf798ad35957886d77ddc0fe7b4517e`, linux/amd64 digest `sha256:44a405b553ceb5531c505ae56d317e85520aec4a4225a7739faaa2cb826082cf`. CI의 push credential과 홈 pull credential은 분리한다. 운영 홈 Secret은 아직 없으며 아래 실제 후보 digest Pod의 server dry-run만 통과했다.
- 홈 실제 unprivileged 검사: iptables 1.8.10 **nf_tables**, nftables 1.0.9, k3s 1.34.5, `tailscale0` IPv4 100.74.36.29/32 및 OCI control 100.113.82.40으로의 route가 해당 interface/source를 사용한다. 30880은 현재 NodePort Cluster 및 Tailnet/홈 GET summary 200, 30881은 아직 미생성. Root의 실제 NAT 체인/priority 확인은 아래 `check`에서 한다. 개별 sudo 명령도 password 필요; 방화벽은 아직 적용하지 않았다.
- `scripts/devhub-bridge-guard.nft`는 dedicated inet table을 사용해 local destination의 TCP 30881만 prerouting priority -150에서 검사(기존 kube-proxy dstnat -100 이전). **tailscale0 + OCI control source /32 + 홈 Tailnet destination**만 accept, 다른 ingress 및 host-local OUTPUT은 drop; 기존 30880, 다른 포트와 non-local forwarding에는 규칙 없음. Accept는 이후 기존 UFW/k3s filter를 우회하지 않는다. 기존 방화벽 테이블 flush/reload나 포트 전역 허용은 하지 않는다. 현재 Tailnet grant는 all-to-all이므로 allow rule 추가만으로 제한되지 않으며, 범용 grant를 고치면 기존 SSH/서비스를 끊을 수 있어 별도 사용자 검토 전에는 수정하지 않는다. 실제 30881 보안 경계는 이 host guard 및 mTLS/NetworkPolicy의 실측을 요구한다.
- Ubuntu 24.04 격리 Linux namespace에서 실제 nft/iptables-nft의 DNAT와 패킷을 사용한 `scripts/test-devhub-bridge-firewall.sh` 통과(실제 K8s/UFW/systemd는 mock, 운영 호스트에 적용하지 않음): 허용 control source 통과, 다른 Tailnet/LAN/host-local 30881 차단, 30880 양쪽 유지, guard verify/rollback 및 활성 NodePort 있을 때 rollback 거부 확인.

### 홈 운영자 실행 명령

검토한 비밀 없는 도구 세 파일을 홈의 `/home/youngwon/.local/state/devhub/rollout-tools-20261210`에 올려 로컬-원격 SHA256 일치를 확인했다. 적용 전 root preflight가 실제 기존 30880 DNAT chain/priority와 interface 및 NodePort 충돌을 확인하며 불일치 시 중단한다.

```bash
# 1. 읽기 및 커널 구문 검증만 (아직 어떤 firewall도 변경하지 않음)
ssh -t home-server 'sudo /usr/bin/python3 /home/youngwon/.local/state/devhub/rollout-tools-20261210/devhub-bridge-firewall.py check'

# 2. 검토 후 dedicated guard만 설치·활성화·검증 (30881 Service 미존재 상태에서)
ssh -t home-server 'sudo /usr/bin/python3 /home/youngwon/.local/state/devhub/rollout-tools-20261210/devhub-bridge-firewall.py apply'

# 3. Bridge sync 전후와 reboot/firewall reload 후 실제 규칙·카운터 확인
ssh -t home-server 'sudo /usr/bin/python3 /usr/local/sbin/devhub-bridge-firewall verify'

# 4. 롤백: 30881 Service와 DNAT 제거를 먼저 확인해야 하며, 활성 중에는 거부
ssh -t home-server 'sudo /usr/bin/python3 /home/youngwon/.local/state/devhub/rollout-tools-20261210/devhub-bridge-firewall.py rollback'

# 5. Docker Hub에서 해당 private package를 읽을 수 있는 전용 Read-only PAT를
#    별도로 발급한 후 숨김 prompt에서 입력 (CI push token 재사용 금지)
ssh -t home-server 'python3 /home/youngwon/.local/state/devhub/rollout-tools-20261210/devhub-registry-pull.py install sha256:5afc7101f2689678705e4e73d8c80db69b0691b2a0dc3d2c0042995c046b808b sha256:44a405b553ceb5531c505ae56d317e85520aec4a4225a7739faaa2cb826082cf'

# 이미 승인된 pull Secret을 구성했다면 값을 출력하지 않고 실제 pull만 검증
ssh -t home-server 'python3 /home/youngwon/.local/state/devhub/rollout-tools-20261210/devhub-registry-pull.py probe sha256:5afc7101f2689678705e4e73d8c80db69b0691b2a0dc3d2c0042995c046b808b sha256:44a405b553ceb5531c505ae56d317e85520aec4a4225a7739faaa2cb826082cf'
```

Guard apply는 root-owned 전용 파일과 systemd boot unit만 설치하며, 기존 k3s/ufw unit을 바꾸지 않는다. 기존 unit은 기동 순서를 유지하고 새 unit을 k3s 전에 로드하도록 설정한다; 다른 firewall 관리자에 의한 ruleset 초기화나 unit 실패에 대비해 재부팅/룰 reload 후 `verify` 통과 전 bridge 접근 검증을 반복한다. Guard가 없거나 actual root check가 실패하면 30881을 노출하거나 기존 규칙을 넓히지 않는다. Docker Hub helper는 후보 index/amd64 digest 인증 조회 후 `devhub/devhub-registry`만 create하고, 실제 홈 노드에서 Always pull·node --version·imageID 확인 후 자신의 일회용 Pod만 제거한다.

## 병합 전에 검증 가능한 항목

- 모든 overlay, Argo/bootstrap을 Kustomize render하고 기존 Portfolio render의 변경 없음 확인. 각 대상 운영 Kubernetes API로 `--dry-run=server`만 수행: home bridge 및 Argo 앱/프로젝트, OCI Gateway/ExternalSecret/Ingress 및 auth 변경의 리소스 검증. 실행 중인 Pod/Service/정책은 변경하지 않는다.
- `scripts/test-devhub-bridge.sh`: 격리된 Docker 네트워크, 가짜 backend, 일회용 CA/leaf 인증서로 실제 NGINX 설정 검증. 성공 GET/POST(모의 작업), /healthz, 인증 헤더 제거, 허용 외 경로/메서드 차단, 무인증·잘못된 client CA 차단, 잘못된 서버 이름 차단 및 client loopback 외 접근 거부. 외부 운영 API를 호출하지 않는다.
- Devhub [#6](https://github.com/yw7148/devhub/pull/6) backend TypeScript, [#7](https://github.com/yw7148/devhub/pull/7) gateway-mode 연결(#7 7407690 기준). #7: `enableServiceLinks: false`, ClusterIP 및 default-deny sync wave -1, Deployment 기본 wave 0, gateway mode 라벨과 readiness. [Gateway #6](https://github.com/yw7148/gateway-server/pull/6) 3485d23 계약과 확인된 auth client 환경변수 사용. 이 소스 후보는 별도의 CI/통합 테스트이며 배포된 이미지가 아니다.

## 단계별 승격 / 운영 gate

**운영 사용자 승인 및 코드 병합은 충족했으나 아래 기술 gate는 별개다.** #16으로 Auth 단계만 배포됐고 두 새 Application은 manual이다. Devhub #6 main push는 변경 전에는 자동 배포였으나 현재 검증만 수행한다. 동일 tree의 candidate를 사용한 **명시적 promote**만 deploy를 갱신한다.

1. (완료) Auth/Gateway 발행, immutable digest 확인, #16 merge 및 Auth readiness/Portfolio 회귀 확인. Auth의 devhub client는 in-memory 등록(이번 변경에 DB migration 없음); Auth 회귀 실패 시 이전 GitOps 이미지/환경변수로 함께 되돌리고 Argo 자동 sync/HTTPS/JWKS/기존 Portfolio 상태를 재검증한다.
2. (완료) 전용 PKI/secret 준비. OCI Vault remote keys `devhub-owner-subject`, `devhub-gateway-client-cert`, `devhub-gateway-client-key`, `devhub-bridge-server-ca`는 Terraform #4 및 operator의 기존 seed → import plan/apply 경로로 준비했다. owner subject는 검증된 실제 owner의 값만 사용했고 client cert/key는 해당 Gateway에만 발급했다. 홈 `devhub-bridge-tls` 준비 완료; 기존 `credentials.gateway`는 변경하지 않는다. Secret/개인키를 로그·PR·채팅에 출력하지 않고 CA 개인키는 배포하지 않는다. 인증서 만료/갱신 시 NGINX가 새 인증서를 읽도록 승인된 재시작 계획을 수립한다.
3. 홈 `devhub-registry` (`kubernetes.io/dockerconfigjson`, **Docker Hub** `yw7148/devhub-api` private package에 대한 별도 Read-only PAT) 준비. CI push token을 운영 Secret로 재사용하지 않는다. 실제 홈 노드·namespace·Secret, 후보 immutable digest, imagePullPolicy Always를 사용하는 PVC/Service 없는 일회용 Pod에서 image pull 및 `node --version` 성공, imageID 확인 후 제거한다. AppProject의 NetworkPolicy 허용은 완료했다. 홈 NodePort 30881에 대한 Tailnet ACL 및 호스트 방화벽의 effective rule을 먼저 확인해 기존 포트/서비스는 유지하고 허용된 control node 경로만 열어 둔다.
4. (코드 병합 완료) #7 → #6 head → #6 main 순서로 최종 gateway-mode 라벨, default deny 및 ClusterIP/wave -1을 포함한 tree/CI/리뷰를 검증했다. Docker Hub 이전 변경 후 최신 main/digest/candidate run은 위 최신 기록과 일치하며 legacy deploy는 불변이다.
5. 모든 사설 접근 경계/credential 준비 후 홈 bridge Application을 명시적으로 sync한다. OCI Gateway Application에서는 ESO owner/client PKI Ready와 config/deployment/service를 확인하고 **공개 Ingress 없이** 실제 control node Pod의 loopback mTLS 경유 legacy `/api/summary`가 성공하는지 검증한다. 필요하면 Ingress를 제외한 selective sync를 사용한다. Backend legacy에 /healthz가 없으므로 Gateway readiness의 일시 실패는 예상되나 실제 인증서/서버 이름/경로/출발지를 검증하기 전 promote하지 않는다. 인증서 없는 요청·다른 출발지의 차단을 확인하고 legacy 30880/owner key 경로 연속성을 확인한다.
6. 기술 gate 확인 및 maintenance window에서 SQLite 백업/진행 작업과 rollback을 재확인한 뒤 **명시적 promote** 실행: Devhub main workflow_dispatch의 operation=promote, expected_sha=`c911b8e58aeadda2955991a4d5f74b22cd2dc3f0`, candidate_run=`48450948266`, approved_digest=`sha256:5afc7101f2689678705e4e73d8c80db69b0691b2a0dc3d2c0042995c046b808b` (실행 직전 최신 main SHA/tree와 승인 digest를 다시 비교; 변경되면 다시 candidate 검증). main tree, trusted workflow run, SHA/digest 및 최신 deploy 조건 불일치 시 승격하지 않는다. CI가 동일 digest를 main SHA 태그에 연결하고 digest 고정 manifest로 deploy를 한 번 전진시킨다.
7. Home sync 이후 실제 image digest/pull, PVC 보존, healthz, ClusterIP, 이전 30880 제거, 일반 Pod/외부 퇴로 직접 접근 차단, bridge 전용 ingress/mTLS를 검증한다. 실패하면 공개 frontend 전환 중단, deploy branch에 이전 정상 GitOps tree를 승인된 새 커밋으로 승격해 PVC를 유지하고 legacy Python/owner 경로를 재검증한다. DB 복원은 무결성 손상 확인 및 writer 중지·후속 쓰기 보존 후에만 진행한다. Gateway mode에서 NetworkPolicy를 제거하거나 서비스 키를 사용자에게 제공하는 방식으로 복구하지 않는다.
8. OCI Gateway Application 전체 sync, control placement, 양 container readiness, mTLS /healthz, owner/PKI를 확인한다. Cloudflare에서 devhub-api.youngwon.me를 실제 기존 OCI ingress origin에 연결하고 cert-manager Ready/public hostname TLS 검증. No token → 401, 해당 audience 아닌 token/non-owner → 401/403, 검증된 owner → 200; CORS 허용/차단 및 허용 외 경로/메서드 차단, Portfolio 기존 인증 흐름 회귀 확인. frontend의 실제 custom domain DNS, API 주소 및 redirect URI 일치 검증 후 공개 링크를 전환한다. 실제 사용자 로그인이 필요한 owner/non-owner 토큰 확인 및 Hermes 작업은 별도 승인 받은 최소 작업만 수행한다.
9. 운영 mTLS source 보존, effective ACL/방화벽, 실제 private image pull, DNS/TLS, 실제 로그인 owner 판별 및 end-to-end 작업은 현재 미검증이며 이 단계의 성공을 주장하지 않는다.
