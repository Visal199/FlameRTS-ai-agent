# Starts FlameRTS on this Windows computer with a free local model. No API key needed.
# With -Share (share.cmd) it also makes a public link that other people can open.
# The first run downloads about 5 GB. Everything the app stores is in the .data folder.
param([int]$Port = 8000, [switch]$NoBrowser, [switch]$Share)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$data = Join-Path $root '.data'
$dbPort = 5433

function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)." } }
function Test-Port($number) {
    $client = New-Object Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', $number); $true } catch { $false } finally { $client.Dispose() }
}
function Test-Ollama { try { $null = Invoke-RestMethod "$env:OLLAMA_URL/api/version" -TimeoutSec 3; $true } catch { $false } }
function Get-Setting($name, $default) {
    $value = [Environment]::GetEnvironmentVariable($name)
    $file = Join-Path $root '.env'
    if (-not $value -and (Test-Path $file)) {
        $line = Get-Content $file | Where-Object { $_ -match "^\s*$name\s*=" } | Select-Object -Last 1
        if ($line) { $value = ($line -split '=', 2)[1].Trim().Trim('"', "'") }
    }
    if ($value) { $value } else { $default }
}

$pg = $null
$tunnel = $null
$dbDir = Join-Path $data 'db'
try {
    if ($Share -and (Test-Port $Port)) { throw "The app is already open. Press Ctrl+C in its window to stop it, then run share.cmd again." }
    if (Test-Port $Port) { throw "Port $Port is already in use. Is the app already open at http://localhost:$Port ? To use another port: .\start.cmd -Port 8080" }

    # ---- The model ----
    $env:OLLAMA_URL = (Get-Setting 'OLLAMA_URL' 'http://127.0.0.1:11434').TrimEnd('/')
    $model = Get-Setting 'OLLAMA_MODEL' 'qwen3.5:4b'
    if ((Get-Setting 'AI_PROVIDER' 'ollama') -eq 'ollama') {
        if (-not (Test-Ollama)) {
            $exe = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
            $found = Get-Command ollama -ErrorAction SilentlyContinue
            if ($found) { $exe = $found.Source }
            if (-not (Test-Path $exe)) {
                Write-Host 'Installing Ollama, the free program that runs the model...'
                winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
                Assert-Ok 'Installing Ollama'
            }
            if (-not (Test-Ollama)) { Start-Process $exe -ArgumentList 'serve' -WindowStyle Hidden }
            foreach ($i in 1..30) { if (Test-Ollama) { break }; Start-Sleep 1 }
            if (-not (Test-Ollama)) { throw 'Ollama did not start. Open the Ollama app and run this again.' }
        }
        $names = (Invoke-RestMethod "$env:OLLAMA_URL/api/tags").models | ForEach-Object { $_.name }
        if ($names -notcontains $model -and $names -notcontains "${model}:latest") {
            Write-Host "Downloading the model $model. This happens once and can take a while..."
            $request = [Net.WebRequest]::Create("$env:OLLAMA_URL/api/pull")
            $request.Method = 'POST'; $request.ContentType = 'application/json'
            $request.Timeout = 600000; $request.ReadWriteTimeout = 600000
            $bytes = [Text.Encoding]::UTF8.GetBytes((@{ model = $model } | ConvertTo-Json))
            $out = $request.GetRequestStream(); $out.Write($bytes, 0, $bytes.Length); $out.Close()
            $reader = New-Object IO.StreamReader($request.GetResponse().GetResponseStream())
            $shown = ''; $finished = $false
            while ($null -ne ($line = $reader.ReadLine())) {
                $state = $line | ConvertFrom-Json
                if ($state.error) { throw "Downloading the model failed: $($state.error)" }
                if ($state.status -eq 'success') { $finished = $true }
                if ($state.total -gt 100MB) {
                    $text = '{0:N1} of {1:N1} GB' -f ($state.completed / 1GB), ($state.total / 1GB)
                    if ($text -ne $shown) { Write-Host "`r  $text   " -NoNewline; $shown = $text }
                }
            }
            $reader.Close(); Write-Host ''
            if (-not $finished) { throw 'The model download was interrupted. Run this again to continue it.' }
        }
    }

    # ---- Python and the web page ----
    $python = Join-Path $root 'backend\.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) {
        Write-Host 'Setting up Python...'
        py -3 -m venv (Join-Path $root 'backend\.venv'); Assert-Ok 'Creating the Python environment'
    }
    & $python -m pip install -q --disable-pip-version-check -r (Join-Path $root 'backend\requirements.txt')
    Assert-Ok 'Installing Python packages'
    $web = Join-Path $root 'frontend'
    if (-not (Test-Path "$web\dist\index.html")) {
        Write-Host 'Building the web page...'
        if (-not (Test-Path "$web\node_modules")) { npm.cmd --prefix $web ci; Assert-Ok 'npm ci' }
        npm.cmd --prefix $web run build; Assert-Ok 'Building the web page'
    }

    # ---- A private database, separate from any other PostgreSQL data on this computer ----
    if (-not $env:DATABASE_URL) {
        $bin = Get-ChildItem "$env:ProgramFiles\PostgreSQL\*\bin\initdb.exe" -ErrorAction SilentlyContinue |
            Sort-Object { [int]($_.Directory.Parent.Name -replace '\D') } | Select-Object -Last 1
        if (-not $bin) { throw 'PostgreSQL is not installed. Run: winget install PostgreSQL.PostgreSQL.17   and start this again.' }
        # Later runs must use the version that made the database.
        $binNote = Join-Path $data 'postgres-bin.txt'
        $passwordFile = Join-Path $data 'db-password.txt'
        if (-not (Test-Path "$dbDir\PG_VERSION")) {
            Write-Host 'Creating the database...'
            $null = New-Item -ItemType Directory -Force $data
            [IO.File]::WriteAllText($passwordFile, [guid]::NewGuid().ToString('N'))
            [IO.File]::WriteAllText($binNote, $bin.DirectoryName)
            & $bin.FullName -D $dbDir -U agent -A scram-sha-256 "--pwfile=$passwordFile" -E UTF8 --locale=C | Out-Null
            Assert-Ok 'Creating the database'
        }
        $pgBin = [IO.File]::ReadAllText($binNote).Trim()
        $env:PGPASSWORD = [IO.File]::ReadAllText($passwordFile).Trim()
        & "$pgBin\pg_ctl.exe" -D $dbDir status | Out-Null
        if ($LASTEXITCODE -ne 0) {
            while (Test-Port $dbPort) { $dbPort++ }
            # Start-Process, because a server started directly would keep this script's output open.
            $p = Start-Process "$pgBin\pg_ctl.exe" -PassThru -WindowStyle Hidden -ArgumentList @(
                '-D', "`"$dbDir`"", '-l', "`"$data\db.log`"", '-o', "`"-p $dbPort -c listen_addresses=127.0.0.1`"", 'start')
            $null = $p.Handle
            $p.WaitForExit()
            foreach ($i in 1..30) { & "$pgBin\pg_isready.exe" -q -h 127.0.0.1 -p $dbPort; if ($LASTEXITCODE -eq 0) { break }; Start-Sleep 1 }
            if ($LASTEXITCODE -ne 0) { throw "The database did not start. See $data\db.log" }
        } else {
            $dbPort = [int](Get-Content "$dbDir\postmaster.pid")[3]
        }
        $pg = "$pgBin\pg_ctl.exe"
        $env:DATABASE_URL = "postgresql+psycopg://agent:$($env:PGPASSWORD)@127.0.0.1:$dbPort/agent"
        $exists = & "$pgBin\psql.exe" -h 127.0.0.1 -p $dbPort -U agent -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='agent'"
        if ($exists -ne '1') { & "$pgBin\createdb.exe" -h 127.0.0.1 -p $dbPort -U agent agent; Assert-Ok 'Creating the database' }
    }

    # ---- A public link through Cloudflare, only with -Share ----
    if ($Share) {
        # Strangers may find the link, so new people always need a code.
        $codeFile = Join-Path $data 'signup-code.txt'
        $env:SIGNUP_CODE = Get-Setting 'SIGNUP_CODE' ''
        if (-not $env:SIGNUP_CODE) {
            $null = New-Item -ItemType Directory -Force $data
            if (-not (Test-Path $codeFile)) { [IO.File]::WriteAllText($codeFile, [guid]::NewGuid().ToString('N').Substring(0, 10)) }
            $env:SIGNUP_CODE = [IO.File]::ReadAllText($codeFile).Trim()
        }
        $cloudflared = Join-Path $data 'cloudflared.exe'
        if (-not (Test-Path $cloudflared)) {
            Write-Host 'Downloading Cloudflare Tunnel (about 60 MB, only once)...'
            [Net.ServicePointManager]::SecurityProtocol = 'Tls12'
            $new = Join-Path $data 'cloudflared-new.exe'
            (New-Object Net.WebClient).DownloadFile('https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe', $new)
            $signature = Get-AuthenticodeSignature $new
            if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O="?Cloudflare') {
                Remove-Item $new; throw 'The Cloudflare download is not signed by Cloudflare, so it was deleted. Try again later.'
            }
            Move-Item $new $cloudflared
        }
        $tunnelLog = Join-Path $data 'tunnel.log'
        # -NoNewWindow, so closing this window also closes the link.
        $tunnel = Start-Process $cloudflared -PassThru -NoNewWindow -RedirectStandardError $tunnelLog -ArgumentList @(
            'tunnel', '--no-autoupdate', '--url', "http://127.0.0.1:$Port")
        $link = $null
        foreach ($i in 1..40) {
            Start-Sleep 1
            $match = Select-String -Path $tunnelLog -Pattern 'https://[a-z0-9]+(-[a-z0-9]+)+\.trycloudflare\.com' | Select-Object -First 1
            if ($match) { $link = $match.Matches[0].Value; break }
            if ($tunnel.HasExited) { break }
        }
        if (-not $link) { throw "Cloudflare did not give a link. Check the internet connection and try again. Details: $tunnelLog" }
        Write-Host "`n  Send people these two things:" -ForegroundColor Green
        Write-Host "    Link:          $link" -ForegroundColor Green
        Write-Host "    Sign-up code:  $env:SIGNUP_CODE" -ForegroundColor Green
        Write-Host "  The link works until you close this window. Next time there is a new link."
    }

    # ---- The app ----
    # Only this computer can reach the app, so anyone using it may create an account.
    $env:OPEN_SIGNUP = Get-Setting 'OPEN_SIGNUP' 'true'
    Write-Host "`nFlameRTS is starting at http://localhost:$Port   Press Ctrl+C here to stop it.`n"
    if (-not $NoBrowser) {
        $null = Start-Job -ArgumentList $Port { param($port)
            foreach ($i in 1..60) { try { $null = Invoke-WebRequest "http://127.0.0.1:$port/" -UseBasicParsing -TimeoutSec 2; Start-Process "http://localhost:$port"; break } catch { Start-Sleep 1 } } }
    }
    Set-Location (Join-Path $root 'backend')
    $quiet = @(); if ($Share) { $quiet = @('--no-access-log') }  # keeps the link in view
    & $python -m uvicorn app.main:app --host 127.0.0.1 --port $Port @quiet
} catch {
    Write-Host "`n$($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    if ($tunnel -and -not $tunnel.HasExited) { Stop-Process -Id $tunnel.Id -Force -ErrorAction SilentlyContinue }
    if ($pg) { & $pg -D $dbDir -m fast stop | Out-Null }
}
