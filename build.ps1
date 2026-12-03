# Builds dist\Al-Haitham.exe (one portable file).
#   .\build.ps1            build with the current Python
#   .\build.ps1 -Clean     also wipe PyInstaller's cache first
param([switch]$Clean)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

$pyiArgs = @("--noconfirm", "Al-Haitham.spec")
if ($Clean) { $pyiArgs = @("--clean") + $pyiArgs }
python -m PyInstaller @pyiArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$exe = Join-Path $PSScriptRoot "dist\Al-Haitham.exe"
"{0}  {1:N1} MB" -f $exe, ((Get-Item $exe).Length / 1MB)
