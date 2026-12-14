# Devhub 홈 단일 클러스터 운영 경로 (활성 계획)

2026-12-10 홈 단일 클러스터 경로를 운영 승격했다. 이전 OCI-to-home mTLS bridge / 30881 설계는 폐기되었고, 구 전용 GitOps 선언·테스트·방화벽 staging 도구는 정리 대상이다. OCI Auth의 devhub-web, 홈 Gateway/Tunnel, 중앙 관리자 역할, Docker Hub, Hermes/PVC·백업 및 공유 OCI 리소스는 계속 사용한다.

    devhub.youngwon.me (Vercel) → auth.youngwon.me (기존 OCI Auth, devhub-web PKCE)
                                → devhub-api.youngwon.me (Cloudflare HTTPS)
                                   → dedicated outbound Tunnel cloudflared (home k3s)
                                   → devhub-home-gateway:80 (home ClusterIP)
                                   → devhub:8080 (home ClusterIP; gateway mode)
                                   → Hermes localhost (기존 credentials.gateway)

- 전용 Tunnel: devhub-home-prod, remote config. Cloudflare Free Plan 0 USD 및 실제 tunnel 생성 권한 확인. 기존 cloudflared service/Deployment 없음. [Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/) 및 [published applications](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/) 문서 기준 HTTP publication 가능, 별도 paid Access seat 사용하지 않음. DNS 및 tunnel route 공개는 마지막 게이트 이후.
- 운영 tunnel ingress는 아래 한 hostname만 Gateway에 전달하고 나머지는 404로 닫는다; Gateway가 Host 기반 검증을 수행하도록 Origin Host를 명시한다.

      {"config":{"ingress":[{"hostname":"devhub-api.youngwon.me","service":"http://devhub-home-gateway.devhub.svc.cluster.local:80","originRequest":{"httpHostHeader":"devhub-api.youngwon.me"}},{"service":"http_status:404"}]}}

- 홈 Secret devhub-tunnel-token의 token은 전용 tunnel connector credential만, 기존 devhub-home-gateway-owner는 0.0.5부터 사용하지 않는다(rollback 대비 Secret 값은 삭제하지 않음). 값은 Git/로그에 넣지 않는다. Cloudflare account-management credential은 Pod에 주입하지 않는다. Docker Hub 읽기 전용 devhub-registry는 CI push credential과 분리한다.
- 앱 devhub-home-prod는 수동 sync, namespace devhub. Gateway 및 cloudflared 모두 nonroot, service account token 없음, digest 고정. Gateway는 내부 ClusterIP만, cloudflared는 외부 inbound service/NodePort/Ingress 없음. OCI Auth 및 Portfolio는 그대로 유지한다.
- Backend의 gateway-mode 라벨(app=devhub, devhub.youngwon.me/auth-mode=gateway)에는 동일 peer의 namespaceSelector devhub + Pod selector app.kubernetes.io/name=devhub-home-gateway만 TCP 8080을 허용한다. Legacy Python Pod는 이 allow 격리 선택에서 제외되어 30880이 최종 backend cutover까지 유지된다. 기존 bridge allow 정책은 실행하지 않으며 실제 live old bridge policy/Pod 부재를 확인한다.
- Gateway ingress는 cloudflared Pod에만 TCP 8081 허용. Cloudflared egress는 Gateway, cluster DNS 및 public IPv4 outbound TCP/UDP 7844와 TCP443 prechecks만 허용하며 private/cluster/host CIDR은 제외한다. 노드 관리자/라벨 권한은 기존 신뢰 경계이며 임의 사용자 Pod 생성·label 변경 권한은 허용하지 않는다.
- Auth 0.0.6이 devhub-web access token에 현재 중앙 DB 역할을 반영하고 Gateway 0.0.5는 GET /api/summary 및 GET/POST /api/tasks 모두 ADMIN 역할을 요구한다. issuer/서명/만료/audience devhub-api 및 sub 검사, Authorization/X-User-Id 제거, 정확한 frontend origin CORS는 유지한다. 익명 GET /healthz는 데이터 없이 readiness 상태만 전달하며 다른 host/path/메서드는 전달하지 않는다. Hermes key는 Gateway/Tunnel에 주입하지 않는다.

## 당시 승격 순서 (완료된 역사적 기록, 재실행 금지)

1. Home Gateway/Tunnel GitOps CI·render 및 home API server dry-run; 두 최소 Secret, dedicated tunnel catchall 404, API DNS 없음 확인. 수동 sync, Gateway 내부 summary readiness 및 tunnel connector Ready/Healthy 확인.
2. 운영 legacy 서비스 selector와 겹치지 않는 일회용 테스트 target에 동일 ingress peer 계약을 적용한다. 실제 Gateway Pod→target 허용, cloudflared/일반 Pod→target 직접 차단, cloudflared→Gateway만 허용, 일반 Pod→Gateway 차단을 확인한다. 기존 Gateway 인증 통합 테스트 및 home 실제 무토큰/invalid token/CORS smoke; 실제 owner/non-owner signed JWT E2E는 승인된 계정으로 확인한다.
3. 현재 최신 후보 Docker Hub private index sha256:5afc7101f2689678705e4e73d8c80db69b0691b2a0dc3d2c0042995c046b808b, amd64 sha256:44a405b553ceb5531c505ae56d317e85520aec4a4225a7739faaa2cb826082cf, [run 48450948266](https://github.com/yw7148/devhub/actions/runs/48450948266), main c911b8e58aeadda2955991a4d5f74b22cd2dc3f0, tree 500d219a6cf798ad35957886d77ddc0fe7b4517e를 재확인한다. 홈 read-only pull Secret 및 실제 digest pull 성공 필요. [Docker Hub pull helper](#docker-hub-pull-검증)를 사용했다. 이전 방화벽 도구는 사용하지 않는다.
4. 기존 deploy=636e43e 상태, PVC 보존, fresh SQLite online backup/복원 integrity, 진행 중 작업 0을 Devhub 담당과 직전 확인하고 운영 담당 신호 후 명시적 promote를 한 번 실행한다. Argo wave -1의 ClusterIP/default deny, wave 0 새 Pod/healthz 및 digest, 30880 제거, Gateway만 backend 도달, cloudflared/일반 Pod 직접 차단을 확인한다. 실패하면 공개 유입을 닫은 상태에서 이전 tree로 복구하고 기존 owner 키 경로 및 PVC/데이터 상태를 재검증한다.
5. 모든 사설 검증 후 Tunnel configuration을 정확한 hostname + 404로 업데이트하고 재조회한 뒤 Cloudflare DNS에 해당 tunnel UUID의 .cfargotunnel.com 대상으로 proxied CNAME을 생성한다. API HTTPS/TLS, summary 200, 무토큰 401, wrong audience/비소유자 401/403, 정상 owner 200, CORS/허용 외 route 차단을 실제 확인. 이후에만 frontend/Blog/Portfolio 공개 링크를 활성화한다. 실패하면 신규 API DNS와 route만 닫고 catchall 404로 되돌린다.
6. 실제 owner 로그인과 Hermes 작업은 사용자 승인 받은 최소 작업으로 검증하고, 기존 OCI bridge/PKI/Vault는 승격 후 별도 정리 범위였다.

## 당시 준비 상태 (승격 전)

- Tunnel account Free Plan, dedicated remote tunnel 생성 성공, catchall 404 조회 및 connector token 홈 Secret 생성 완료. Owner seed 파일의 기존 검증값을 홈 전용 Secret로 직접 주입했으나 값은 출력하지 않았다.
- 30881 guard는 적용하지 않았고 legacy 30880 운영 경로 및 공유 OCI 리소스는 유지한다. 프론트 HTTPS /, /workspace, /auth/callback은 200; API DNS는 아직 없음.

## 실제 승격 및 공개 edge 검증 (2026-12-10 KST)

- server [#20](https://github.com/yw7148/server/pull/20) f786a2b 병합 및 CI 성공. Home devhub-home-prod 수동 sync Synced/Healthy, Gateway와 cloudflared 각 1/1 Ready; 실제 imageID는 선언 digest와 일치. 전용 tunnel healthy/4 connections. 전환 전 catch-all 404와 API DNS 없음 확인.
- 홈 devhub-registry type kubernetes.io/dockerconfigjson 확인 및 별도 read-only 자격으로 후보 Always pull/Node v24.24.0/imageID 일치, 일회용 Pod 정리 완료.
- 실제 홈 독립 target 테스트: Gateway Pod → target 200, cloudflared-label Job/일반 Job → target 차단; cloudflared-label Job → Gateway summary 200, 일반 Job → Gateway 차단. 실제 Gateway 무토큰/invalid POST 401, 정확한 CORS 200, 다른 origin 403. 동일 immutable Gateway image의 격리 synthetic signed JWT 및 mock upstream에서 무토큰·wrong audience/issuer/expiry/invalid 401, non-owner 403 및 upstream counter 불변, owner GET/POST 200과 Authorization/X-User-Id 제거 확인; 실제 사용자 토큰을 대신 사용하지 않음.
- Fresh SQLite backup 및 restore integrity ok, 직전 running=0 확인 후 Devhub [promote run 48462850890](https://github.com/yw7148/devhub/actions/runs/48462850890) 성공. Deploy/Argo 62e1e9bc8d456c0597ae30a29efca5c72456e89d Synced/Healthy, web/Hermes 2/2 Ready, 실제 web imageID 승인 Docker Hub digest 일치. 기존 두 PVC UID 및 Bound 유지; tasks/messages/running=1/4/0, legacy devhub-owner.service inactive/disabled.
- 최종 실제 backend ClusterIP:8080, 기존 30880 connection refused, default deny + devhub-from-home-gateway 정책만 backend를 선택. Gateway → 실제 /healthz 200, ordinary/cloudflared-label Jobs → 실제 ClusterIP 및 Pod IP:8080 차단, cloudflared-label Job → Gateway summary 200/무토큰 POST 401, ordinary → Gateway 차단. 일회용 Job/Pod/정책 정리 완료.
- 그 후 dedicated tunnel configuration은 devhub-api.youngwon.me 한 hostname만 home Gateway Service 및 fallback 404로 변경하고 proxied CNAME을 생성했다. 양 권위 NS 및 public resolver 응답 정상, 양 Cloudflare edge HTTPS/TLS 0 summary 200, 실제 tasks GET/POST 무토큰/invalid 401, allowed CORS 200/정확한 ACAO, other origin 403, 허용 외 route 비공개, CF-Cache-Status DYNAMIC. 기존 Auth discovery/JWKS 200, Portfolio 관리자 무토큰 401, Portfolio ko/en·Blog·Devhub frontend 200 유지. 로컬 DNS resolver의 기존 NXDOMAIN negative cache는 독립 public DNS/edge 실측과 구분한다.
- 실제 owner Google 로그인, 새 Hermes 작업 및 UI 공개 링크는 frontend 담당/사용자 승인된 E2E에서 별도 확인한다. 이 작업에서는 실제 owner 작업을 생성하지 않았다. 승격 당시 OCI bridge/gateway Application은 manual OutOfSync/Missing으로 실제 사용하지 않았다. 구 Application 선언은 폐기한다.

## Docker Hub pull 검증

현재 사용하는 홈 운영 도구는 `scripts/devhub-registry-pull.py`이며, 홈 staging 경로의 동일 도구를 보존한다. 기존 `devhub-registry` 읽기 전용 Secret은 교체하지 않는다. 후보 검증 시 최신 승인된 Docker Hub index/amd64 digest를 확인하고, 운영 작업을 생성하지 않는 일회용 image pull probe를 필요한 경우에만 사용한다.

원격 호스트에서 검증한 스크립트의 절대 경로를 로컬 셸의 `REMOTE_SCRIPT`에 지정한다. 경로에는 영문자, 숫자, 점, 밑줄, 하이픈과 슬래시만 사용한다.

```bash
# INDEX_DIGEST와 AMD64_DIGEST는 승인된 최신 후보의 sha256:... 값
if [[ ${REMOTE_SCRIPT:-} =~ ^/[a-zA-Z0-9._/-]+$ ]]; then
  ssh -t home-server "python3 '${REMOTE_SCRIPT}' probe $INDEX_DIGEST $AMD64_DIGEST"
else
  printf '%s\n' 'REMOTE_SCRIPT에 유효한 절대 경로를 지정하세요.' >&2
  false
fi
```

## 공개 메모 API 승격

1. Devhub API의 신규 SQLite 테이블은 기존 PV를 삭제하거나 교체하지 않는다. 운영 SQLite 백업·복원 및 진행 중인 Hermes 작업 확인 후, 합성 데이터로 검증된 API 후보 digest를 기존 Devhub 승격 절차로 먼저 배포한다.
2. Gateway 공개 메모 경로 변경 PR을 병합한 커밋에서 `0.0.6` 이미지를 발행한다. CI 및 실제 홈서버 이미지 pull 검증 후, 이 overlay의 kustomization.yaml에 검증된 index digest를 고정하고 렌더 결과를 대조한 뒤에만 이 GitOps 변경을 병합한다. Portfolio Gateway 이미지는 변경하지 않는다.
3. 홈 Gateway rollout과 healthz, 익명 공개 목록의 200 및 no-store, 관리자 경로의 무토큰 401/비관리자 403, 허용 origin CORS 및 금지 경로 차단을 확인한다. Cloudflare가 공개 목록을 캐시하지 않는지 확인한다. 기존 운영 원본은 게시하지 않는다.
4. API·Gateway 확인 후 프론트엔드를 전환한다. 게시 취소 즉시 조회와 캐시 검증은 별도의 합성 데이터 환경에서 진행한다. 장애 시 프론트/Gateway부터 이전 버전으로 돌리고, 기존 데이터 PV는 보존한다.

2026-12-11 승격 검증:
- Devhub API [후보 run 48582602411](https://github.com/yw7148/devhub/actions/runs/48582602411) 및 [승격 run 48583026241](https://github.com/yw7148/devhub/actions/runs/48583026241) 성공. 승인 index sha256:0e1b20eeb8d6eb5ac0c29de9a03b8127d2be08bf1f503e0db71d87affa6ee95c. SQLite 온라인 백업 복원 integrity ok, 진행 작업 0, 배포 전후 기존 tasks/messages 전 행 동일 및 두 PVC UID/Bound 보존, 새 notes/publications 비어 있음.
- Gateway [tag run 48583458692](https://github.com/yw7148/gateway-server/actions/runs/48583458692) 검증·이미지 발행 성공. 승인 index sha256:935ed451f0353ee8d76d21dbd8acd68532c3e550664acd1f27d70a3d779edca5, amd64 sha256:9cb566bb9cfebf2a1c2cbfb03d7a3127c44b665ba7514b81027c9a764ddff6ba. 실제 홈의 일회용 no-PVC/no-Service Pod에서 양 승인 이미지 pull 및 격리된 합성 ADMIN/USER JWT, 작업·메모, 게시·수정·중복·취소, no-store/CORS 및 비인가 쓰기 차단 검증 성공 후 Pod 정리.

## 작업실의 사설 텍스트 추론

홈 `devhub` 네임스페이스의 전용 Ollama는 CPU 2개와 메모리 4Gi를 요청하고 CPU 6개·메모리 6Gi·동시 추론 1개로 제한합니다. [공개 Qwen3 4B Instruct 가중치](https://ollama.com/library/qwen3:4b-instruct-2507-q4_K_M)의 Ollama manifest digest는 `sha256:0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0`입니다. 별도 seed Job이 공개 레지스트리에서 다운로드하고 digest를 확인합니다. Ollama는 동일한 PVC를 읽기 전용으로 마운트하고 모델 사용 중 외부 네트워크에 송신할 수 없습니다. 모델 ClusterIP는 `app=devhub` 및 Gateway 모드 라벨이 있는 API Pod에서만 접근할 수 있습니다.

Argo CD에서 `devhub-home` AppProject를 먼저 동기화하고 홈 앱을 동기화합니다. seed Job 성공, 추론 Deployment 준비, ConfigMap, 사설 연결, 외부 연결 차단을 확인한 뒤 Devhub API를 승격합니다. Gateway는 API 확인 후 별도 승격합니다. 모델 롤백은 모델 ConfigMap을 제거하고 API를 재기동해 신규 추론을 비활성화한 다음, 이전 GitOps revision으로 동기화합니다. 기존 API·Hermes PVC와 가중치 캐시 PVC는 보존합니다.
