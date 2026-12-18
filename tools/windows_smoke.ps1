# Run on a disposable x64 runner with a single built wheel in dist.
$ErrorActionPreference = 'Stop'
$wheel = (Get-Item dist\*.whl).FullName
$envDir = Join-Path $env:RUNNER_TEMP 'ternguard env'
$python = Join-Path $envDir 'Scripts\python.exe'
$tg = Join-Path $envDir 'Scripts\ternguard.exe'
$env:LOCALAPPDATA = Join-Path $env:RUNNER_TEMP 'Fresh profile\AppData\Local'
$homeDir = Join-Path $env:LOCALAPPDATA 'TernGuard'
Remove-Item Env:TERNGUARD_HOME, Env:PYTHONIOENCODING, Env:PYTHONUTF8 -ErrorAction SilentlyContinue
Write-Host "Windows $([Environment]::OSVersion.Version) $env:PROCESSOR_ARCHITECTURE PowerShell $($PSVersionTable.PSVersion)"
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw 'Expected Windows x64' }
if (Test-Path $homeDir) { throw 'Expected a clean data folder' }
python -m venv $envDir
if ($LASTEXITCODE) { throw 'venv failed' }
Set-Location $env:RUNNER_TEMP
& $python -I -c "import platform, struct; print(platform.python_version()); assert struct.calcsize('P') == 8"
if ($LASTEXITCODE) { throw 'Expected 64-bit Python' }
& $python -m pip install --disable-pip-version-check "${wheel}[openrouter]"
if ($LASTEXITCODE) { throw 'Wheel install failed' }
& $tg --version
if ($LASTEXITCODE) { throw 'Version check failed' }
$info = & $tg info | Out-String
if ($LASTEXITCODE -or !$info.Contains("Data folder: $homeDir")) { throw "Unexpected profile $info" }
New-Item -ItemType Directory -Force $homeDir | Out-Null
$keys = Join-Path $homeDir '.env'
[IO.File]::WriteAllText($keys, "OPENROUTER_API_KEY=sk-or-ps`r`n", [Text.Encoding]::Unicode)
$info = & $tg info | Out-String
if ($LASTEXITCODE -or $info -notmatch 'OPENROUTER_API_KEY\): saved') { throw "UTF-16 key was missed $info" }

# Start via the module with the venv off PATH, then restart from a second folder via the launcher.
function Test-Dashboard($program, $arguments, $port) {
    $server = Start-Process -FilePath $program -ArgumentList ($arguments + @('--port', "$port")) -PassThru -NoNewWindow
    try {
        foreach ($i in 1..60) {
            if ($server.HasExited) { throw "Dashboard exited with $($server.ExitCode)" }
            try {
                $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:$port/"
                if ($response.StatusCode -eq 200) { return }
            } catch { Start-Sleep -Milliseconds 500 }
        }
        throw 'Dashboard did not answer'
    } finally {
        if (!$server.HasExited) {
            # The launcher can exit by itself once its child is killed, which taskkill reports as an error.
            taskkill.exe /PID $server.Id /T /F
            if (!$server.WaitForExit(10000)) { throw 'Could not stop the dashboard process tree' }
        }
    }
}
Test-Dashboard $python @('-m', 'ternguard', 'start', '--no-browser') 18765
$db = Join-Path $homeDir 'evaluations.sqlite3'
if (!(Test-Path $db)) { throw 'Missing database' }
$hash = (Get-FileHash $keys).Hash
Set-Location $envDir
& $python -m pip install --disable-pip-version-check --force-reinstall --no-deps $wheel
if ($LASTEXITCODE) { throw 'Reinstall failed' }
Test-Dashboard $tg @('start', '--no-browser') 18766
& pwsh -NoProfile -Command '& ".\Scripts\ternguard.exe" info; exit $LASTEXITCODE'
if ($LASTEXITCODE) { throw 'PowerShell 7 failed' }
& cmd.exe /d /c 'Scripts\ternguard.exe --version && Scripts\ternguard.exe info && Scripts\python.exe -m ternguard --version'
if ($LASTEXITCODE) { throw 'cmd.exe failed' }
& $python -m pip uninstall -y ternguard
if ($LASTEXITCODE -or (Test-Path $tg)) { throw 'Uninstall failed' }
if (!(Test-Path $db) -or (Get-FileHash $keys).Hash -ne $hash) { throw 'Data lost after reinstall or uninstall' }
Write-Host 'Passed Windows shell, restart, reinstall and uninstall checks'
