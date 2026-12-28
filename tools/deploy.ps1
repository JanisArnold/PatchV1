<#
Copies what the NAS needs from this repo onto its docker share.

    tools\deploy.ps1 -Share \\<NAS-IP>\docker

It writes only to patch\app and patch\speech on that share. The model, the
memory in patch\data, and everything else there stay untouched. Afterwards,
rebuild the project in the Container Manager.
#>
param([Parameter(Mandatory)][string]$Share)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot
if (-not (Test-Path $Share)) {
    throw "Cannot reach $Share. Open it once in Explorer to sign in."
}

function Copy-Folder($from, $to) {
    robocopy (Join-Path $repo $from) (Join-Path $Share $to) /E /XD __pycache__ clips cache out /NJH /NJS /NDL /NP
    if ($LASTEXITCODE -ge 8) { throw "copying $from failed (robocopy $LASTEXITCODE)" }
}

Copy-Folder 'core' 'patch\app\core'
Copy-Folder 'docker\patch-core' 'patch\app\docker\patch-core'
Copy-Folder 'docker\speech' 'patch\speech'
Copy-Item (Join-Path $repo '.dockerignore') (Join-Path $Share 'patch\app\.dockerignore')
Copy-Item (Join-Path $repo 'docker\compose.yml') (Join-Path $Share 'patch\app\docker\compose.yml')
Write-Host "`nDone. Now rebuild the PATCH project in the Container Manager."
exit 0
