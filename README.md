# InfraScope 3.0 · 인프라 관제와 장애 대응

[![Windows · Ubuntu 검사](https://github.com/mycom0216/InfraScope/actions/workflows/check.yml/badge.svg)](https://github.com/mycom0216/InfraScope/actions/workflows/check.yml)
[![Kubernetes 실습 검사](https://github.com/mycom0216/InfraScope/actions/workflows/kubernetes.yml/badge.svg)](https://github.com/mycom0216/InfraScope/actions/workflows/kubernetes.yml)
[![인프라 연동과 복원](https://github.com/mycom0216/InfraScope/actions/workflows/integration.yml/badge.svg)](https://github.com/mycom0216/InfraScope/actions/workflows/integration.yml)
[![Compose HTTPS](https://github.com/mycom0216/InfraScope/actions/workflows/compose.yml/badge.svg)](https://github.com/mycom0216/InfraScope/actions/workflows/compose.yml)

**발주 추천 API가 503을 반환하면 창고 출하도 멈춰야 할까?** InfraScope는 서비스와 인프라 상태를 수집하고, 장애가 발생하면 티켓에 접수부터 복구까지 기록한다. WmsCore 실습을 재생하면 같은 장애가 업무마다 어떤 영향을 주었는지 비교할 수 있다.

[Windows 패키지와 문서](https://github.com/mycom0216/InfraScope/releases/latest) · [포트폴리오 PDF](docs/12_포트폴리오.pdf) · [운영 설정](docs/operations.md) · [Kubernetes](docs/kubernetes.md) · [AI 분석 방법과 한계](docs/ai.md)

![로컬 HTTP와 TCP를 반복 점검해 200에서 503으로 바뀐 발주 API를 표시한 실시간 화면](docs/figures/live.png)

위 화면은 [브라우저 검사](tools/browser_check.py)가 연 **로컬 실습 서버**에 2초마다 실제로 연결한 결과다. 정상 응답 3회 후 HTTP 503이 발생했다. 상태 코드만으로 원인을 특정하기 어려워 AI가 판단을 보류했다. 화면의 CPU와 메모리는 InfraScope 실행 PC, 디스크는 기록 DB가 있는 볼륨의 사용률이다.

## 처음 실행하기

1. Windows x64에서는 [릴리스](https://github.com/mycom0216/InfraScope/releases/latest)의 Windows ZIP을 풀고 `InfraScope.exe`를 실행한다. 코드 서명이 없는 파일이므로 출처와 SHA-256을 확인한다. 이전 버전의 기록이 있다면 [백업 절차](docs/operations.md)를 먼저 확인한다.
2. 실행 창의 **setup code**를 브라우저에 입력하고 첫 관리자 ID와 비밀번호를 정한다. 코드는 15분 동안 한 번만 쓸 수 있다. 이미 등록한 경우 기존 계정으로 로그인한다.
3. 기본 실행에서는 이 PC에서만 접속할 수 있다. **실시간 관제**에서 실행 PC와 자체 `/health` 응답을 확인한다. **장애 재생**은 저장된 과거 자료로 동작한다.
4. **계정 관리**에서 운영자나 조회자를 만든다. 네트워크 공유에는 [인증서와 사전 관리자 등록](docs/operations.md)이 필요하다. 브라우저를 닫아도 수집이 계속된다. 종료할 때는 실행 창에서 Ctrl+C를 누른다.

로컬 HTTP·TCP 두 항목을 직접 확인하려면 기본 실행을 종료한 뒤 Windows ZIP을 푼 최상위 폴더에서 다음 명령을 실행한다. 예시는 같은 프로그램의 8040 포트만 점검한다. 별도 실습 DB와 자동 백업 폴더를 만들고 인프라 지도에 두 점검의 연결을 표시한다.

```powershell
.\InfraScope.exe --port 8040 --targets .\InfraScope\examples\targets.example.json --db .\local\trial.sqlite3 --operations .\InfraScope\examples\operations.example.json --interval 5
```

## 버전별 변경과 확인 방법

아래 단계의 기능을 **v3.0.0**에 함께 담았다. 이전 공개 버전은 [v2.0.0](https://github.com/mycom0216/InfraScope/releases/tag/v2.0.0)이다.

| 단계 | 사용자가 할 수 있는 일 | 확인 자료 |
|---|---|---|
| v2.1 안정성 | 수집 공백, 오류가 겹친 지연, 기준 변경, 모델 오류와 배포 전환을 구별한다. | [회귀 검사](tests/test_reliability.py) · [HTTP 실험](tests/test_live.py) |
| v2.2 인프라 관제 | 서비스와 장비를 등록해 상태와 연결 방향을 확인한다. | [7종 연동](docs/connectors.md) · [인프라 지도](docs/figures/network.png) · [Kubernetes](docs/kubernetes.md) |
| v2.3 운영센터 | 장애를 접수하고 등급, 조치, 복구를 기록한다. 계획 점검, 알림, 일·주·월간 보고서를 관리한다. | [운영 절차](docs/operations.md) · [티켓 흐름](docs/figures/opsflow.svg) · [운영 ERD](docs/figures/opsdb.svg) |
| v2.4 분석 | CPU·메모리 이상, 디스크 소진 추세와 로그를 확인한다. 과거 사건과 대응 매뉴얼을 찾아 평가를 남긴다. | [분석 화면](docs/figures/analysis.png) · [평가와 한계](docs/intelligence.md) · [분석 흐름](docs/figures/aiflow.svg) |
| v3.0 운영 환경 | SQLite 또는 PostgreSQL에 저장하고 자동 백업과 별도 복원을 확인한다. 서비스 등록과 동시 사용자 시험을 지원한다. | [서비스와 재시작](docs/services.md) · [Docker Compose](docs/compose.md) · [부하 실측](docs/soak.md) |

![실습 경보를 접수하고 처리 내역을 입력하는 운영센터](docs/figures/ops.png)

**운영센터**에서 장애 하나에 티켓 하나를 생성한다. 연속 정상 3회가 관측되면 복구 시각이 기록된다. 담당자는 결과를 확인하고 조치 내용을 남겨 사건을 완료한다. Slack·Discord·이메일은 설정한 채널에서만 발송하며 같은 사건과 단계의 중복 예약을 막는다.

### v2.0에서 확인한 문제 6건

| 재현 조건 | 변경 후 기대 결과 |
|---|---|
| 장애 → 정상 2회 → 수집기 오류 → 정상 1회 | 새 연속 성공 1회로 기록한다. 장애는 열린 채로 남는다. |
| 원인 모델 파일 누락 | 일반 실행은 관제를 계속하고 AI 보류를 안내한다. 관리자 재로딩을 지원하며 배포 전 `--check`는 실패한다. |
| 이전 복제본이 가용한 상태에서 새 배포 기한 초과 | 가용 수와 배포 실패를 함께 표시한다. |
| 동일 서비스의 지연 기준만 800ms에서 900ms로 변경 | 기존 사건 번호를 유지하고 새 표본에 측정 기준을 남긴다. 제외한 대상의 티켓은 관리자가 보관할 수 있다. |
| HTTP 502와 지연이 함께 발생 | 실패와 지연을 모두 보존한다. 지연된 로컬 HTTP 응답과 모의 입력 8가지로 진단 경로를 검사한다. |
| 배포 세대 변경, 갱신, 정지·삭제·축소 | 전환 상태를 구별하고 일시적인 복제본 수만으로 내리는 AI 진단을 보류한다. |

### 무엇을 측정하는가

- **관제 대상**은 HTTP(S)·TCP 서비스 1~16개와 별도의 선택형 연동 최대 16개다. 등록된 장비의 Windows·Linux Agent, SNMPv3, Prometheus, Syslog, TLS 인증서, PostgreSQL, Docker를 지원한다. 지도는 운영자가 지정한 의존 관계를 보여 준다.
- **Kubernetes**는 지정한 컨텍스트와 네임스페이스 한 곳의 Pod·Deployment·Service를 조회한다. 기본값은 꺼짐이다. [읽기 전용 권한 예시](deploy/kubernetes/reader.yaml)와 실제 일회용 클러스터 검사를 제공한다.
- **운영 지표**는 표본 가용률과 설정 목표, 평균 복구 시간(MTTR), 같은 대상의 복구부터 다음 장애까지의 평균 간격(MTBF)이다. 계획 점검과 미확인 표본은 가용률 분모에서 제외한다. 서버를 끈 동안은 측정할 수 없다.
- **원인 후보**는 로컬 로지스틱 회귀 모델 17개와 직접 근거로 정렬한다. [합성 학습 84건과 평가 36건](docs/ai.md)에서는 규칙만으로도 후보 집합이 같았다. 현장 정확도 향상은 확인되지 않았다. [매뉴얼 22개 절](data/knowledge/manual.json)의 BM25 검색 결과에서 필요한 문장을 인용한다. 외부 생성 모델을 호출하지 않는다.
- **계정**은 한 팀의 관리자·운영자·조회자로 구분한다. 운영센터와 내부 기록은 운영자 이상만 볼 수 있다. 비밀번호는 Argon2id로 해시하며 역할이나 비밀번호를 바꾸면 해당 세션을 회수한다.

## 장애 재생으로 확인하는 업무 영향

![기본 점검 200과 발주 추천 503이 동시에 나타난 실습 화면](docs/figures/dashboard.png)

별도 임시 DB에 합성 자료를 넣고 [WmsCore](https://github.com/mycom0216/WmsCore/tree/ee421bd9418fd137366d8c944e56961e2257d5d8)의 .NET API와 Python 예측 서비스를 Windows에서 실행했다. 아래 결과는 한 차례의 격리된 실험이다.

| 점검 단계 | 직접 관측한 값 | 해석 |
|---|---|---|
| 정상 기준 | 추천 200, 품목·예측 일수·권장 발주량 필드 확인 | 다음 단계의 비교 기준 |
| 인증 헤더 제외 | 추천 401 | 인증 단계에서 요청 거절 |
| 출고 이력 10일 | 추천 422, 이력 140일 비교 품목은 200 | 이 실험에서는 입력 조건의 차이가 있었다. 422만으로 원인을 단정할 수 없다. |
| 예측 서비스 중단 | WmsCore 기본 점검 200, 추천 503, 예측 포트 연결 거부 | 기본 점검이 업무 성공을 보장하지 않는다. |
| 같은 중단 구간의 입출고 | 신규 품목 10개 입고, 3개 할당 후 출하, 잔량 7개 | 주문 할당 시 한 번 차감되고 출하 때 중복 차감되지 않았다. |
| 예측 서비스 재시작 | 같은 품목의 추천 요청 3회 연속 성공 | 이 실습의 복구 확인 조건 충족 |

화면의 판정 규칙은 실험자가 프로세스를 내렸다는 사실을 미리 알지 못한다. 연결 거부만 관측하면 주소 오류 등 다른 원인도 가능하므로 해당 구간의 제목은 **예측 경로 이상**이다. 관측 이후에 추가된 메모가 과거의 판정을 바꾸지 않는다.

## 3분 시연

1. **장애 재생**에서 **WmsCore 업무 실습**을 열고 4번째 시점의 서비스 의존관계를 확인한다. 발주 추천과 입출고를 눌러 호출 경로를 비교한다.
2. 2번과 3번으로 돌아가 인증과 입력 문제가 인프라 장애로 집계되지 않는 이유를 설명한다. 5~7번에서 복구 확인 과정을 확인한다.
3. 관리자 또는 운영자로 **작업 기록**에 검증한 사실을 입력한다. 같은 시점의 고객용 보고서와 기술자용 보고서를 비교하고 브라우저 인쇄로 PDF를 저장한다. 고객용에서 내부 메모는 제외된다.
4. 가상 기록 **수집 공백과 계획 점검**을 선택한다. 새로운 성공 기록 없이 기존 장애가 종료되지 않는지 확인한다.

## 소스에서 시작

테스트 환경은 Python 3.14와 SQLite 3.38 이상이다. 처음 패키지를 설치할 때 인터넷 연결이 필요하다.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-connectors.txt
.\.venv\Scripts\python.exe -X utf8 launcher.py --check
.\.venv\Scripts\python.exe -X utf8 launcher.py
```

**Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-connectors.txt
.venv/bin/python -X utf8 launcher.py --check
.venv/bin/python -X utf8 launcher.py
```

- 기본 주소는 `127.0.0.1`의 사용 가능한 포트다. 고정 포트를 선택하려면 `--port 8040 --no-browser`를 붙인다.
- 저장 위치, 대상 설정, TLS, 읽기 전용 모드와 계정 충돌 처리 방법은 [운영 가이드](docs/operations.md)를 참조한다.
- `--capture ../observed.json`으로 [실습 도구](tools/wms_lab.py)가 만든 기록을 추가한다. 입력 파일의 출처는 인증할 수 없으므로 사용자 파일로 표시한다.

## 재생 기록의 판정과 보존

- [관측 검증](app/schema.py) — JSON의 허용 필드와 자료형, 경과 시각의 증가 순서, 512 KiB 및 500개 표본 제한을 확인한다.
- [판정 규칙](app/engine.py) — 기본 점검, DB, 예측 경로, 발주 추천, 입출고의 결과를 분리한다. 한 구간에 겹쳐 발생한 실패를 함께 추적하되 같은 원인이라는 가정은 하지 않는다. 이전에 실패한 모든 항목이 같은 표본에서 정상이고 전체 판정도 정상인 경우에만 연속 성공에 포함한다.
- [재생](app/scenarios.py) — 실제 연동 기록 1개와 가상 시나리오 5개를 분리한다. 시간은 실험 경과 시간이며 화면의 재생 간격과 다를 수 있다. 수집 공백과 계획 점검은 제공된 표본의 표시를 따른다.
- [기록 보존](app/store.py) — 저장소의 복합 외래 키로 시점을 연결한다. 두 창이 같은 버전에서 동시에 메모를 저장하면 하나만 성공한다. 다른 창에는 HTTP 409를 보내고 초안을 보존한다.
- [보고서](app/reports.py) — 고객용은 지정된 공개 항목으로만 구성한다. 기술자용은 선택한 시점까지의 근거, 대응 구간과 내부 기록을 제공한다.

[아키텍처](docs/figures/architecture.svg) · [판정 순서도](docs/figures/diagnosis.svg) · [인수인계 흐름](docs/figures/notes.svg) · [API 명세](docs/07_API%20명세서.pdf)

[관제 순서도](docs/figures/liveflow.svg) · [접근 제어 순서도](docs/figures/authflow.svg) · [계정 ERD](docs/figures/accounts.svg) · [관제 ERD](docs/figures/metrics.svg) · [재생 ERD](docs/figures/erd.svg)

## 검증과 빌드

가상환경의 Python 3.14에서 아래 순서로 실행한다. 브라우저 검사는 설치된 Chrome을 사용한다. Chromium을 새로 설치하려면 `python -m playwright install chromium`을 실행한 뒤 `--channel chrome`을 생략한다.

```sh
python -m pip install -r requirements-dev.txt
python -X utf8 -m pytest -q
python -X utf8 tools/train_diagnosis.py --check
python -X utf8 tools/evaluate_intelligence.py --check
python -X utf8 launcher.py --check --db local/trial.sqlite3 --port 8040 --targets examples/targets.example.json --operations examples/operations.example.json
python -m pip install playwright==1.66.1
python -X utf8 tools/browser_check.py --channel chrome
```

- [일반 검사](.github/workflows/check.yml)는 Windows와 Ubuntu에서 같은 200개 테스트를 실행한다. Ubuntu의 HTTPS·Chrome 검사에서 로그인, 권한 제한, 접수, 티켓 이력, 지도, 매뉴얼, 주간 보고서, 점검 예약·취소, 모바일 폭, 메모 충돌과 읽기 전용 재시작을 확인한다.
- [인프라 연동](.github/workflows/integration.yml)은 일회용 PostgreSQL에서 백업·복원을 실행하고 별도 프로토콜 실험을 진행한다. [Kubernetes 검사](.github/workflows/kubernetes.yml)는 일회용 kind에서 조회와 권한 제한을, [Compose 검사](.github/workflows/compose.yml)는 HTTPS와 컨테이너 교체 후 데이터 유지를 확인한다.
- `python -X utf8 tools/check_upgrade.py`는 이전 Git 이력이 있는 저장소에서 2.0의 새 임시 DB를 만들고 계정 세 종류, 메모 6건, 미복구 경보 2건의 이전과 재시작 후 복구를 재현한다. ZIP을 푼 폴더에는 Git 이력이 없다.
- `python -X utf8 tools/build_windows.py`는 Windows x64에서 EXE를 만든다. OpenSSL이 있으면 `python -X utf8 tools/https_check.py`로 HTTPS를 별도 검사할 수 있다.
- [WmsCore 실습 절차](docs/wms-lab.md)와 [시점별 응답](data/wms-capture.json)은 합성 품목으로 실행한 실험을 설명한다. 첫 실패부터 세 번째 성공까지 한 번 측정한 시간으로 현장 평균을 추정하지 않는다.

## 설계·운영 문서

| 문서 | 열람 | 발표 | 한글 |
|---|---|---|---|
| 요구사항분석서 | [PDF](docs/01_요구사항분석서.pdf) | [PPTX](docs/01_요구사항분석서.pptx) | [HWP](docs/01_요구사항분석서.hwp) |
| 요구사항명세서 | [PDF](docs/02_요구사항명세서.pdf) | [PPTX](docs/02_요구사항명세서.pptx) | [HWP](docs/02_요구사항명세서.hwp) |
| 데이터정의서 | [PDF](docs/03_데이터정의서.pdf) | [PPTX](docs/03_데이터정의서.pptx) | [HWP](docs/03_데이터정의서.hwp) |
| 순서도 | [PDF](docs/04_순서도.pdf) | [PPTX](docs/04_순서도.pptx) | [HWP](docs/04_순서도.hwp) |
| 시스템 아키텍처 설계서 | [PDF](docs/05_시스템%20아키텍처%20설계서.pdf) | [PPTX](docs/05_시스템%20아키텍처%20설계서.pptx) | [HWP](docs/05_시스템%20아키텍처%20설계서.hwp) |
| 화면설계서 | [PDF](docs/06_화면설계서.pdf) | [PPTX](docs/06_화면설계서.pptx) | [HWP](docs/06_화면설계서.hwp) |
| API 명세서 | [PDF](docs/07_API%20명세서.pdf) | [PPTX](docs/07_API%20명세서.pptx) | [HWP](docs/07_API%20명세서.hwp) |
| 설치 및 구축 가이드 | [PDF](docs/08_설치%20및%20구축%20가이드.pdf) | [PPTX](docs/08_설치%20및%20구축%20가이드.pptx) | [HWP](docs/08_설치%20및%20구축%20가이드.hwp) |
| 장애 대응 절차서 | [PDF](docs/09_장애%20대응%20절차서.pdf) | [PPTX](docs/09_장애%20대응%20절차서.pptx) | [HWP](docs/09_장애%20대응%20절차서.hwp) |
| 테스트 결과보고서 | [PDF](docs/10_테스트%20결과보고서.pdf) | [PPTX](docs/10_테스트%20결과보고서.pptx) | [HWP](docs/10_테스트%20결과보고서.hwp) |
| 고객 교육 매뉴얼 | [PDF](docs/11_고객%20교육%20매뉴얼.pdf) | [PPTX](docs/11_고객%20교육%20매뉴얼.pptx) | [HWP](docs/11_고객%20교육%20매뉴얼.hwp) |
| 포트폴리오 | [PDF](docs/12_포트폴리오.pdf) | [PPTX](docs/12_포트폴리오.pptx) | [HWP](docs/12_포트폴리오.hwp) |

## 운영 범위와 출처

한 저장소에 수집 인스턴스 한 개를 사용하는 관제·학습 프로젝트다. 기본은 SQLite이고 PostgreSQL은 선택 사항이다. 실행 PC나 서비스가 꺼지면 관측도 멈춘다. 격리된 환경에서 기능과 단기 부하를 검사했다. 실제 고객망 배포, 수신자에게 보내는 알림, OS 부팅 후 서비스 복구, 24시간 연속 부하, 고가용성 구성과 외부 보안 감사는 확인하지 않았다. 계정에는 같은 팀에서 공유해도 되는 대상만 연결한다. 운영 정보, 인증서 키, 사용자 DB, kubeconfig는 공개 저장소에 올리지 않는다.

코드, 문서 및 테스트 작성에는 생성형 AI를 활용했다. 앱에 포함된 원인 분석은 [공개된 학습 코드](tools/train_diagnosis.py)와 [합성 데이터](data/diagnosis/cases.csv)로 재현할 수 있다. 실습 관측과 합성 시나리오, 현재 측정치는 각 화면에서 구분한다.
