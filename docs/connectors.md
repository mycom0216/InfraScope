# 읽기 전용 인프라 연동

운영센터에서 **등록한 서비스와 장비만** 확인한다. `--connectors`를 생략하면 아래 수집기를 시작하지 않는다. 웹 브라우저에서 접속 주소나 임의 명령을 입력할 수 없다. 등록한 대상 중 일부가 응답하지 않아도 다른 대상의 관측은 독립적으로 계속된다.

## 첫 실습

저장소 루트에서 Python 3.14 가상환경을 활성화한다. 실행 PC에서 기본 의존성을 설치하고, PostgreSQL 또는 SNMPv3를 쓸 때 추가 패키지를 설치한다.

```sh
python -m pip install -r requirements.txt
python -m pip install -r requirements-connectors.txt
```

1. [구성 예](../examples/connectors.example.json)에서 실제 사용할 항목만 선택해 접근 권한을 제한한 별도 파일에 JSON 배열로 저장한다. 아래의 한 항목짜리 실습만으로 시작할 수 있다. 일곱 항목 모두를 사용하려면 각 응답 서비스가 별도로 필요하다.
2. Agent가 실행될 터미널과 InfraScope가 실행될 터미널 양쪽에 같은 `INFRASCOPE_AGENT_TOKEN`을 지정한다. 영문·숫자·마침표·밑줄·물결표·하이픈으로 된 무작위 24~256자다. 공용 기본값은 없다. 비밀 관리 도구로 설정하고 공개 저장소, 명령행 인수, 캡처 화면에 넣지 않는다.
3. Agent 쪽에서 `python -X utf8 tools/infra_agent.py --port 9128`을 실행한다. 서버 쪽에서 `python -X utf8 launcher.py --connectors local/connectors.json`을 실행한 다음 관리자로 로그인해 **운영센터**를 연다. 설정을 바꾸면 서버를 다시 시작한다. `--check`는 연동 파일의 형식만 검사하므로 실제 접속과는 구분한다.

```json
[
  {"kind":"agent","name":"실습 PC","host":"127.0.0.1","port":9128,"https":false,"interval":10}
]
```

설정은 64 KiB 이하 UTF-8 JSON, 항목은 1~16개다. `name`은 1~40자이며 한글·영문·숫자·공백·마침표·밑줄·하이픈을 허용한다. 관제 대상 전체에서 고유해야 한다. 지표와 장애 이력은 이 별칭을 사용하므로 다른 장비에 같은 별칭을 재사용하지 않는다. `interval`은 초 단위로 5~600, 기본 30이다. 수집을 기다리는 동안 또는 마지막 표본이 `max(20초, interval × 3)`을 넘기면 미확인 상태다. 수신 방식의 Syslog는 별도 5분 창을 쓴다. 인증·형식 오류도 **미확인**이다. 연동 실패와 업무 서비스의 실제 중단을 따로 판단한다.

## 1. Windows·Linux Agent

- Agent PC에는 `tools/infra_agent.py`와 기본 `requirements.txt` 의존성이 필요하다. `--disk`로 해당 PC에서 읽을 수 있는 디렉터리를 지정한다. 생략하면 홈 디렉터리의 볼륨을 사용한다.
- 서버가 인증된 `GET /v1/metrics`로 CPU·메모리·디스크 사용률과 디스크 전체·사용·여유 바이트를 읽는다. CPU는 150ms 구간을 측정한다. Agent는 동시 요청에 대비해 1초간 측정값을 공유한다. `warn_pct` 기본값은 90이며 한 지표라도 이 값 이상이면 주의다.
- 원격 접속은 고정 IP와 TLS 인증서·키를 함께 지정한다. 아래 예시 주소·경로는 실제 환경에 맞게 바꾼다. Agent가 사용하는 인증서의 이름과 서버 설정의 `host`가 일치해야 한다. 서버의 `ca_file`은 사설 인증기관을 쓰는 경우에만 지정한다. 두 호스트의 시계를 동기화한다.

```sh
python tools/infra_agent.py --bind 192.0.2.20 --port 9128 --disk /srv --tls-cert /secure/chain.pem --tls-key /secure/private.key
```

```json
[{"kind":"agent","name":"주문 서버","host":"agent.example.org","ca_file":"/secure/ca.pem","token_env":"ORDER_AGENT_TOKEN"}]
```

Agent·Prometheus·Docker는 HTTPS가 기본이다. `https:false`는 명시한 루프백 IP에서만 허용한다. 토큰은 `token_env`에 적은 환경 변수에서 가져온다. 다른 주소로 리디렉션하지 않으며 각 JSON 응답은 최대 1 MiB까지 읽는다. 네트워크 접근은 허가된 관제기 주소만 허용하도록 서버 운영자가 제한한다.

## 2. SNMPv3 인터페이스

**Windows 소스 실행에서는 Python의 UTF-8 모드를 켠다.** 기본 문자 인코딩이 CP949인 환경에서는 PySNMP가 포함한 UTF-8 MIB 파일을 읽을 때 오류가 발생할 수 있다. 다음 명령은 해당 프로세스에만 UTF-8을 적용한다.

```powershell
.\.venv\Scripts\python.exe -X utf8 launcher.py --connectors local\connectors.json
```

[IF-MIB](https://www.rfc-editor.org/rfc/rfc2863.html)의 고정 항목에 대해 [PySNMP](https://pypi.org/project/pysnmp/)를 사용한다. `host`는 장비의 단일 IP, `port`는 기본 161/UDP다. 장비 관리자가 지정한 `if_index` 한 개와 읽기 계정 `user`가 필요하다. SHA-256 인증과 AES-128 암호화가 적용되는 authPriv만 지원한다. `auth_env`와 `priv_env`는 서로 다른 비밀 환경 변수 이름이며 각 값은 최소 8자다. 장비에서 조회 가능한 항목을 아래 네 개로 제한한다.

| 항목 | 요청 OID 뒤에 인터페이스 번호를 붙인다 | 용도 |
|---|---|---|
| ifOperStatus | 1.3.6.1.2.1.2.2.1.8 | 1은 동작, 2·6·7은 비활성, 나머지는 확인 필요 |
| ifHCInOctets | 1.3.6.1.2.1.31.1.1.1.6 | 수신 누적 바이트 |
| ifHCOutOctets | 1.3.6.1.2.1.31.1.1.1.10 | 송신 누적 바이트 |
| ifCounterDiscontinuityTime | 1.3.6.1.2.1.31.1.1.1.19 | 카운터 연속성 확인 |

SNMP GET 한 번에 지정한 네 항목을 요청한다. 장비 탐색, WALK, SET을 하지 않는다. 64비트 카운터를 제공하지 않는 장비는 지원하지 않는다. 최초 관측, 누적량 감소 또는 불연속 시각 변경 후에는 속도를 계산하지 않는다. 이후 두 점의 차이를 경과 초로 나누어 초당 바이트로 표시한다.

## 3. Prometheus

[즉시 조회 API](https://prometheus.io/docs/prometheus/latest/querying/api/#instant-queries)에 지표명 `metric`과 정확히 일치할 레이블 `labels`를 전달한다. 포트 기본값은 9090이다. 결과는 한 시계열이어야 한다. 여러 개가 나오면 `job`과 `instance`를 구체화한다. `up`의 값이 0이면 수집 대상 응답 실패로 표시한다. 선택한 `warn_above` 초과는 주의다. 반환 시간은 Prometheus의 평가 시각으로 원본 계측기 수집 시각과 다를 수 있다. 전체 PromQL 문장·범위 질의는 받지 않는다.

## 4. Syslog

전용 단일 IPv4 수신 주소 `bind`, 송신자 단일 IPv4 `source`와 UDP `port`를 지정한다. 기본 포트는 5514다. [Syslog 우선순위](https://www.rfc-editor.org/rfc/rfc5424.html#section-6.2.1) 앞부분이 올바른 4 KiB 이하 메시지에서 심각도와 고정 오류 분류만 남긴다. 호스트명, 구체적인 경로와 메시지 원문은 반환하지 않는다. 운영 분석에는 HTTP 상태 코드, 연결 거부, 시간 초과, 인증 실패, 메모리·디스크 문제 등 정해진 분류명만 사용한다.

최근 5분·최대 40건을 메모리에 보관한다. 심각도 0~3은 실패, 4는 주의, 5~7만 있으면 정상이다. 수신 기록이 없으면 미확인이다. 집계와 원인 후보는 현재 수신 창의 요약이다. UDP에는 전달 보장이나 발신자 인증이 없다. 보호된 관리망이나 인증된 중계기의 루프백에서만 사용한다. 재시작하면 분류 목록은 비워진다. `interval`은 수신 포트를 열지 못했을 때의 재시도에만 적용한다.

## 5. TLS 인증서

기본 443 포트에서 인증서 체인과 이름을 확인하고 만료 시각 `expires_at`과 남은 일수 `days_left`를 반환한다. `warn_days`는 기본 30일이다. 설정 일수 이내면 주의, 만료되었거나 이름·체인이 유효하지 않으면 실패다. 만료된 인증서를 검사하기 위해 신뢰 검사를 건너뛰지 않는다. 인증서 갱신은 직접 관리한다.

## 6. PostgreSQL

대상 한 개의 `host`, `database`, `user`, `password_env`를 지정한다. 기본 포트는 5432다. 읽기 전용 계정에는 해당 DB 접속과 [pg_stat_database](https://www.postgresql.org/docs/current/monitoring-stats.html#MONITORING-PG-STAT-DATABASE-VIEW)의 현재 DB 통계를 읽을 권한만 부여한다. 원격 연결은 `verify-full`을 사용한다. 시스템 CA를 사용할 수 없다면 `ca_file`로 신뢰 인증서를 지정한다.

접속·전체 점검 지연(ms), 접속 세션 수를 확인한다. `warn_ms`는 전체 점검 시간에 적용하며 기본 800ms다. 두 번째 정상 표본부터 누적 커밋·롤백 변화량으로 초당 처리량을 계산한다. DB 자체 통계 갱신 지연과 관제용 쿼리의 영향이 포함된다. 이 설정은 관제 대상 DB의 상태 조회용이며 InfraScope 자체 데이터 저장소 설정과 독립적이다.

## 7. Docker

[Engine API](https://docs.docker.com/reference/api/engine/)에서 `container`로 명시한 Linux 컨테이너의 `GET /containers/{name}/json`과 `GET /containers/{name}/stats?stream=false&one-shot=true`만 호출한다. 시작 중·재시작·중지·상태 검사 실패를 구분한다. 메모리 사용과 한도, 재시작 수, 두 번째 정상 표본부터 논리 코어 1개 기준 CPU 사용률과 네트워크 처리량을 표시한다. CPU는 100%를 넘을 수 있다.

운영 시에는 위 두 GET 경로만 허용한 전용 HTTPS 프록시와 `token_env` 사용을 권장한다. mTLS를 쓰면 `client_cert`와 `client_key`를 모두 지정한다. 네트워크 포트 기본값은 2376이다. 로컬 Linux 실습에서만 아래와 같이 절대 경로를 명시할 수 있다.

```json
[{"kind":"docker","name":"실습 컨테이너","host":"127.0.0.1","https":false,"unix_socket":"/var/run/docker.sock","container":"infrascope-check"}]
```

Docker 소켓 자체에는 관리 권한이 있으므로 읽기 전용으로 마운트해도 API 호출 권한까지 제한되지는 않는다. 전용 격리 환경 이외에는 소켓 직접 연결을 피한다. 컨테이너 세부 조회 응답에는 환경 변수가 포함될 수 있다. 수집기는 필요한 숫자와 분류만 남긴다. 원격 셸, 명령 실행과 컨테이너 변경 기능은 제공하지 않는다.

## 재현 방법

[Ubuntu 격리 실험 기록](https://github.com/mycom0216/InfraScope/actions/runs/51552435860/job/159327505947)에서 SNMPv3 루프백 통계, HTTPS Agent 인증 거절과 정상 응답, 인증서 만료 경고, PostgreSQL 세션·연결 시간·초당 거래량, Docker 자원, Prometheus의 자체 수집 값 `up=1`을 확인했다. 장비 대신 일회용 PySNMP 서버와 컨테이너를 이용한 실험이다.

- `python -m pytest -q tests/test_connectors.py`는 설정 검증, 임시 UDP 송수신, 루프백 HTTP, 모의 Docker 응답, 카운터 리셋과 만료 처리를 검사한다.
- `python -X utf8 tools/check_connectors.py --snmp --tls`는 임시 SNMPv3 장비와 HTTPS Agent를 열어 실제 루프백 요청을 확인한다. OpenSSL이 필요하며 `--openssl`로 실행 파일을 지정할 수 있다. 신뢰 저장소에 인증서를 추가하지 않는다.
- `python tools/check_connectors.py --postgres --docker --prometheus`는 전용 실습 환경에서만 사용한다. 루프백 5432의 PostgreSQL에 `PGUSER`, `PGPASSWORD`, `PGDATABASE`를 준비한다. Linux Docker의 `infrascope-check` 컨테이너에 기본 Prometheus를 실행하고 127.0.0.1의 9090 포트에 연결한다. 실습 결과는 해당 버전의 CI 실행 기록으로 확인한다. 실제 장비 호환성이나 고객망 가용성을 보증하지 않는다.
