# Loopback only. Pass -ConfigFile to opt into a separate development profile.
param([int]$Port = 4327, [string]$ConfigFile, [string]$DataDir)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $root '.dev-data' }
$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
function Invoke-DevNotebook {
    param([string]$Action)
    $info = [System.Diagnostics.ProcessStartInfo]::new($python)
    $info.UseShellExecute = $false
    $info.WorkingDirectory = $root
    $info.ArgumentList.Add((Join-Path $root 'server.py'))
    if ($Action) { $info.ArgumentList.Add($Action) }
    foreach ($name in @($info.Environment.Keys)) {
        if ($name -like 'NOTEBOOK_*') { $info.Environment.Remove($name) | Out-Null }
    }
    if ($ConfigFile) {
        $info.Environment['NOTEBOOK_CONFIG_FILE'] = (Resolve-Path -LiteralPath $ConfigFile).Path
        if ($env:NOTEBOOK_QINIU_JSON) { $info.Environment['NOTEBOOK_QINIU_JSON'] = $env:NOTEBOOK_QINIU_JSON }
    } else {
        $info.Environment['NOTEBOOK_IMAGE_STORAGE'] = 'local'
    }
    $info.Environment['NOTEBOOK_HOST'] = '127.0.0.1'
    $info.Environment['NOTEBOOK_PORT'] = "$Port"
    $info.Environment['NOTEBOOK_DATA_DIR'] = $DataDir
    $info.Environment['NOTEBOOK_AUTH_FILE'] = Join-Path $DataDir 'auth.json'
    $info.Environment['NOTEBOOK_COOKIE_SECURE'] = '0'
    $info.Environment['NOTEBOOK_PUBLIC_URL'] = "http://127.0.0.1:$Port"
    $process = [System.Diagnostics.Process]::Start($info)
    $process.WaitForExit()
    if ($process.ExitCode) { throw "Notebook exited with $($process.ExitCode)" }
}
$DataDir = [IO.Path]::GetFullPath($DataDir, $PWD.Path)
if (-not (Test-Path -LiteralPath (Join-Path $DataDir 'auth.json'))) { Invoke-DevNotebook init }
Invoke-DevNotebook
