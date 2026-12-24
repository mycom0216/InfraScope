# 관리자 터미널에서만 명시적으로 실행한다. -WhatIf는 등록·시작 명령을 수행하지 않는다.
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][string]$StateDirectory,
    [Parameter(Mandatory)][string]$ConfigDirectory,
    [switch]$Start
)
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$wrapper = Join-Path $PSScriptRoot 'bin\InfraScopeService.exe'
$state = [System.IO.Path]::GetFullPath($StateDirectory)
$config = [System.IO.Path]::GetFullPath($ConfigDirectory)
# SCM에 넘길 인수는 존재하는 로컬 경로만 허용한다. 임의 셸이나 스크립트 인수를 받지 않는다.
$paths = @($wrapper, $root, $state, $config)
foreach ($path in $paths) {
    if ($path -notmatch '^[a-zA-Z]:\\' -or $path -match '["%\r\n]' -or $path.EndsWith('\')) {
        throw 'Specify a local directory without trailing separators.'
    }
}
$command = ($paths | ForEach-Object { '"' + $_ + '"' }) -join ' '
if (-not $PSCmdlet.ShouldProcess('InfraScope', "Register LocalService with recovery: $command")) { return }

foreach ($file in @($wrapper, (Join-Path $root '.venv\Scripts\python.exe'), (Join-Path $root 'tools\watchdog.py'), (Join-Path $state 'history.sqlite3'))) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing file: $file" }
}
if (-not (Test-Path -LiteralPath $config -PathType Container)) { throw 'Missing configuration directory.' }
if (Get-CimInstance -ClassName Win32_Service -Filter "Name='InfraScope'") {
    throw 'An InfraScope service already exists. No existing registration was changed.'
}

# SYSTEM 권한을 거치지 않고 LocalService로 직접 생성한다. 파일 ACL을 자동 확장하지 않는다.
$result = Invoke-CimMethod -ClassName Win32_Service -MethodName Create -Arguments @{
    Name = 'InfraScope'
    DisplayName = 'InfraScope Monitor'
    PathName = $command
    ServiceType = [byte]16
    ErrorControl = [byte]1
    StartMode = 'Automatic'
    DesktopInteract = $false
    StartName = 'NT AUTHORITY\LocalService'
}
if ($result.ReturnValue -ne 0) { throw "Registration failed: $($result.ReturnValue)" }

# 재시작은 Windows 서비스 관리자가 담당한다. 설치 시 즉시 시작하려면 -Start를 별도로 준다.
$sc = Join-Path $env:WINDIR 'System32\sc.exe'
& $sc failure InfraScope 'reset=' 86400 'actions=' 'restart/15000/restart/60000/restart/300000'
if ($LASTEXITCODE -ne 0) {
    throw 'Service registered, but recovery settings failed. Review SCM before starting.'
}
if ($Start) { Start-Service -Name 'InfraScope' }
Get-Service -Name 'InfraScope'
