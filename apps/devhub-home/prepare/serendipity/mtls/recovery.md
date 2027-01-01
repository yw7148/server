# 홈 점검창과 비용 원장 복구

복귀 기준은 현재 홈의 DevHub deploy `4238098`, Gateway `0.0.13`과 수동 `overlays/ethos-preparation`이다. 후보는 DevHub #26의 `deploy/serendipity-web` Component와 Gateway #19를 함께 고정한다. 서버 #47의 검토용 이미지 핀은 활성화 승인에 사용할 수 없다. 후보의 서명과 다이제스트, 양쪽 TLS 역할, web Service 선택자 세 개, 독립 CA 두 개, 전용 생성 경로와 기존 8080·8081 경계가 실제 환경에서 일치해야 한다.

## 짧은 단일 Web 점검창

1. 점검창 밖에서 릴리스·복귀 렌더와 확인 목록을 준비한다. 기존 CronJob은 UTC 00·06·12·18시에 실행한다. 최근 성공을 확인하고 다음 예약으로부터 충분히 떨어진 구간을 선택한다. 기존 백업 Job 및 같은 PVC를 쓰는 작업이 종료됐는지 확인한다. `Forbid`는 같은 CronJob의 Job끼리만 막는다. 예약과 겹치면 연기한다. 별도 승인으로 예약을 조정한 경우 이미 실행 중인 Job과 재개 직후 보충 실행도 확인한다. [Kubernetes CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/)
2. 발송과 공개 생성 진입부터 닫고, 진행 중 요청과 미정산 예약을 대조한다. 점검창에서 일반 쓰기도 멈추고 기존 Web/Hermes Pod가 종료돼 두 PVC를 쓰는 프로세스가 사라졌는지 확인한다. 같은 노드에 붙는 RWO는 여러 Pod의 쓰기를 막는 잠금이 아니다. [Kubernetes Recreate](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/#recreate-deployment)
3. 이미 존재하는 두 파일의 정지 시점 사본을 만들고 승인된 보호 저장소에 보존한다. 백업 프로세스 종료 뒤 Web 후보를 한 번 `Recreate`한다. PVC는 유지한다. 원장이 없으면 신규 원장임과 공급자 미사용을 별도 확인하고 승인된 관리 절차로 준비한다. 이후 첫 발송 전에 새 원장까지 포함한 백업과 격리 복구 증거를 확보한다.
4. 새 Pod의 두 PVC 마운트, 기존 readiness, 일반 REST·인증된 MCP·Tempo·Ethos, 전용 8443을 각각 확인한다. 활성 connector 각각의 같은 Pod 안에서 정확한 OPTIONS로 18081과 첫 TLS 구간을 확인한다. 공급자를 끈 별도 합성 POST로 둘째 TLS를 검증한다. 잘못된 Host·메서드·쿼리·Worker·평문·위조 피어의 발송 차단도 확인한다. Gateway·릴레이는 별도 롤링할 수 있다. Tunnel은 마지막에 적용하고 모든 connector의 버전을 대조한다. `SERENDIPITY_PROVIDER`는 시작 시 환경 설정이라 비활성 시험 뒤 변경이 필요하면 Web을 한 번 더 교체해야 한다. 유료 경계를 완화해 교체를 줄이지 않는다.

후보 이미지 예열, 기존 백업 종료 확인, 보호 저장소와 복귀 렌더 확인은 정지 전에 끝낸다. 기존 Web 종료부터 PVC 정리, 두 파일 사본 생성, 새 Web 기동과 readiness까지는 한 정지 구간으로 묶을 수 있다. 실제 환경에서 공급자를 끈 후보를 먼저 시험한 뒤 시작 환경의 공급자 값을 바꾸는 순서라면 두 번째 Web 교체를 피할 수 없다.

중단 예산에는 요청 드레인, Pod 종료, 사본 생성, 볼륨 정리·마운트, 이미지 준비 및 readiness를 포함한다. 기존 Pod의 시작→Ready 한 번이나 Deployment 진행 기한으로 다음 중단 시간을 산정할 수 없다. 실제 후보와 저장소의 시간 증거가 확보되기 전에는 점검창 길이를 확정하지 않는다.

## 두 파일을 한 복구 단위로 보존

기존 6시간 백업은 `/state/tasks.sqlite3`만 보관한다. 비용 원장은 같은 볼륨의 별도 `tasks.sqlite3.serendipity.sqlite3`다. SQLite Backup API는 파일별로 일관된 사본을 만들지만 서로 다른 WAL DB의 공통 시점은 보장하지 않는다. 두 파일의 전체 쓰기가 멈췄을 때만 사본을 묶는다. 이 준비물은 백업의 클러스터 등록, 예약, 권한, 업로드 경로를 담지 않는다. [SQLite Backup API](https://www.sqlite.org/backup.html) · [SQLite WAL](https://www.sqlite.org/wal.html)

- 승인된 정지 점검에서 `python3 recovery-pair.py stage <source-directory> <new-private-directory> --writers-stopped`로 생성한다. 플래그는 운영자가 확인한 정지 조건을 표시한다. 완료 표식 `pair.json`과 두 파일을 함께 보존하고, 반환된 manifest SHA-256은 별도로 보호한다. 승인된 PVC 외부 저장소에서 꺼낸 사본은 `python3 recovery-pair.py verify <isolated-directory> <approved-manifest-sha256>`로 검증한다.
- 파일 무결성, 필수 스키마 및 manifest 일치를 확인한다. 이미 미정산인 예약과 fence도 사본에 보존한다. 과거의 온전한 원장까지 구분하려면 운영자가 공급자 측 서울 달력 월의 실제 지출·미정산과 승인 기간·원장 식별자·fence를 독립 대조해야 한다. 잔액 후퇴, 보류나 fence의 임의 해제 및 불확실한 원장의 초기화는 허용하지 않는다.
- 첫 발송 전에 두 파일의 보존·격리 복구와 이후 보존 주기·책임자를 승인받는다. Hermes 볼륨까지 복구해야 하는 경우 같은 쓰기 정지 구간에서 별도 승인된 방법으로 그 PVC도 보존한다.

정기 보존에 필요한 최소 변경은 기존 스냅샷 단계가 두 파일을 한 작업에서 보존하고, 두 사본의 검증·보관이 끝난 뒤 완료 manifest를 남기는 것이다. 기존 위치에 보존하려면 현재 작성 범위와 복구 담당자의 읽기 권한이 두 사본 및 manifest까지 보호하는지 먼저 확인한다. 한 시점의 쌍이 필요하면 두 작성자를 함께 멈추는 구간을 매번 확보해야 한다. 그 구간을 만들 수 없는 상태에서 파일별 라이브 사본을 하나의 시점으로 승인하지 않는다. 현재 CronJob이나 보관 권한의 변경은 이 준비물에 포함하지 않는다.

## 복귀

발송과 프론트 플래그를 먼저 닫는다. 확인된 현재 상태에서만 Tunnel을 원래 규칙으로 복귀하고, 일반 경로 확인 뒤 릴레이·Gateway를 이전 이미지로 되돌린다. DevHub `4238098`은 공급자 설정이 남아 있으면 일반 8080에서 유료 경로를 열 수 있으므로, 공급자 활성화를 제거한 렌더를 먼저 확인하고 Web을 되돌린다. 이미지 복귀에서 PVC와 원장을 유지한다. 데이터 손상이 확인된 경우만 별도 승인으로 격리 검증한 한 쌍을 복원한다. 데이터 복원 후 정산이 불명확하면 발송을 닫은 채 일반 서비스만 복구한다.
