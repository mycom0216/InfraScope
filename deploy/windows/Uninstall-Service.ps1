# 등록과 실행만 해제한다. 사용자 데이터·백업·환경 설정은 별도 보관한다.
[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
$wrapper = Join-Path $PSScriptRoot 'bin\InfraScopeService.exe'
if (-not $PSCmdlet.ShouldProcess('InfraScope', "Stop and unregister $wrapper")) { return }

$service = Get-CimInstance -ClassName Win32_Service -Filter "Name='InfraScope'"
if (-not $service) { Write-Output 'No InfraScope service was found.'; return }
# 다른 설치 경로의 동명 서비스를 덮어쓰거나 제거하지 않는다.
if (-not $service.PathName.StartsWith(('"' + $wrapper + '" '), [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'The registered service does not belong to this installation.'
}
if ($service.State -ne 'Stopped') {
    Stop-Service -Name 'InfraScope'
    $controller = Get-Service -Name 'InfraScope'
    $controller.WaitForStatus([System.ServiceProcess.ServiceControllerStatus]::Stopped, [TimeSpan]::FromSeconds(45))
}
$result = Invoke-CimMethod -InputObject $service -MethodName Delete
if ($result.ReturnValue -ne 0) { throw "Unregister failed: $($result.ReturnValue)" }
Write-Output 'Registration removed. DB and settings preserved.'
