# 홈 DevHub Ethos 배포 준비

이 오버레이는 기존 홈 운영 오버레이를 가져와 `devhub-home-gateway`의 `gateway` 컨테이너에 선택적 Secret 참조 두 개와 Gateway 0.0.11 이미지 핀을 적용한다. 같은 `devhub-home-prod` Argo CD 앱이 수동 동기화로 이 경로를 사용한다. 복구용 `overlays/prod`에는 이전 Gateway 0.0.10과 기존 환경 설정이 정의돼 있다. 두 오버레이를 비교하려면 아래 명령을 사용한다.

```sh
bash scripts/validate-devhub-home-ethos.sh
```

## 요청 경계

브라우저는 DevHub의 같은 출처 재작성 경로를 사용한다. Vercel 서버는 기존 홈 터널의 `devhub-api.youngwon.me`로 정확한 `POST /api/devhub/lab/ethos/rewrite`만 보내고, Gateway는 DevHub의 사설 `POST /internal/ethos/rewrite`에 연결한다.

| 설정 | 사용 범위 |
| --- | --- |
| `ethos-service/ETHOS_SERVICE_TOKEN` | Vercel Production 서버와 홈 Gateway의 재작성 인증 |
| `ethos-internal/ETHOS_INTERNAL_TOKEN` | 홈 Gateway와 DevHub의 `web` 컨테이너 간 재작성 인증 |
| `ethos-runtime/ETHOS_OLLAMA_URL` | DevHub 담당이 관리하는 `web`의 선택적 ConfigMap 참조. 기존 분류와 같은 모델 origin의 고정 `/api/chat` |

Secret은 승인된 운영자가 기존 `devhub` 네임스페이스에 별도로 주입한다. Vercel은 서버 전용 Production Secret을 사용한다. 사용자별 식별자는 Vercel의 별도 HMAC 키로 만들고, Gateway는 외부 인증값을 제거한 뒤 내부 전용 자격만 전달한다. 설정값은 승인된 비출력 입력 경로로 전달한다. [Kubernetes Secret](https://kubernetes.io/docs/concepts/configuration/secret/) · [Vercel 환경변수](https://vercel.com/docs/environment-variables/managing-environment-variables)

선택적 참조는 Secret이나 키가 비어 있어도 Gateway Pod의 시작을 허용한다. 후보 애플리케이션 검증에서 재작성만 닫히고 기존 경로가 정상인지 확인한다. DevHub의 내부 토큰이나 모델 URL이 없을 때도 재작성은 모델 요청을 보내기 전에 종료돼야 한다.

## 후속 활성화와 복구

1. [Gateway 0.0.11 릴리스](https://github.com/yw7148/gateway-server/actions/runs/49835584394)의 소스 `def4c4971eeb80b169d21ca74e8fc37336864531`과 `linux/amd64` digest `sha256:ed43014da76045a64b7cdffcb97f7892a80a1640ab6e252f6f8d2fd0ed874028`를 이미지 index와 대조한다. [DevHub 후보 실행](https://github.com/yw7148/devhub/actions/runs/49830593679)의 트리 및 `linux/amd64` digest를 [승인된 DevHub 소스](https://github.com/yw7148/devhub/commit/53b2ba4ec4c5af13bd389d978ebb82545dff6506)와 확인하고, 기존 후보·승격 및 홈 읽기 전용 pull 절차를 따른다. 실제 홈 혼합 검증과 두 이미지의 홈 pull 확인을 마친 뒤에만 배포를 시작한다. 렌더에서 Gateway의 두 참조와 이미지 핀만 달라지는지 확인한다.
2. 전면 경로가 비활성인 상태에서 DevHub 후보를 먼저 배포한다. DevHub는 단일 `Recreate` Deployment이므로 이전 Pod 종료부터 새 Pod 준비까지 짧은 공백이 생긴다. 진행 중인 작업이 정리된 시간대에 변경하고 기존 PVC의 복구 준비, 이전 배포 커밋과 이미지 digest, 새 API 및 기존 서비스의 상태를 확인한다. 기존 Qwen Deployment의 모델·문맥·유휴 설정은 건드리지 않는다. [Kubernetes Deployment](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/#recreate-deployment)
3. DevHub의 후보 imageID와 준비 상태가 확인되면 기존 `devhub-home-prod` 앱의 차이를 검토하고 Gateway Deployment만 수동 동기화한다. Vercel 공개 기능을 켜기 전에 Gateway 준비 상태와 기존 라우팅을 확인한다. 합성 요청으로 외부 토큰 누락, 내부 토큰 누락, 잘못된 메서드, 인증 전 요청량·2 KiB 본문 제한 및 `Cache-Control: no-store`를 검사한다. 비인가 요청은 upstream에 도달하지 않아야 한다.
4. 승인된 비공개 호출에서 `실험실`과 `자율성` 합성 결과, 요청당 실제 Qwen 호출 1회, 25초 마감, 분류 우선 및 바쁜 슬롯의 `503`·`Retry-After`를 확인한다. 상태·호출 수·시간만 관측하고 원문·응답 내용·인증 헤더·식별자는 로그와 추적에서 제외한다. UI는 실패 시 이름과 입력을 유지한다.
5. 롤백 시 Vercel 공개 기능을 끈다. Vercel이 이미 비활성이어도 같은 홈 앱의 소스 경로를 `overlays/prod`로 되돌려 이전 Gateway 0.0.10과 검증된 index `sha256:b1ee6b7bc012bbd529a7aae3af8e5063069991f2685da278ef83cb687d83708a`, 이전 인증 참조 구성을 복원한다. Gateway Deployment만 수동 동기화하고 이전 imageID와 Ready를 확인한다. 직전에 허용된 합성 재작성 요청이 Gateway에서 거부되고 DevHub 재작성 upstream 호출이 0회인지, 기존 API와 분류가 정상인지 확인한다. DevHub도 복구해야 하면 배포 브랜치에서 이전 검증 digest를 복원해 Argo가 같은 상태를 지속 관리하도록 한다.
