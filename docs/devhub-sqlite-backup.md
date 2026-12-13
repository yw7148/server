# DevHub 운영 SQLite 백업

홈 k3s의 `devhub/devhub-sqlite-backup` CronJob은 `Etc/UTC` 기준 00:00, 06:00, 12:00, 18:00에 실행된다. 한국 시간으로는 03:00, 09:00, 15:00, 21:00이다. 중첩 실행은 `Forbid`로 제한하며, 예정 시각에서 15분 넘게 지난 실행은 건너뛴다. 각 Job의 실행 시간은 최대 30분이다.

SQLite online backup API는 운영 PVC의 읽기 전용 마운트에서 `/state/tasks.sqlite3`를 열고 커밋된 WAL을 포함해 독립 파일을 만든다. 스냅샷의 무결성, SHA-256, 주요 테이블 건수를 확인한 뒤에만 별도 컨테이너가 단일 PUT을 실행한다. 각 파일은 `tasks/<UTC 타임스탬프>-<UUID>.sqlite3`에 저장된다. 실행 컨테이너는 전용 버킷의 해당 prefix에서 새 객체 생성만 할 수 있다.

OCI Terraform의 `devhub-backup.tf`가 춘천 리전의 비공개 `youngwon-devhub-prod-sqlite-backups` 버킷과 운영 정책을 관리한다. OCI는 30일이 지난 객체를 수명주기 규칙에 따라 삭제한다. 삭제 시각은 OCI의 수명주기 평가 주기에 따른다.

## 운영 적용

1. 홈 서버의 기존 `~/terraform` 운영 checkout과 state를 사용한다. 병합된 커밋으로 fast-forward한 뒤 기존 운영 환경으로 plan을 저장하고, 변경이 DevHub 백업 리소스에 한정되는지 확인한 후 그 plan을 적용한다.
2. 같은 operator에서 아래 절차로 업로더의 전용 API 서명 키를 등록한다. 파일 내용은 출력하지 않는다. `kubectl`은 홈 클러스터를 대상으로 실행한다.

```sh
umask 077
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
terraform output -json devhub_backup > "$stage/infra.json"
user_id=$(jq -r .user_id "$stage/infra.json")
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$stage/key.pem" 2>"$stage/keygen.log"
openssl pkey -in "$stage/key.pem" -pubout -out "$stage/key.pub"
fingerprint=$(oci iam user api-key upload --user-id "$user_id" --key-file "$stage/key.pub" \
  --query 'data.fingerprint' --raw-output)
jq -r --arg fingerprint "$fingerprint" '
  "[DEFAULT]\nuser=\(.user_id)\ntenancy=\(.tenancy_id)\nregion=\(.region)\nnamespace=\(.namespace)\nfingerprint=\($fingerprint)\nkey_file=/oci/key.pem"
' "$stage/infra.json" > "$stage/config"
kubectl -n devhub create secret generic devhub-sqlite-backup-oci \
  --from-file=config="$stage/config" --from-file=key.pem="$stage/key.pem" \
  --dry-run=client -o yaml |
  kubectl apply --server-side --field-manager=devhub-backup-operator -f -
```

3. `server-root`의 AppProject 변경이 동기화된 뒤 `devhub-home-prod`를 승인된 GitOps revision에 동기화한다. CronJob의 스케줄, 시간대, `suspend=false`, `concurrencyPolicy=Forbid` 및 최근 Job 상태를 확인한다.
4. 첫 정기 실행을 기다리거나 다음 스케줄까지 30분 이상 남았고 이전 예정 시각에서 15분이 넘었으며 활성 Job이 없을 때만 `kubectl -n devhub create job --from=cronjob/devhub-sqlite-backup <고유한-job-이름>`으로 첫 백업을 실행한다. 수동 Job은 CronJob의 중복 제어 대상이 아니다. 성공한 Job의 `upload` 로그에는 객체 이름, SHA-256, 건수만 남는다.

키 교체 시 새 API 키를 등록해 동일 Secret을 갱신하고 새 Job의 업로드를 확인한 뒤 이전 키를 제거한다.

## 격리 복원 검증

홈 운영 API 자격으로 버킷의 `public-access-type`이 `NoPublicAccess`인지 확인한다. `oci os object-lifecycle-policy get`으로 `objects` 대상의 활성 `DELETE`, `30 DAYS` 규칙을 확인한다. 업로더의 쓰기 전용 자격은 복원에 사용하지 않는다.

```sh
umask 077
restore_dir=$(mktemp -d)
trap 'rm -rf -- "$restore_dir"' EXIT
kubectl -n devhub logs "job/$job" -c upload > "$restore_dir/expected.json"
object=$(jq -r .object "$restore_dir/expected.json")
oci os object get --region ap-chuncheon-1 --bucket-name youngwon-devhub-prod-sqlite-backups \
  --name "$object" --file "$restore_dir/restored.sqlite3" --no-multipart > /dev/null
python3 apps/devhub-home/overlays/prod/devhub-sqlite-backup.py \
  verify "$restore_dir/restored.sqlite3" "$restore_dir/expected.json"
```

검증은 내려받은 파일을 독립 SQLite DB로 읽고 `integrity_check=ok`, 업로드한 동일 스냅샷의 SHA-256 및 테이블별 건수 일치를 요구한다. Job 로그가 만료되면 객체 HEAD 응답의 `opc-meta-sha256` 및 JSON 문자열 `opc-meta-counts`를 각각 `sha256` 및 `counts` 필드로 저장해 같은 명령에 전달할 수 있다.
