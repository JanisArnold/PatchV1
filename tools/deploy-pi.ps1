<#
Copies PATCH's body onto the Raspberry Pi and installs or updates it.

    powershell -ExecutionPolicy Bypass -File tools\deploy-pi.ps1 -Pi janis@patch.local

It asks for the Pi's password up to three times. On the first run the Pi also
asks for the NAS address and PATCH's password. Later runs keep the settings.
#>
param([Parameter(Mandatory)][string]$Pi, [string]$DisplayMode = '')

$ErrorActionPreference = 'Stop'
if ($DisplayMode -and $DisplayMode -notmatch '^\d+x\d+$') { throw 'DisplayMode looks like 480x480' }
$repo = Split-Path $PSScriptRoot
$package = Join-Path $env:TEMP 'patch-pi.tar'
# Windows' own tar; Git brings another one that reads C: as a computer name.
& "$env:SystemRoot\System32\tar.exe" -cf $package -C $repo --exclude=__pycache__ pi core/__init__.py core/protocol.py
if ($LASTEXITCODE) { throw 'could not pack the files' }
scp $package "${Pi}:patch-pi.tar"
if ($LASTEXITCODE) { throw "cannot reach $Pi" }
ssh -t $Pi "rm -rf patch-src && mkdir patch-src && tar -xf patch-pi.tar -C patch-src && sudo DISPLAY_MODE=$DisplayMode bash patch-src/pi/install.sh"
if ($LASTEXITCODE) { throw 'the installation failed; see above' }
Remove-Item $package
