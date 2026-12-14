# Ethos 공개 추론 배포 준비

홈 Argo CD가 관리하는 OCI k3s에 Ethos 공개 API와 전용 Qwen을 배치하는 구성이다. `prepare/`는 네임스페이스, 네트워크 정책, 모델 캐시 및 다운로드 Job을 렌더링한다. `templates/`의 런타임, 인증서, HTTPS 경로는 후속 활성화 PR에서 필요한 단계만 운영 오버레이로 가져온다. 현재 루트 Argo CD 앱에 등록된 Ethos 애플리케이션은 없다.

## 배치 조건

OCI의 Traefik 3.6, cert-manager, OCI Vault용 External Secrets Operator와 `local-path` 스토리지를 확인했다. ARM64 2 OCPU 워커는 OS에서 약 6.4 GiB RAM과 17.7 GiB 디스크가 가용했으나 Kubernetes `Ready=Unknown` 및 unreachable taint 상태였다. 기존 1 OCPU 워커의 스케줄러 CPU 여유는 약 600m이다. 제어 노드와 1 OCPU 워커는 배치 후보에서 제외한다.

1. 기존 담당자가 별도로 승인받아 2 OCPU 워커를 복구한다. 여러 번의 Lease 갱신과 `Ready=True`, 노드 압력 부재, 기존 배치 및 서비스 건전성을 확인한다. 등록 전용 taint로 검증하는 경우 전체 해제 시점과 적용 범위를 별도로 조율한다.
2. 이미지 및 캐시를 포함한 여유 디스크가 10 GiB 이상이고, 기존 서비스의 동시 사용을 고려해 가용 RAM 6 GiB와 스케줄 가능 CPU 1300m 이상이 남는지 확인한다. 모델 Pod의 요청은 1300m / 4160 MiB, 상한은 1650m / 5312 MiB다. 승인된 워커에만 `workloads.youngwon.me.node-restriction.kubernetes.io/ethos-public=true` 라벨을 부여한다. PVC는 처음 바인딩된 노드에 종속되며 `local-path`의 용량 표기는 물리 디스크 할당량을 강제하지 않는다.
3. [Ethos 공개 이미지](https://github.com/yw7148/ethos/pull/1)의 검토한 소스 SHA에서 `linux/arm64`를 빌드한다. 네트워크를 차단하고 비루트·읽기 전용 루트 파일시스템에서 내부 상태와 무인증 거부를 확인한다. 별도 게시 승인 후 개인 Docker Hub에 SHA 태그를 게시하고 `docker buildx imagetools inspect`로 배포할 플랫폼 manifest digest를 대조한다. `@ETHOS_IMAGE@`에는 해당 레지스트리 참조와 검증된 digest를 넣는다. 로컬 아카이브의 파일 해시와 구분한다.

홈 k3s는 AMD64 12 CPU와 기존 Cloudflare Tunnel이 있지만 커넥터의 현재 허용 대상은 기존 Gateway다. 홈 독립 배치를 검토할 때는 전용 터널과 고정 HTTPS 호스트, 독립 인증 자격과 모델 캐시, 다른 공개 경로 및 개인 서비스로 연결되지 않는 정책을 별도로 검증한다. OCI와 홈의 응답 시간은 각각 대상 노드에서 측정한다.

## 단계별 활성화

1. 후속 PR에 확정된 배포 파일을 커밋한다. 목적지는 기존 `oci-prod`의 `ethos-public` 네임스페이스, Argo CD 애플리케이션은 수동 동기화로 설정한다. 첫 동기화에는 `prepare/`만 포함한다. Job은 전용 캐시에 Qwen3 4B Instruct 2507 Q4_K_M을 내려받아 모델 manifest SHA256을 검사한다. 다운로드 Job에만 DNS 및 공용 HTTPS egress를 허용한다. 캐시에는 모델 파일만 두며 런타임은 읽기 전용으로 마운트한다. Job이 완료되면 종료 시각, digest, PVC와 실제 디스크 여유를 확인한다.
2. 운영자가 32바이트 난수의 소문자 hex 토큰 하나를 생성해 개인 OCI Vault의 `ethos-public-service-token`과 개인 Vercel DevHub 프로젝트의 Production 서버 전용 `ETHOS_SERVICE_TOKEN`에 같은 값을 전달한다. 승인된 시크릿 입력 경로에서 메모리 또는 표준 입력을 사용하고 값은 화면·클립보드 기록·파일·명령 인자·셸 기록·CI에 남기지 않는다. Vercel에서 Production Secret으로 저장하고 Vite 공개 접두사를 사용하지 않는다. HMAC 키는 별도로 생성하여 Vercel 서버에만 둔다. 값은 조회하지 않고 ExternalSecret 조건 `Ready=True`와 인증된 합성 요청으로 연결을 확인한다. Vercel 환경변수는 새 배포에 적용된다. [Vercel 환경변수](https://vercel.com/docs/environment-variables/managing-environment-variables)
3. 런타임을 추가하고 수동 동기화한다. Ethos의 내부 `GET /healthz`가 200이고 Ollama가 정확한 모델 메타데이터를 제공하는지 확인한다. 프로브는 추론을 시작하지 않는다. 첫 모델 로드가 25초 예산을 넘으면 내부 점검 단계에서 한 번 미리 로드한다. 예열 후 모델이 로드 상태를 유지하는지 확인하고, Pod나 Ollama 재시작 후에는 트래픽을 다시 열기 전에 실제 호출을 재점검한다. 런타임의 외부 egress는 기본 차단되며 11434는 Pod 내부 루프백으로만 열린다.
4. 운영자가 확정한 전용 DNS 호스트가 기존 배포와 충돌하지 않는지 확인하고 Vercel의 고정 목적지로 지정한다. 먼저 인증서와 ACME HTTP-01 허용 정책만 추가해 `Ready=True`, 공개 SNI와 SAN, 신뢰 체인을 검증한다. 인증서 자체는 요청 라우팅을 생성하지 않는다. 이후 별도 승인으로 Traefik 라우트를 추가한다. 443에서 해당 호스트의 정확한 `POST /api/rewrite`만 넘기고 서비스는 4174 내부 ClusterIP에 연결된다. 일반 Pod에서 연결이 차단되는지, GET·다른 경로로 도달할 수 없는지 확인한다. [Traefik IngressRoute](https://doc.traefik.io/traefik/v3.6/reference/routing-configuration/kubernetes/crd/http/ingressroute/)
5. DevHub 서버는 브라우저의 같은 출처 `POST /api/lab/ethos/rewrite`와 JSON `{keyword,prompt}`를 받는다. Origin을 검사하고 고정 HTTPS 목적지에만 서버가 새로 만든 Bearer 토큰과 HMAC-SHA256의 소문자 hex `X-Ethos-Client`를 붙인다. 사용자 인증·식별·전달 헤더를 신뢰하거나 리디렉션을 따라가지 않는다. 요청 제한은 본문 2 KiB, 이름 24자, 문구 180자, 분당 전체 24건·식별별 6건, 단일 추론 및 대기열 없음이다. 모델 호출 제한은 25초다. 서버는 연결 종료 시 upstream을 취소하고 실패 상태와 가능한 `Retry-After`를 전달한다. 브라우저는 이름과 입력을 유지하고 재시도를 제공한다.

## 전환 검증과 복구

- 운영자 경로에서 무인증·잘못된 식별자·크기 초과·다른 경로·동시 요청·연결 취소를 먼저 검증한다. 인증된 합성 요청에서 현재 이름을 `공개 선택권`으로 두고 `공개 선택권 말고 실험실로 바꿔줘` → `실험실`, `자율성` → `자율성`을 확인한다. 성공은 `200`과 `{keyword,source:"qwen"}`, 화면 출처 표기는 **Ethos AI**다. 성공과 실패에 `Cache-Control: no-store`를 확인한다.
- 요청마다 실제 모델 호출 한 번을 확인하고 최초 로드와 준비 후의 처리 시간을 따로 남긴다. 증거에는 상태, 호출 수, 모델 릴리스 digest, 소요 시간만 기록한다. Traefik 라우트 액세스 로그 및 추적과 Ollama 표준 출력은 비활성이다. Vercel과 앱의 실제 운영 로그 설정에서 본문·토큰·식별자·모델 응답이 수집되지 않는 것을 별도로 점검한다.
- 25초 마감 초과, OOM, 노드 압력, 다른 서비스 영향, 노출 경계 위반 시 전환을 보류한다. 이미 연결했다면 Vercel의 이전 배포로 되돌리거나 전용 라우트를 먼저 제거하고, 이전 검증 digest가 있으면 Argo CD에서 그 리비전을 수동 동기화한다. 첫 배포라면 앱을 비활성화하고 전용 Deployment를 내린다. 모델 캐시는 롤백 기간 동안 보존한다. 폐기 승인 후 전용 PVC와 DNS·인증서·시크릿만 정리한다.
- 토큰 교체 시 라우트를 잠그고 Vault 갱신, ESO 준비, Ethos 재기동, 일치하는 Vercel 새 배포와 합성 검증 순서를 따른다. 이전 버전이 필요하면 Vault 버전과 이전 Vercel 배포를 함께 복구한다.

`bash scripts/validate-ethos-public.sh`는 Kustomize로 준비 단계와 승인된 형태의 예시 오버레이를 로컬 렌더링하고 Argo 미등록, 스케줄링, 모델 잠금, 격리와 HTTPS 라우트를 검사한다. 운영 클러스터에는 연결하지 않는다.
