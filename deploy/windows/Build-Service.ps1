# Windows에 포함된 .NET Framework 4.x 컴파일러로 소스만 빌드한다.
# 이 단계는 서비스 등록과 시스템 설정을 변경하지 않는다.
[CmdletBinding()]
param([string]$Destination = (Join-Path $PSScriptRoot 'bin'))

$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) { throw 'The x64 .NET Framework compiler is required.' }
$folder = [System.IO.Directory]::CreateDirectory($Destination)
$output = Join-Path $folder.FullName 'InfraScopeService.exe'
$source = Join-Path $PSScriptRoot 'InfraScopeService.cs'
& $compiler /nologo /target:exe /platform:x64 /codepage:65001 /warnaserror /reference:System.ServiceProcess.dll "/out:$output" $source
if ($LASTEXITCODE -ne 0) { throw 'Service compilation failed.' }
& $output --check
if ($LASTEXITCODE -ne 0) { throw 'Service runtime check failed.' }
Write-Output $output
