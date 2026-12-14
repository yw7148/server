# Ethos 공개 추론 배포 준비

홈 Argo CD가 관리하는 OCI k3s에 Ethos 공개 API와 전용 Qwen을 배치하는 구성이다. `prepare/`는 네임스페이스, 네트워크 정책, 모델 캐시 및 다운로드 Job을 렌더링한다. `templates/`의 런타임, 인증서, HTTPS 경로는 후속 활성화 PR에서 필요한 단계만 운영 오버레이로 가져온다. 현재 루트 Argo CD 앱에 등록된 Ethos 애플리케이션은 없다.

## 배치 조건

OCI의 Traefik 3.6, cert-manager, OCI Vault용 External Secrets Operator와 `local-path` 스토리지를 확인했다. ARM64 2 OCPU 워커는 OS에서 약 6.4 GiB RAM과 17.7 GiB 디스크가 가용했으나 Kubernetes `Ready=Unknown` 및 unreachable taint 상태였다. 기존 1 OCPU 워커의 스케줄러 CPU 여유는 약 600m이다. 제어 노드와 1 OCPU 워커는 배치 후보에서 제외한다.

1. 별도 복구 승인 후 2 OCPU 워커가 처음 Kubernetes에 등록될 때 K3s `--node-taint=workloads.youngwon.me/ethos-public=true:NoSchedule`을 적용한다. seed와 runtime은 이 key/value/effect에만 `Equal`로 일치한다. 여러 번의 Lease 갱신, `Ready=True`, 노드 압력 부재를 확인한다. `NoSchedule`은 기존 Pod를 내리지 않으므로 노드의 기존 Pod, 광범위한 toleration 및 직접 바인딩을 먼저 조사한다. [Kubernetes taint와 toleration](https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/)
2. 이미지 및 캐시를 포함한 여유 디스크가 10 GiB 이상이고, 기존 서비스의 동시 사용을 고려해 가용 RAM 6 GiB와 스케줄 가능 CPU 1300m 이상이 남는지 확인한다. 모델 Pod의 요청은 1300m / 4160 MiB, 상한은 1650m / 5312 MiB다. 승인된 워커에만 `workloads.youngwon.me.node-restriction.kubernetes.io/ethos-public=true` 라벨을 부여한다. PVC는 처음 바인딩된 노드에 종속되며 `local-path`의 용량 표기는 물리 디스크 할당량을 강제하지 않는다.
3. 전용 taint 상태에서 CNI, kube-system DaemonSet, Traefik과 ServiceLB의 실제 배치 및 노드별 80/443 리스너를 대조한다. 기존 서비스의 DNS·TLS·응답을 등록 전후에 확인한다. `local-path`의 WFFC, provisioner helper 템플릿의 노드 바인딩, 전용 파일시스템과 PV 노드 제약을 검사한다. 승인된 seed 단계에서 helper가 실제로 완료되고 올바른 PVC에 썼는지 확인한 뒤 런타임을 추가한다. helper·CNI·ServiceLB가 실패하거나 새 일반 워크로드가 들어오면 taint를 유지하고 활성화를 멈춘다.
4. [Ethos 공개 이미지](https://github.com/yw7148/ethos/pull/1)의 검토한 소스 SHA에서 `linux/arm64`를 빌드한다. 공개 API의 Ollama 요청 JSON에 `keep_alive`가 빠져 있는 것을 빌드 전후에 확인한다. 네트워크를 차단하고 비루트·읽기 전용 루트 파일시스템에서 내부 상태와 무인증 거부를 확인한다. 별도 게시 승인 후 개인 Docker Hub에서 검증한 ARM64 플랫폼 manifest digest를 `@ETHOS_IMAGE@`에 넣는다. 로컬 아카이브의 파일 해시와 구분한다.

홈 k3s는 AMD64 12 CPU와 기존 Cloudflare Tunnel이 있지만 커넥터의 현재 허용 대상은 기존 Gateway다. 홈 독립 배치를 검토할 때는 전용 터널과 고정 HTTPS 호스트, 독립 인증 자격과 모델 캐시, 다른 공개 경로 및 개인 서비스로 연결되지 않는 정책을 별도로 검증한다. OCI와 홈의 응답 시간은 각각 대상 노드에서 측정한다.

## 단계별 활성화

1. 후속 PR에 확정된 배포 파일을 커밋한다. 목적지는 기존 `oci-prod`의 `ethos-public` 네임스페이스, Argo CD 애플리케이션은 수동 동기화로 설정한다. 첫 동기화에는 `prepare/`만 포함한다. Job은 전용 캐시에 Qwen3 4B Instruct 2507 Q4_K_M을 내려받아 모델 manifest SHA256을 검사한다. 다운로드 Job에만 DNS 및 공용 HTTPS egress를 허용한다. 캐시에는 모델 파일만 두며 런타임은 읽기 전용으로 마운트한다. Job이 완료되면 종료 시각, digest, PVC와 실제 디스크 여유를 확인한다.
2. 아래 절차대로 Ethos 토큰을 준비한다. 런타임을 추가하고 수동 동기화한 뒤 내부 `GET /healthz`와 Ollama의 모델 메타데이터를 확인한다. 시작 프로브의 `ollama show`는 모델 파일을 확인하고 준비 프로브의 `ollama ps`는 지정 모델이 메모리에 실제 로드될 때만 통과한다. 프로브는 추론을 시작하지 않는다. 공개 라우트 없이 운영자 전용 Pod 포워딩으로 예열·합성 검증을 수행하고 Ready Pod 및 Service 엔드포인트가 한 개일 때만 다음 단계로 간다. 배포가 재시작되면 다시 한 번 이 확인을 수행한다. 런타임의 외부 egress는 기본 차단되며 11434는 Pod 내부 루프백에만 바인딩한다.
3. 전용 DNS 호스트가 기존 배포와 충돌하지 않는지 확인한다. Ethos 네임스페이스의 Issuer, Certificate와 ACME NetworkPolicy를 별도 단계로 추가한다. 전용 Issuer는 해당 호스트의 HTTP-01만 처리하고 cert-manager가 별도 ACME 계정 키를 만든다. 챌린지 때 Traefik의 `web`(80)에서 해당 챌린지 경로를 8089의 ClusterIP solver로만 보내고, NetworkPolicy는 Traefik Pod만 허용한다. 실제 solver의 ClusterIP 타입과 NodePort·hostPort 부재, restricted Pod admission, Issuer/Certificate의 `Ready=True`, SNI·SAN 및 신뢰 체인을 확인한다. 같은 제약으로 갱신할 수 있도록 포트 80 챌린지 경로를 유지하고 만료 전 갱신 시각과 실패 상태를 확인한다. solver 라우트의 액세스 로그 및 추적은 비활성으로 둔다. [cert-manager HTTP-01](https://cert-manager.io/docs/configuration/acme/http01/)
4. 이후 별도 승인으로 Vercel의 고정 목적지와 Traefik 재작성 라우트를 연결한다. 443에서 해당 호스트의 정확한 `POST /api/rewrite`만 4174 ClusterIP로 넘긴다. Traefik은 라우트 전용 고정 헤더를 덮어쓴 뒤 인증 전에 인스턴스당 분당 60건·버스트 12건을 제한하고, 본문 2 KiB 상한을 적용한다. 클라이언트 IP 또는 전달 헤더에 따라 한도가 달라지지 않는다. 다른 호스트·메서드·경로, 일반 Pod 및 외부에서 4174·11434·8089로 직접 접근하는 경우는 모두 실패해야 한다. [Traefik RateLimit](https://doc.traefik.io/traefik/v3.6/reference/routing-configuration/http/middlewares/ratelimit/)
5. DevHub 서버는 브라우저의 같은 출처 `POST /api/lab/ethos/rewrite`와 JSON `{keyword,prompt}`를 받는다. Origin을 검사하고 고정 HTTPS 목적지에만 서버가 새로 만든 Bearer 토큰과 HMAC-SHA256의 소문자 hex `X-Ethos-Client`를 붙인다. 사용자 인증·식별·전달 헤더를 신뢰하거나 리디렉션을 따라가지 않는다. 요청 제한은 본문 2 KiB, 이름 24자, 문구 180자, 분당 전체 24건·식별별 6건, 단일 추론 및 대기열 없음이다. 모델 호출 제한은 25초다. 서버는 연결 종료 시 upstream을 취소하고 실패 상태와 가능한 `Retry-After`를 전달한다. 브라우저는 이름과 입력을 유지하고 재시도를 제공한다.

## 서비스 토큰 주입과 회전

- Ethos Pod는 `ethos-public` 네임스페이스의 `Opaque` Secret `ethos-public`에서 필수 키 `service-token`만 받는다. Secret과 값은 GitOps에 등록하지 않는다. 배포 승인 시 기존 개인 운영 신원으로 해당 네임스페이스의 Secret 생성과 해당 이름의 수정 권한, Vercel 개인 프로젝트의 Production Secret 쓰기 권한, 그리고 요청·응답 본문을 남기지 않는 감사 설정을 확인한다. 하나라도 확인할 수 없으면 라우트를 닫은 채 활성화를 보류한다. 공용 Vault 스토어, IAM, RBAC는 그대로 둔다. [Kubernetes Secret](https://kubernetes.io/docs/concepts/configuration/secret/)
- 승인된 운영 도구가 32바이트 난수를 소문자 hex 64자리로 메모리에서 한 번 만들고 두 입력에 동일한 바이트를 보낸다. Kubernetes 최초 생성은 Secret 문서를 `kubectl -n ethos-public create -f -`의 표준 입력에 준다. 회전은 해당 Secret에 `data.service-token`만 포함한 JSON merge patch를 `--patch-file /dev/stdin`으로 보낸다. Vercel은 줄바꿈 없는 동일 값을 `vercel env add ETHOS_SERVICE_TOKEN production --type secret` 또는 해당 변수의 `env update` 표준 입력으로 받는다. 실행 추적·디버그와 값 출력은 끄고 원문이나 인코딩한 값을 화면·인자·파일·로그·셸 기록·CI에 남기지 않는다. HMAC 키는 별도로 생성하고 Vercel 서버에만 둔다. [Vercel CLI 환경변수](https://vercel.com/docs/cli/env)
- 회전은 아래 공개 라우트 폐쇄 확인 후 진행한다. 양쪽 주입을 마친 뒤 환경변수를 다시 읽도록 Ethos를 교체하고, 동일한 설정으로 승인된 Vercel 새 배포를 준비한다. 예열과 인증된 합성 요청으로만 양쪽 일치를 확인하고 공개 라우트를 복구한다. 어느 한쪽만 갱신되면 닫힌 상태에서 일치하는 쌍을 다시 설정한다. 이전 Vercel 배포는 이전 토큰을 계속 사용하므로, 그 토큰을 승인된 경로에서 복구할 수 없다면 새 토큰을 가진 배포 쌍을 준비한다.

## 전환 검증

- 운영자 경로에서 무인증·잘못된 식별자·크기 초과·다른 경로·동시 요청·연결 취소를 먼저 검증한다. 인증된 합성 요청에서 현재 이름을 `공개 선택권`으로 두고 `공개 선택권 말고 실험실로 바꿔줘` → `실험실`, `자율성` → `자율성`을 확인한다. 성공은 `200`과 `{keyword,source:"qwen"}`, 화면 출처 표기는 **Ethos AI**다. 성공과 실패에 `Cache-Control: no-store`를 확인한다.
- 실제 Qwen으로 각 합성 입력을 최초 로드, 준비 완료 후, 호출 없이 10분 유휴 후, Pod 재시작 직후 포워딩에서 각각 확인한다. 두 입력의 최초 로드 시간을 각각 재려면 로드가 풀린 별도 비공개 실행에서 한 건씩 호출한다. Ethos의 모델 호출 마감은 모든 단계에서 25초다. 실제 호출 한 번과 정확한 결과를 함께 확인하고, 재시작 직후 모델이 비어 있을 때 Service에 Ready 엔드포인트가 없는지 확인한다. 비공개 예열로 준비가 확인될 때까지 공개 라우트를 연결하지 않는다. 타임아웃, OOM, 노드 압력이나 기존 서비스 영향이 있으면 활성화를 보류한다.
- 제한 시험은 테스트 토큰 없이 고정 호스트의 한 경로에서 수행하고, 전달 헤더나 제한용 헤더를 바꿔도 하나의 버스트 한도가 적용되는지 확인한다. 429/413과 `no-store`, 제한된 요청이 애플리케이션에 전달되지 않는 것, 취소가 추론 작업을 끝내는 것까지 검증한다. 증거에는 상태, 호출 수, 이미지·모델 digest, 소요 시간만 기록한다. Vercel·Traefik·Ethos·Ollama의 로그와 추적에서 토큰, 식별자, 요청과 응답 본문이 수집되지 않는 것을 확인한다.

## 롤백과 모델 캐시 복구

1. 공개 경로부터 닫는다. 승인된 운영자가 `ethos-public` 네임스페이스의 `IngressRoute/ethos-public` 하나를 삭제하고 수동 GitOps 선언에서도 그 라우트만 제거해 다음 동기화에서 살아나지 않게 한다. 외부에서 고정 호스트에 정확한 POST를 보내 Ethos 응답에 도달하지 않음을 확인하고 해당 라우트의 부재를 재확인한다. 광범위한 prune 없이 공유 Traefik, 인증서 갱신 경로 및 기존 서비스의 정상 상태를 유지한다.
2. 폐쇄 확인 뒤 Vercel을 마지막 호환 배포로 복원한다. 검증된 이전 Ethos 이미지와 온전한 모델 캐시가 있으면 해당 조합을 수동 동기화하고 비공개 예열·인증·합성 검사를 거친다. 첫 배포라면 DevHub 기능을 비활성화하고 전용 Deployment를 내린다. 어느 경우든 종료 중인 이전 Pod와 새 Pod가 동시에 트래픽을 받지 않게 한다.
3. seed 실패 시 `backoffLimit: 0`으로 종료되므로 실패 사유와 디스크 여유를 확인한다. 성공한 이전 릴리스의 PVC는 그대로 보존한다. 실패한 Job만 대상으로 삭제하고 부분 캐시가 남았다면 사용 중인 Pod와 마운트가 없는 전용 PVC인지 확인한다. 검증된 완전한 캐시가 있으면 해당 버전으로 복원하고, 부분 캐시만 있으면 별도 승인 후 그 실패한 전용 PVC만 정리해 새 PVC와 고유한 이름의 Job으로 다시 시드한다. 새 Job 완료와 digest 일치 전에 런타임을 재개하지 않는다.

`bash scripts/validate-ethos-public.sh`는 Kustomize로 준비 단계와 승인된 형태의 예시 오버레이를 로컬 렌더링하고 Argo 미등록, 스케줄링, 모델 잠금, 격리와 HTTPS 라우트를 검사한다. 운영 클러스터에는 연결하지 않는다.
