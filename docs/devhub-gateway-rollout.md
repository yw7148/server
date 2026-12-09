# Devhub 운영 연결 — 승인 전 검증 및 승격 순서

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

## 읽기 전용 실측 (2026-12-10 KST)

| 대상 | 확인 결과 |
| --- | --- |
| server main / Argo root | `82b9433`, synced/healthy |
| Portfolio / Auth API | Portfolio backend 0.0.6 2/2, Gateway 0.0.3 2/2, Auth 0.0.4 1/1; OCI Traefik Ingress 2개, cert-manager TLS certificate Ready, ESO auth Ready |
| DNS/HTTPS | youngwon.me 및 portfolio.youngwon.me Vercel 307 → /ko; blog.youngwon.me Vercel 200; portfolio-api 및 auth 호스트 DNS/TLS 정상; Portfolio 관리자 조회 무토큰 401, auth discovery 및 JWKS 200; devhub.youngwon.me/devhub-api.youngwon.me DNS 없음 |
| Home Devhub | Argo devhub는 private repo의 `deploy` branch `636e43e` (main과 동일) 자동 prune/selfHeal; Pod 2/2 (Hermes pinned digest, web python:3.12-alpine), Service NodePort 30880 → 8080, /api/summary readiness 정상, gateway mode 기본 격리 미적용 |
| Home → OCI 네트워크 | 양 클러스터의 Service 및 Pod CIDR 겹침; 직접 ClusterIP/Pod IP 라우팅 불가. 기존 Tailnet 30880 GET /api/summary를 OCI control 및 worker-2 호스트에서 200, control의 기존 Gateway Pod에서 200, worker-2의 Gateway Pod에서 반복 timeout. 홈 backend 관측 source는 홈 CNI node IP (기존 NodePort Cluster SNAT) |
| OCI 노드 | control/worker-2 Ready, worker-1 NotReady; control allocatable 1 CPU / 약 5.5 GiB, 당시 할당 requests 300m/396Mi; 새 Gateway+proxy requests 125m/288Mi |
| Home 전제 | 기존 devhub/hermes PVC Bound, credentials Secret gateway key 존재(값 미조회); devhub-registry Secret 미존재, 기존 devhub AppProject NetworkPolicy 미허용 |
| 출시 이미지 | 기존 Auth 0.0.4/Gateway 0.0.3 Docker Hub manifest 확인; 최초 실측 당시 Auth 0.0.5/Gateway 0.0.4 미발행; 이후 두 이미지 발행 및 digest 확인(아래). Devhub API GHCR 패키지 조회 404(가용성/권한 미검증), CI는 `ghcr.io/yw7148/devhub-api:sha-<main SHA>` amd64/arm64 발행 후 deploy 승격 예정 |

## 승인 후 준비 및 릴리스 확인 (2026-12-10 KST)

- Auth 0.0.5 ([release CI](https://github.com/yw7148/youngwon-auth-server/actions/runs/48342020241), commit `012bedee`) immutable digest `sha256:f324b7b3618da29137a30d99f28bbec5fba18ae2e266e88078e8bcee36ad1cd8`; Gateway 0.0.4 ([release CI](https://github.com/yw7148/gateway-server/actions/runs/48341913513), commit `fc8f4189`) immutable digest `sha256:4a86706ecff5cc82be7c298ee0cedbe7e98945b8f7a3a7a5d7d3f974652ea6a9`. 두 이미지 모두 공개 registry의 linux/amd64 및 linux/arm64 index를 독립적으로 확인하여 overlay에 digest 고정.
- 홈 devhub AppProject에 `networking.k8s.io/NetworkPolicy`만 허용했고 legacy revision 및 30880 서비스는 유지됨을 확인. 전용 client/server CA 및 인증서 검증 후 홈 `devhub-bridge-tls` Secret만 사전 생성; bridge Pod/NodePort는 생성하지 않음.
- Terraform Vault 메타데이터 소유권에 필요한 4개 이름은 [terraform #4](https://github.com/yw7148/terraform/pull/4)로 준비. 운영 operator 환경/권한을 확보한 뒤 기존 seed/import 절차를 진행하고 owner 값 및 인증서 체인을 검증해야 한다. InstancePrincipal 읽기 전용 권한을 확장하지 않는다.
- 실제 GHCR 권한과 pull, Tailnet ACL/홈 호스트 방화벽, OCI Vault 쓰기 권한 및 검증된 owner subject, 실제 사설 경로는 여전히 운영 승격 gate다. PKI Secret 존재만으로 readiness를 주장하지 않는다.

## 병합 전에 검증 가능한 항목

- 모든 overlay, Argo/bootstrap을 Kustomize render하고 기존 Portfolio render의 변경 없음 확인. 각 대상 운영 Kubernetes API로 `--dry-run=server`만 수행: home bridge 및 Argo 앱/프로젝트, OCI Gateway/ExternalSecret/Ingress 및 auth 변경의 리소스 검증. 실행 중인 Pod/Service/정책은 변경하지 않는다.
- `scripts/test-devhub-bridge.sh`: 격리된 Docker 네트워크, 가짜 backend, 일회용 CA/leaf 인증서로 실제 NGINX 설정 검증. 성공 GET/POST(모의 작업), /healthz, 인증 헤더 제거, 허용 외 경로/메서드 차단, 무인증·잘못된 client CA 차단, 잘못된 서버 이름 차단 및 client loopback 외 접근 거부. 외부 운영 API를 호출하지 않는다.
- Devhub [#6](https://github.com/yw7148/devhub/pull/6) backend TypeScript, [#7](https://github.com/yw7148/devhub/pull/7) gateway-mode 연결(#7 7407690 기준). #7: `enableServiceLinks: false`, ClusterIP 및 default-deny sync wave -1, Deployment 기본 wave 0, gateway mode 라벨과 readiness. [Gateway #6](https://github.com/yw7148/gateway-server/pull/6) 3485d23 계약과 확인된 auth client 환경변수 사용. 이 소스 후보는 별도의 CI/통합 테스트이며 배포된 이미지가 아니다.

## 승인 후에만 진행할 순서 / merge gate

**운영 사용자 승인은 확보했으나 아래 기술 gate는 별개다.** 기존 auth Application은 자동 sync이므로 검증된 릴리스로만 병합하고 private bridge/Gateway의 수동 sync 및 Devhub backend 승격은 실제 사설 경로와 모든 보안 gate 충족 후 진행한다. Devhub #6 단독 main 병합도 자동으로 GHCR publish → deploy 갱신 → Argo home sync를 일으킬 수 있다.

1. 승인 후 Auth/Gateway 코드 PR 및 릴리스 발행을 먼저 진행. GitOps 태그와 immutable digest가 실제 CI 산출물 및 아키텍처와 일치하는지 확인한다. 운영 auth release가 기존 Portfolio clients/로그인/issuer를 보존하는지 확인한다. Frontend의 실제 Vercel 설정과 도메인 변경은 frontend 담당자가 진행한다.
2. 별도 승인하에 전용 PKI/secret 준비. OCI Vault remote keys `devhub-owner-subject`, `devhub-gateway-client-cert`, `devhub-gateway-client-key`, `devhub-bridge-server-ca`를 준비한다. owner subject는 검증된 실제 owner의 값을 사용하고 client cert/key는 해당 Gateway에만 발급한다. 홈 Secret `devhub-bridge-tls`에 `tls.crt`, `tls.key`, `client-ca.crt`를 보안 경로로 생성(전용 CA 신뢰, server SAN 일치, CA 개인키는 배포하지 않음). 기존 `credentials.gateway`는 그대로 유지한다. Secret 데이터/인증서 개인키를 로그·PR·채팅에 출력하지 않는다. 인증서 만료/갱신 시 NGINX가 새 인증서를 읽도록 승인된 재시작 계획을 수립한다.
3. 홈의 `devhub-registry` dockerconfigjson Secret(해당 private GHCR package의 pull 권한만)과 기존 PVC/credentials 준비 확인. Devhub repo의 `deploy/argocd.yaml`에서 기존 devhub AppProject에 NetworkPolicy를 허용하는 변경을 **해당 프로젝트 소유자**가 먼저 승인·적용한다. 기존 자원 소유권을 server-root로 이동시키지 않는다. 홈 NodePort 30881 제한 ACL/방화벽 사전 확인.
4. GitOps PR의 승인된 병합 및 root sync 후 Auth 0.0.5 rollout/기존 Portfolio 회귀 확인. 홈 bridge Application을 명시적으로 sync하고 TLS/mTLS 경로, 실제 source, 허용된 클라이언트의 legacy /api/summary status, 인증서 없는 요청/다른 출발지 차단 확인. legacy 30880/owner key 경로는 아직 유지된다(새 backend allow는 gateway-mode Pod만 선택). 새 Gateway Application의 owner/PKI ExternalSecret Ready 및 이미지 확인. Gateway readiness는 신규 backend healthz가 나올 때까지 실패할 수 있으므로 ingress를 앞서 공개하지 않는다.
5. Home Devhub 자동 배포는 승인된 maintenance window에서 한 번만 승격한다. **#7 → 현재 base `task/issue/5`를 먼저 병합**하고 #6의 새 head에 최종 gateway-mode 라벨, default deny, ClusterIP/wave -1이 포함됐는지 tree/CI/리뷰 재확인. 이후 **#6 → main**으로 병합(한 번의 main 진입). CI가 정확한 SHA의 GHCR image를 발행하고 deploy branch로 승격한다. #6만 먼저 main에 병합하면 중간 배포(기존 NodePort 제거/legacy frontend 연속성 변경 등)가 발생할 수 있으므로 하지 않는다.
6. Home sync 이후 실제 image digest/pull, PVC 보존, healthz, backend ClusterIP, 이전 NodePort 30880 제거, 일반 Pod/외부 퇴로의 직접 접근 차단, bridge 전용 ingress와 mTLS를 검증한다. 이 단계에서 old direct 경로에서 새 경로로 전환되며 짧은 중단이 가능하다. 실패하면 공개 frontend 전환을 중단하고 승인된 이전 deploy revision/서비스·인증 정책으로 함께 롤백한 뒤 재검증한다. Gateway mode에서 NetworkPolicy를 제거하거나 서비스 키를 사용자에게 제공하는 방식으로 복구하지 않는다.
7. OCI Gateway Application을 명시적으로 sync하고 control-node placement, 양 container readiness, private /healthz, owner secret/PKI 상태 확인. DNS devhub-api.youngwon.me를 기존 OCI ingress 경로에 연결하고 cert-manager Ready/public hostname TLS 검증. No token → 401, 해당 audience 아닌 token/non-owner → 401/403, 검증된 owner → 200; CORS 허용/차단 검증, 의도하지 않은 경로/메서드 차단, Portfolio 관리자 401 및 정상 인증 흐름 회귀 확인. Devhub frontend는 실제 origin/API 주소 및 redirect URI 일치 검증 후 전환한다. 작업 생성/실제 Hermes 연동 검증은 별도 승인 받은 최소 작업만 수행한다.
8. 실제 mTLS source 보존, 운영 firewall/ACL, DNS/cert 발급, 인증·service-key·Hermes 상태, worker-2 Pod route 및 실제 사용자의 end-to-end 작업은 승인 이후에만 확인 가능하다. 현재 이 단계의 성공을 주장하지 않는다.
