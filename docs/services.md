# 운영체제 서비스와 준비 상태 확인

[상태 검사기](../tools/watchdog.py) · [Windows 서비스](../deploy/windows/InfraScopeService.cs) · [systemd 유닛](../deploy/systemd/infrascope.service) · [운영 절차](operations.md)

이 서비스 예시는 **한 PC의 소스 배포판, 전용 가상환경, 로컬 SQLite, 127.0.0.1의 8040 포트**를 사용한다. PC가 종료된 동안에는 수집하지 않는다. 일반 실행과 중복 기동하지 않는다. Windows 단독 EXE에는 서비스 등록 기능이 들어 있지 않다. 팀 공유용 HTTPS와 PostgreSQL은 별도 실행 설정을 사용한다.

## 1. 관리자가 먼저 준비할 자료

1. 검토한 소스와 Python 3.14 가상환경을 설치한다. 실행 계정은 프로그램과 설정을 읽을 수 있고 상태 디렉터리만 수정할 수 있도록 구분한다. 사용자 개인 폴더의 가상환경은 서비스 계정이 읽지 못할 수 있다.
2. 상태 디렉터리의 `history.sqlite3` 경로로 `launcher.py --init-admin` 을 대화형으로 한 번 실행한다. 기존 DB에 활성 관리자가 있으면 생략한다. 무인 실행기는 빈 DB에서 신규 계정을 만들지 않는다.
3. 설정 디렉터리에 필요에 따라 `targets.json`, `operations.json`, `connectors.json` 을 둔다. 각각 관제 대상, 운영 정책, 선택형 인프라 수집기 설정이다. 세 파일이 모두 없으면 호스트 지표와 자체 HTTP 점검만 실행한다. 계정·인증서·알림 비밀은 서비스 인수에 넣지 않는다. 설정이 참조하는 환경변수를 실제 서비스 계정에서 읽을 수 있어야 한다.
4. 대상 PC에서 수동 실행과 준비 검사를 마치고 중지한 뒤 등록한다. 자동 시작은 운영체제의 설정 변경이다. 운영 권한과 백업, 경로별 접근 범위를 확인한 뒤 적용한다.

## 2. 일회성 점검

저장소 루트에서 가상환경을 활성화한 뒤 실행한다. 아래 첫 명령은 기본 주소를 확인한다. 두 번째 명령은 별도 HTTPS 인스턴스가 해당 IP에 맞는 신뢰된 인증서로 실행 중일 때만 사용한다.

~~~sh
python tools/watchdog.py
python tools/watchdog.py --url https://127.0.0.1:8443/ready
~~~

- `READY` 와 종료 코드 0은 HTTP 200 응답의 JSON 필드 ready가 참임을 뜻한다. 응답을 받지 못하거나 조건이 다르면 `UNAVAILABLE` 과 1을 반환한다. 잘못된 명령 인수는 2를 반환한다.
- 대상은 로컬 호스트의 `/ready` 로 한정한다. 리디렉션, 계정 정보, 쿼리 문자열을 허용하지 않는다. HTTPS 인증서 검증을 끄지 않는다.
- `/health` 는 앱의 응답 여부를 보여 준다. `/ready` 는 실행 호스트의 최근 측정과 DB 조회 가능 여부를 함께 확인한다. 등록한 고객 서비스의 개별 오류로 관제 프로그램까지 재시작하지 않는다.
- 일회성 점검은 등록, 재시작 또는 종료를 요청하지 않는다. 서비스 모드만 시작 직후 약 60초를 기다리고, 준비 성공 이후 약 10초 간격으로 검사한다. 세 번 연속 실패하면 앱에 종료를 요청하고 비정상 종료 상태를 반환한다. 실제 시간은 응답 대기 시간에 따라 늘어날 수 있다.

## 3. Windows x64 등록과 해제

관리자가 지정한 읽기 전용 설치 폴더에 소스를 배치하고 해당 폴더에서 PowerShell을 사용한다. 예시에서는 상태와 설정 폴더를 이미 만든 것으로 가정한다. 기본 빌드 도구는 Windows의 .NET Framework 4.x x64 컴파일러다.

~~~powershell
$state = 'C:\ProgramData\InfraScope\state'
$config = 'C:\ProgramData\InfraScope\config'
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe launcher.py --db "$state\history.sqlite3" --init-admin
.\deploy\windows\Build-Service.ps1
.\deploy\windows\Install-Service.ps1 -StateDirectory $state -ConfigDirectory $config -WhatIf
~~~

선택형 연동이 필요하면 [연동 가이드](connectors.md)에 따라 같은 가상환경에 추가 패키지를 설치한다. `NT AUTHORITY\LocalService` 에 프로그램, 가상환경과 설정을 읽을 권한 및 상태 폴더에 대한 변경 권한을 미리 부여한다. 이 계정은 네트워크에서 익명으로 인증하므로 로그인한 사용자의 네트워크 권한을 가정하지 않는다. [Microsoft의 LocalService 설명](https://learn.microsoft.com/en-us/windows/win32/services/localservice-account)

검토한 뒤 권한을 갖춘 관리자가 아래 명령을 실행한다. [설치 스크립트](../deploy/windows/Install-Service.ps1)는 동일한 서비스가 있으면 변경을 거절한다. [Win32_Service.Create](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/create-method-in-class-win32-service)로 자동 시작 서비스를 등록한다. `-Start` 를 붙였을 때만 즉시 시작한다.

~~~powershell
.\deploy\windows\Install-Service.ps1 -StateDirectory $state -ConfigDirectory $config -Start
Get-Service -Name InfraScope
.\.venv\Scripts\python.exe tools\watchdog.py
~~~

[복구 설정](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-server-2012-r2-and-2012/cc742019%28v%3Dws.11%29)은 예기치 않은 실패에 대해 15초, 60초, 300초의 재시작 지연을 사용한다. 정상 중지는 제어 파이프로 전달된 STOP을 통해 수집기가 종료되기를 기다린다. 래퍼가 예기치 않게 종료되면 [Windows Job](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)으로 묶은 하위 프로세스를 정리한다. 배포 위치의 이동 전에는 기존 위치에서 서비스를 해제한다.

~~~powershell
.\deploy\windows\Uninstall-Service.ps1 -WhatIf
.\deploy\windows\Uninstall-Service.ps1
~~~

[해제 스크립트](../deploy/windows/Uninstall-Service.ps1)는 설치 위치를 확인한 뒤 해당 서비스만 중지하고 등록을 해제한다. DB와 백업을 삭제하지 않는다.

## 4. Linux systemd

전용 사용자와 그룹 `infrascope` 를 미리 만든다. 소스는 `/opt/infrascope`, 가상환경은 그 아래 `.venv`, 상태는 `/var/lib/infrascope`, 읽기 전용 설정은 `/etc/infrascope` 에 둔다. `history.sqlite3` 는 서비스 계정으로 읽고 쓸 수 있어야 한다. 백업을 사용하는 경우 유닛의 쓰기 허용 범위인 상태 디렉터리 아래 경로를 선택하고 독립된 저장소로의 복제 정책을 따로 정한다.

~~~sh
cd /opt/infrascope
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
sudo -u infrascope .venv/bin/python launcher.py --db /var/lib/infrascope/history.sqlite3 --init-admin
systemd-analyze verify deploy/systemd/infrascope.service
sudo install -m 0644 deploy/systemd/infrascope.service /etc/systemd/system/infrascope.service
sudo systemctl daemon-reload
sudo systemctl enable --now infrascope.service
systemctl status infrascope.service
.venv/bin/python tools/watchdog.py
~~~

`Type=notify` 를 사용해 최초 준비 후 READY 신호를 보낸다. 준비가 유지될 때마다 WATCHDOG 신호를 전송한다. [systemd 서비스 정책](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)에 따라 90초간 신호가 없거나 실행기가 비정상 종료되면 복구를 시도한다. 시작 횟수는 5분에 4회로 제한한다. 설정 오류가 지속되면 로그와 권한부터 확인한다. 수동 중지와 자동 시작 해제에는 `sudo systemctl disable --now infrascope.service` 를 사용한다.

## 5. 검증 범위

[서비스 검사](../tests/test_watchdog.py)는 임시 DB와 루프백 앱을 사용해 준비·종료 경로, 실패 처리와 유효한 응답 형식을 확인한다. Windows에서는 제어 파이프, Linux에서는 테스트용 Unix 데이터그램 소켓을 사용한다. Windows 서비스 관리자의 실제 등록과 부팅 후 자동 복구, systemd를 PID 1로 둔 시스템의 재시작 검증은 대상 OS에서 별도로 수행한다. 실제 환경에서 등록하기 전에 테스트 PC에서 상태 조회, 정상 중지, 재부팅 뒤 재실행과 DB 보존을 확인한다.
