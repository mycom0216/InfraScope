# Docker Compose로 InfraScope 실행하기

기본 구성은 한 대에서 HTTPS를 통해 사용하는 **Linux 컨테이너 한 개와 SQLite 볼륨 한 개**다. Linux Docker Engine 또는 Windows의 Linux 컨테이너 모드 Docker Desktop에서 저장소 루트를 작업 폴더로 사용한다. [Compose CLI](https://docs.docker.com/reference/cli/docker/compose/up/)의 `up --wait`를 지원하는 버전과 8443 포트가 필요하다.

- 호스트에는 `127.0.0.1:8443`만 게시한다. 서버는 인증서 이름과 Host 헤더를 `localhost:8443`으로 확인한다. 브라우저 주소는 **https://localhost:8443** 이다.
- [Dockerfile](../Dockerfile)은 Python 3.14와 기본·연동 의존성을 설치하고 UID/GID 10001로 실행한다. [빌드 허용 목록](../.dockerignore)에 든 코드·화면·모델·매뉴얼·실습 관측만 복사한다. 개인 DB, 운영망 주소, 인증서·키, 비밀번호, 개발 도구와 테스트 자료는 이미지에 넣지 않는다.
- [Compose 구성](../compose.yaml)은 이미지 파일 시스템과 TLS 폴더를 읽기 전용으로 유지하고 `/state`에 쓰기 가능한 named volume을 연결한다. 운영체제의 영구 서비스, 사용자 클러스터 또는 외부 알림 채널을 자동으로 등록하지 않는다.

## 1. 인증서 준비

`local/tls`에 `server.crt`와 `server.key` 두 파일만 준비한다. 서버 인증서에는 `DNS:localhost`가 포함되어야 한다. 비공개 키는 무인 시작을 위해 별도 입력 없이 읽을 수 있어야 한다. 파일 접근 권한을 실행 주체로 제한한다. **기존 키가 있는 경로에 새 인증서를 덮어쓰지 않는다.** 개인 키를 저장소에 추가하지 않는다.

아래 명령은 처음 만든 실습 폴더에서만 사용한다. 이틀 뒤 만료되는 자체 서명 실습 인증서를 만든다. 실제 사용에는 사용자 브라우저가 신뢰하는 발급자의 인증서를 준비한다. 실습 명령으로 호스트의 신뢰 저장소를 변경하지 않는다.

### Linux

```sh
mkdir -p local/tls
test ! -e local/tls/server.key && test ! -e local/tls/server.crt && \
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=localhost \
    -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
    -keyout local/tls/server.key -out local/tls/server.crt
```

일반적인 Linux 엔진에서 숫자 UID 10001이 개인 키를 읽을 수 있도록 파일 소유권 또는 ACL을 지정한다. 아래 값은 새로 만든 실습 키와 사용자 ID 매핑이 없는 Linux 엔진에 한해 적용한다. rootless 또는 사용자 네임스페이스를 쓴다면 해당 매핑을 먼저 확인한다.

```sh
chmod 0600 local/tls/server.key
sudo chown 10001:10001 local/tls/server.key
```

### Windows PowerShell

Linux 컨테이너 모드에서 Docker Desktop이 프로젝트 경로를 읽을 수 있어야 한다. OpenSSL이 PATH에 없으면 설치된 실행 파일 경로를 사용한다. 개인 키에는 Windows 파일 시스템 권한을 적용한다.

```powershell
New-Item -ItemType Directory -Force -Path .\local\tls | Out-Null
if ((Test-Path .\local\tls\server.key) -or (Test-Path .\local\tls\server.crt)) {
    throw "기존 인증서 파일을 보존하세요."
}
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=localhost -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' -keyout .\local\tls\server.key -out .\local\tls\server.crt
```

## 2. 최초 등록과 시작

```sh
docker compose config --quiet
docker compose build monitor
docker compose run --rm monitor --check --db /state/history.sqlite3
docker compose run --rm monitor --init-admin --db /state/history.sqlite3
docker compose up -d --wait --wait-timeout 100 monitor
docker compose ps
```

1. 최초 빌드에는 공식 이미지와 패키지를 받기 위한 네트워크가 필요하다. 매 실행마다 다시 빌드할 필요는 없다.
2. `--check`는 파일과 임시 DB 생성 가능 여부 등을 확인한다. 일반 실행 전 TLS 접속이나 로그인 성공을 보장하지 않는다.
3. 관리자는 **최초 한 번만** 대화형 터미널에서 등록한다. `--init-admin`에 `-T`를 추가하지 않는다. [일회용 컨테이너](https://docs.docker.com/reference/cli/docker/compose/run/)에서 입력한 관리자가 동일한 `/state/history.sqlite3`에 남는다. 기존 DB가 있으면 등록 명령을 생략한다.
4. 로컬에서 신뢰 경로를 명시해 검사하려면 아래 명령을 사용한다. Windows PowerShell에서는 필요에 따라 `curl.exe`를 사용한다. 인증서 검증 생략 옵션을 사용하지 않는다.

```sh
curl --cacert local/tls/server.crt https://localhost:8443/ready
```

정상 응답은 `{"ready":true}`다. 브라우저가 자체 서명 인증서를 신뢰하지 않으면 위 CLI로 진단하고 브라우저에서 사용할 신뢰된 인증서를 별도로 준비한다. 운영센터는 등록한 관리자·운영자에게만 표시된다.

## 3. 점검과 종료

```sh
docker compose logs --tail 80 monitor
docker compose stop monitor
docker compose up -d --wait --wait-timeout 100 monitor
docker compose down
```

- 기본 healthcheck는 15초마다 이름과 인증서를 확인하고 HTTPS `/ready`를 조회한다. 초기 준비 시간 15초, 요청 제한 6초, 연속 실패 기준 4회다. `unhealthy`는 진단 신호다. `restart: unless-stopped`는 프로세스 종료에 반응하고 상태 표시만으로 자동 재시작하지 않는다.
- `docker compose down`은 기본적으로 [named volume](https://docs.docker.com/engine/storage/volumes/)을 보존한다. 운영 기록을 보존하려면 볼륨 삭제 옵션을 붙이지 않는다. 프로젝트 이름이나 폴더 이름이 바뀌면 다른 볼륨을 사용하게 될 수 있다. 업데이트 전 별도로 백업하고 별도 경로에서 복구를 시험한다.
- 처음 시작했는데 관리자 등록이 반복되면 실행·등록할 때 서로 다른 프로젝트 이름 또는 DB 경로를 사용했는지 확인한다. 키를 읽을 수 없으면 실행 UID와 호스트의 파일 권한을 확인한다. TLS가 만료되면 새 인증서·키를 준비한 후 서비스를 재시작한다.
- 컨테이너를 종료하면 해당 수집기도 멈춘다. CPU·메모리·디스크는 Linux 컨테이너 안의 관측 범위다. 호스트 자원 측정이 필요하면 별도 [Agent](connectors.md)를 해당 PC에서 실행한다.

## 4. 실습 환경을 확장할 때

기본 HTTPS 구성에 외부 관제 대상은 없다. `--targets`, `--connectors`, `--operations` 옵션이 필요하면 운영자가 준비한 파일만 읽기 전용으로 연결하고 기존 실행 인수를 유지한다. 아래 내용은 예시다. `local/settings/targets.json`에 접근이 허용된 서비스만 지정한다. 호스트가 사용할 설정은 자동으로 이미지에 넣지 않는다.

```yaml
services:
  monitor:
    volumes:
      - ./local/settings:/settings:ro
    command:
      - --db
      - /state/history.sqlite3
      - --no-browser
      - --bind
      - 0.0.0.0
      - --port
      - "8443"
      - --server-name
      - localhost
      - --tls-cert
      - /tls/server.crt
      - --tls-key
      - /tls/server.key
      - --targets
      - /settings/targets.json
```

운영 설정은 저장소 밖의 별도 파일로 보관하고 두 번째 `-f`로 지정한다. 예를 들어 `docker compose -f compose.yaml -f ../scope.override.yaml config --quiet`로 검토한 다음 같은 두 파일을 지정해 실행한다. 컨테이너 내부의 127.0.0.1은 그 컨테이너 자신이다. 다른 서비스는 승인된 주소와 인증서 이름으로 연결한다. 기본 이미지에는 호스트 도커 소켓, `kubectl`, `pg_dump`, `pg_restore`가 포함되지 않는다. 이런 도구가 필요한 기능에는 별도 실행 환경이 필요하다.

## 5. 검증 범위

[Compose 통합 검사](../.github/workflows/compose.yml)는 GitHub의 격리된 Ubuntu 러너에서 이미지를 빌드한다. 실습용 인증서와 임시 계정을 사용해 HTTPS 준비 상태, 인증 전 401, 관리자 로그인, AI 모델, 운영센터와 메모 저장을 확인한다. 컨테이너를 강제로 교체한 뒤 다시 로그인해 동일한 이력이 남았는지 검사한다. CI에서만 해당 작업의 임시 볼륨을 정리한다. 결과는 [워크플로 실행 기록](https://github.com/mycom0216/InfraScope/actions/workflows/compose.yml)에서 확인한다. 실제 사용자의 Windows Docker Desktop, 운영 DNS, 사내 인증서와 방화벽 구성은 검증 범위에 포함되지 않는다.
