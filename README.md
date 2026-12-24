# InfraScope · 업무별 장애 영향 분석

[![Windows · Ubuntu 검사](https://github.com/mycom0216/InfraScope/actions/workflows/check.yml/badge.svg)](https://github.com/mycom0216/InfraScope/actions/workflows/check.yml)

**발주 추천이 멈췄을 때 창고 출하도 멈춰야 할까?** 로컬 창고 관리 시스템에서 예측 서비스를 실제로 중단하고, 그동안 주문과 출하를 실행해 확인했다. InfraScope는 이때 기록한 점검 결과를 재생하고 담당자가 확인한 사실과 다음 조치를 인계할 수 있게 한다.

[포트폴리오 PDF](docs/12_포트폴리오.pdf) · [Windows 실행 파일과 문서](https://github.com/mycom0216/InfraScope/releases/latest) · [실험 재현 방법](docs/wms-lab.md) · [7개 관측 원본](data/wms-capture.json) · [관계도](docs/figures/erd.svg)

![기본 점검 200과 발주 추천 503이 동시에 나타난 실습 화면](docs/figures/dashboard.png)

## 관측한 사실과 해석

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

1. **WmsCore 업무 실습**을 열고 4번째 시점의 서비스 의존관계를 확인한다. 발주 추천과 입출고를 눌러 호출 경로를 비교한다.
2. 2번과 3번으로 돌아가 인증과 입력 문제가 인프라 장애로 집계되지 않는 이유를 설명한다. 5~7번에서 복구 확인 과정을 확인한다.
3. **작업 기록**에 검증한 사실을 입력한다. 같은 시점의 고객용 보고서와 기술자용 보고서를 비교하고 브라우저 인쇄로 PDF를 저장한다. 고객용에서 내부 메모는 제외된다.
4. 가상 기록 **수집 공백과 계획 점검**을 선택한다. 새로운 성공 기록 없이 기존 장애가 종료되지 않는지 확인한다.

## 실행 방법

### Windows 실행 파일

[릴리스](https://github.com/mycom0216/InfraScope/releases/latest)의 전체 패키지를 풀고 `InfraScope.exe`를 실행한다. Windows x64용 파일은 코드 서명이 없다. 재생에는 외부 계정, .NET, WmsCore 설치 또는 API 키가 필요 없다. 브라우저를 닫은 뒤에도 실행기가 동작하므로 터미널에서 Ctrl+C로 종료한다.

### 소스에서 시작

테스트 환경은 Python 3.14와 SQLite 3.38 이상이다. 처음 패키지를 설치할 때 인터넷 연결이 필요하다.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe launcher.py --check
.\.venv\Scripts\python.exe launcher.py
```

**Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python launcher.py --check
.venv/bin/python launcher.py
```

- 기본 주소는 `127.0.0.1`의 사용 가능한 포트다. 고정 주소가 필요하면 `--port 8040 --no-browser`를 붙인다.
- 기본 메모 파일은 Windows에서 `%LOCALAPPDATA%\InfraScope\history.sqlite3`, Linux에서 `~/.local/share/InfraScope/history.sqlite3`다. `--db ./local/demo.sqlite3`으로 별도 연습 기록을 만든다.
- `--read-only`는 API에서 메모 추가를 막는다. 파일을 처음 열 때 시나리오와 표를 초기화할 수 있다.
- `--check`는 리소스, 포트 바인딩, 입력 형식과 저장 경로의 임시 DB 생성을 검사한다. 기존 DB의 데이터 검사는 실행 시 진행한다.
- `--capture ../observed.json`으로 [실습 도구](tools/wms_lab.py)가 만든 기록을 추가한다. 입력 파일이 주장하는 출처는 인증할 수 없으므로 사용자 파일로 표시한다.

## 어떤 방식으로 판단하나

- [관측 검증](app/schema.py) — JSON의 허용 필드와 자료형, 경과 시각의 증가 순서, 512 KiB 및 500개 표본 제한을 확인한다.
- [판정 규칙](app/engine.py) — 기본 점검, DB, 예측 경로, 발주 추천, 입출고의 결과를 분리한다. 한 구간에 겹쳐 발생한 실패를 함께 추적하되 같은 원인이라는 가정은 하지 않는다. 이전에 실패한 모든 항목이 같은 표본에서 정상이고 전체 판정도 정상인 경우에만 연속 성공에 포함한다.
- [재생](app/scenarios.py) — 실제 연동 기록 1개와 가상 시나리오 5개를 분리한다. 시간은 실험 경과 시간이며 화면의 재생 간격과 다를 수 있다. 수집 공백과 계획 점검은 제공된 표본의 표시를 따른다.
- [기록 보존](app/store.py) — SQLite의 복합 외래 키로 시점을 연결한다. 두 창이 같은 버전에서 동시에 메모를 저장하면 하나만 성공한다. 다른 창에는 HTTP 409를 보내고 초안을 보존한다.
- [보고서](app/reports.py) — 고객용은 지정된 공개 항목으로만 구성한다. 기술자용은 선택한 시점까지의 근거, 대응 구간과 내부 기록을 제공한다.

[아키텍처](docs/figures/architecture.svg) · [판정 순서도](docs/figures/diagnosis.svg) · [인수인계 흐름](docs/figures/notes.svg) · [API 명세](docs/07_API%20명세서.pdf)

## 검증과 빌드

아래 명령의 `python`은 가상환경의 인터프리터다. Windows에서는 `.\.venv\Scripts\python.exe`, Linux에서는 `.venv/bin/python`을 사용할 수 있다.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m pip install playwright==1.66.1
python -m playwright install chromium
python tools/browser_check.py
```

Windows에서 이미 설치된 Chrome을 쓰려면 Chromium 설치를 생략하고 `python tools/browser_check.py --channel chrome`을 실행한다. Windows 실행 파일은 `python tools/build_windows.py`로 만들 수 있다.

- [자동 검사](.github/workflows/check.yml)는 Windows와 Ubuntu에서 60개 테스트와 실행 전 점검을 수행한다. Ubuntu에서는 브라우저로 재생, 화면 너비, 동시 저장, 보고서 분리, 읽기 전용 재시작도 검사한다.
- 실제 WmsCore 연동을 다시 검사하려면 [별도 실습 절차](docs/wms-lab.md)를 따른다. WmsCore의 기존 소스는 그대로 두고 임시 빌드의 런타임과 전이 종속성 버전을 조정한 내역도 포함했다.
- [실험 시점별 응답](data/wms-capture.json)은 합성 품목을 사용한 관측 자료다. 첫 실패 관측부터 세 번째 성공 확인까지의 경과 시간은 실제 현장의 평균 복구 시간이 아니다.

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

## 사용 범위

로컬에서 기록을 재생하고 검토하는 1인용 학습 프로젝트다. 화면의 구성도는 WmsCore에 맞춰 정의한 호출 관계다. 실시간 운영망 수집, 자동 네트워크 탐색, 계정별 권한 관리, 원격 명령, 자동 복구, 일반적인 장애 원인 확정 기능은 제공하지 않는다. 보고서의 두 형식은 공개 범위를 정하는 출력 옵션이다. 로컬 앱 접근 권한을 가진 사람은 기술자용 보고서도 볼 수 있으므로 실고객 정보나 비밀값을 입력하지 않는다.

생성형 AI를 활용해 코드·문서·검사를 작성했다. 앱의 판정은 [공개된 규칙](app/engine.py)으로 수행하고 예측 서비스는 격리 실습의 점검 대상이다. 실제 고객망에 구축한 실적이나 장기 운영 성능은 검증하지 않았다.
