# Local development. Supply optional object storage through the server configuration.
param([int]$Port = 4327)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $root '.dev-data'
New-Item -ItemType Directory -Force $data | Out-Null
$auth = Join-Path $data 'auth.json'
if (-not (Test-Path $auth)) {
    $password = Read-Host 'Choose a local password for dev' -AsSecureString
    try {
        $inputJson = @{ username='dev'; password=[Net.NetworkCredential]::new('', $password).Password } | ConvertTo-Json -Compress
        $inputJson | python (Join-Path $root 'server.py') make-auth | Set-Content -NoNewline $auth
    } finally { $password.Dispose(); $inputJson = $null }
}
$env:NOTEBOOK_DATA_DIR = $data
$env:NOTEBOOK_PORT = "$Port"
$env:NOTEBOOK_COOKIE_SECURE = '0'
$env:NOTEBOOK_PUBLIC_URL = "http://127.0.0.1:$Port"
python (Join-Path $root 'server.py')
