# Installs App Aftercare from this release package, with any plugins in plugins\ (CORE-66).
#
#   powershell -ExecutionPolicy Bypass -File install.ps1                install, or refresh
#   powershell -ExecutionPolicy Bypass -File install.ps1 -From ..\app-aftercare-0.2.0   upgrade
#   ... install.ps1 -Reconfigure     ask every question again
#   ... install.ps1 -Yes             accept every default, install every plugin, no questions
#   ... install.ps1 -Plugins a,b     install these plugins only   (-NoPlugins: none)
#   ... install.ps1 -LocalImages     don't pull images (they were built on this computer)
#
# install.sh next to this does the same on Linux and Mac, and its header explains each
# step. In short: check Docker; write .env; for each plugins\<folder>\aftercare-install.yaml
# ask, add its override to COMPOSE_FILE and write the one merged plugins.yaml; pull or
# build; start; wait until healthy; run each plugin's after_start script.
#
# Running it again is safe: it reads earlier answers back from .env, never deletes
# anything in data\, and rewrites only data\plugins-config\plugins.yaml and
# data\docker-compose.plugins.yml.
#
# Works in Windows PowerShell 5.1 and PowerShell 7.

param(
    [switch]$Yes,
    [switch]$Reconfigure,
    [switch]$LocalImages,
    [string[]]$Plugins,
    [switch]$NoPlugins,
    [string]$From
)

# Continue, not Stop: in Windows PowerShell 5.1 a native program's stderr becomes an
# error record, and Stop would end the script on Docker's progress output. Every native
# call checks $LASTEXITCODE instead.
$ErrorActionPreference = 'Continue'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Here
# Child processes (Docker, plugins' after_start scripts) start in the .NET current
# directory, which Set-Location doesn't move.
[Environment]::CurrentDirectory = $Here
$EnvFile = Join-Path $Here '.env'
$Sep = [char]0x1f
$Utf8 = New-Object System.Text.UTF8Encoding($false)
# Decode what Docker prints as UTF-8: plugin summaries may hold more than ASCII.
$PreviousOutputEncoding = [Console]::OutputEncoding
try { [Console]::OutputEncoding = $Utf8 } catch { }

function Say([string]$Text) { Write-Host $Text }
function Stop-Install([string]$Text) {
    Write-Host ''
    Write-Host $Text -ForegroundColor Red
    try { [Console]::OutputEncoding = $PreviousOutputEncoding } catch { }
    exit 1
}

if (-not (Test-Path (Join-Path $Here 'docker-compose.yml'))) {
    Stop-Install "Run this from the folder it came in (the one with docker-compose.yml)."
}

# --- .env --------------------------------------------------------------------

function Read-EnvLines {
    if (Test-Path $EnvFile) { return @([System.IO.File]::ReadAllLines($EnvFile)) }
    return @()
}
function Write-EnvLines($Lines) {
    if ($null -eq $Lines) { $Lines = @() }
    # UTF-8 without a BOM: Compose reads a BOM as part of the first variable's name.
    [System.IO.File]::WriteAllLines($EnvFile, [string[]]$Lines, $Utf8)
}
function Get-EnvValue([string]$Key) {
    $value = $null
    foreach ($line in (Read-EnvLines)) {
        if ($line -match "^\s*$([regex]::Escape($Key))=(.*)$") { $value = $Matches[1] }
    }
    return $value
}
function Test-EnvKey([string]$Key) { return ($null -ne (Get-EnvValue $Key)) }
# Replace the key's line in place (dropping later duplicates), or append it.
function Set-EnvValue([string]$Key, [string]$Value) {
    $out = New-Object System.Collections.Generic.List[string]
    $done = $false
    foreach ($line in (Read-EnvLines)) {
        if ($line -match "^\s*$([regex]::Escape($Key))=") {
            if (-not $done) { $out.Add("$Key=$Value"); $done = $true }
        } else { $out.Add($line) }
    }
    if (-not $done) { $out.Add("$Key=$Value") }
    Write-EnvLines $out.ToArray()
}
function Remove-EnvValue([string]$Key) {
    if (-not (Test-Path $EnvFile)) { return }
    Write-EnvLines @((Read-EnvLines) | Where-Object { $null -ne $_ -and $_ -notmatch "^\s*$([regex]::Escape($Key))=" })
}

function Read-Answer([string]$Prompt, [string]$Default) {
    if ($Yes) { return $Default }
    $shown = ''
    if ($Default) { $shown = " [$Default]" }
    $answer = Read-Host "$Prompt$shown"
    if ($null -eq $answer) { $answer = '' }
    $answer = $answer.Trim()
    if (-not $answer) { return $Default }
    return $answer
}
function Read-YesNo([string]$Prompt, [bool]$Default) {
    if ($Yes) { return $Default }
    $hint = '[y/N]'
    if ($Default) { $hint = '[Y/n]' }
    $answer = "$(Read-Host "$Prompt $hint")".Trim().ToLower()
    if (-not $answer) { return $Default }
    return (@('y', 'yes') -contains $answer)
}
function Split-List([string]$Text) {
    if (-not $Text) { return @() }
    return @($Text.Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

# --- 1. Docker ---------------------------------------------------------------

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Stop-Install "Docker isn't installed. Install Docker Desktop, then run this again."
}
& docker compose version *> $null
if ($LASTEXITCODE -ne 0) { Stop-Install "Docker Compose v2 isn't available ('docker compose'). Update Docker Desktop, then run this again." }
& docker info *> $null
if ($LASTEXITCODE -ne 0) { Stop-Install "Docker isn't running. Start Docker Desktop, wait until it says it's running, and run this again." }

# --- Upgrade: bring data\ and .env across ------------------------------------

function Test-PackageDataEmpty {
    $data = Join-Path $Here 'data'
    if (-not (Test-Path $data)) { return $true }
    $files = @(Get-ChildItem $data -Recurse -Force -File | Where-Object { $_.Name -ne '.gitkeep' })
    return ($files.Count -eq 0)
}

if ($From) {
    if (-not (Test-Path $From -PathType Container)) { Stop-Install "Can't find the folder $From." }
    $old = (Resolve-Path $From).ProviderPath
    if ($old -eq $Here) { Stop-Install "-From names this folder. Give the older install's folder." }
    if (-not (Test-Path (Join-Path $old 'data'))) { Stop-Install "$old has no data folder, so there's nothing to bring across." }
    if (-not (Test-PackageDataEmpty)) { Stop-Install "This folder already has data in data\. Upgrading would mix two installs, so nothing was moved." }
    Say "Stopping the install in $old..."
    Push-Location $old
    & docker compose down
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { Stop-Install "Couldn't stop the install in $old, so nothing was moved. Stop it (docker compose down, in that folder) and run this again." }
    try {
        if (Test-Path (Join-Path $Here 'data')) { Remove-Item (Join-Path $Here 'data') -Recurse -Force -Confirm:$false -ErrorAction Stop }
        Move-Item (Join-Path $old 'data') (Join-Path $Here 'data') -ErrorAction Stop
        if (Test-Path (Join-Path $old '.env')) {
            if (Test-Path $EnvFile) { Move-Item $EnvFile (Join-Path $Here '.env.from-package') -Force -ErrorAction Stop }
            Move-Item (Join-Path $old '.env') $EnvFile -ErrorAction Stop
        }
    } catch {
        Stop-Install "Moving the data failed: $($_.Exception.Message). Your data is still in $old\data (or here, if part of it moved). Nothing was deleted."
    }
    Say "Moved data\ and .env from $old."
}

$FirstInstall = -not (Test-Path (Join-Path $Here 'data\keys\db_encryption.key'))

# --- 2. Core's questions -----------------------------------------------------

if (-not (Test-Path $EnvFile)) {
    $example = Join-Path $Here '.env.example'
    if (Test-Path $example) { Write-EnvLines @([System.IO.File]::ReadAllLines($example)) } else { Write-EnvLines @() }
}

$Image = "$(& docker compose -f docker-compose.yml config --images 2>$null | Select-Object -First 1)".Trim()
if (-not $Image) { Stop-Install "Couldn't read the image name from docker-compose.yml. Is the file intact?" }
$Version = $Image.Substring($Image.LastIndexOf(':') + 1)
Say "Installing App Aftercare $Version in $Here."
Say ''

if ($Reconfigure -or -not (Test-EnvKey 'AFTERCARE_WEB_PORT')) {
    $webDefault = Get-EnvValue 'AFTERCARE_WEB_PORT'; if (-not $webDefault) { $webDefault = '8501' }
    $apiDefault = Get-EnvValue 'AFTERCARE_BACKEND_PORT'; if (-not $apiDefault) { $apiDefault = '8000' }
    $webPort = Read-Answer 'Port for the web app on this computer' $webDefault
    $apiPort = Read-Answer 'Port for the API and the Content Editor' $apiDefault
    $current = "$(Get-EnvValue 'AFTERCARE_API_URL')" -replace '^https?://([^:/]+).*$', '$1'
    if ($current -eq 'localhost') { $current = '' }
    $hostName = 'localhost'
    if (Read-YesNo 'Will you use App Aftercare from another computer?' ([bool]$current)) {
        $answer = Read-Answer "This computer's address, as the other computer reaches it (e.g. 192.168.1.10)" $current
        if ($answer) { $hostName = $answer }
    }
    Set-EnvValue 'AFTERCARE_WEB_PORT' $webPort
    Set-EnvValue 'AFTERCARE_BACKEND_PORT' $apiPort
    Set-EnvValue 'AFTERCARE_API_URL' "http://${hostName}:$apiPort"
    Set-EnvValue 'AFTERCARE_WWW_URL' "http://${hostName}:$apiPort"
    Set-EnvValue 'AFTERCARE_WEB_URL' "http://${hostName}:$webPort"
}
$WebUrl = Get-EnvValue 'AFTERCARE_WEB_URL'; if (-not $WebUrl) { $WebUrl = 'http://localhost:8501' }

# --- Images: core's first, because the helper runs in it ---------------------

if ($LocalImages) {
    & docker image inspect $Image *> $null
    if ($LASTEXITCODE -ne 0) { Stop-Install "-LocalImages, but $Image isn't on this computer. Build it first." }
} else {
    Say "Getting App Aftercare $Version (the first time takes a few minutes)..."
    & docker pull $Image
    if ($LASTEXITCODE -ne 0) { Stop-Install "Couldn't download $Image. Check the internet connection and run this again." }
}

$PluginsMount = ((Join-Path $Here 'plugins') -replace '\\', '/') + ':/install/plugins:ro'
function Invoke-Helper([string[]]$Arguments) {
    $all = @('run', '--rm', '--entrypoint', '/app/BackEnd/.venv/bin/python', '-v', $PluginsMount, $Image,
             '/app/scripts/compose_install.py') + $Arguments + @('--root', '/install')
    $lines = & docker @all
    $script:HelperCode = $LASTEXITCODE
    return @($lines)
}

# --- 3. Plugins --------------------------------------------------------------

$Found = New-Object System.Collections.Generic.List[object]
$Questions = New-Object System.Collections.Generic.List[object]
if (Test-Path (Join-Path $Here 'plugins') -PathType Container) {
    $records = Invoke-Helper @('discover')
    if ($HelperCode -ne 0) { Stop-Install "A plugin in plugins\ can't be installed (above). Nothing was changed." }
    foreach ($record in $records) {
        if (-not $record) { continue }
        $f = "$record".Split($Sep)
        if ($f[0] -eq 'plugin') {
            $Found.Add([pscustomobject]@{ Name = $f[1]; Build = $f[2]; Override = $f[3]; Ps1 = $f[4]; Summary = $f[6] })
        } elseif ($f[0] -eq 'question') {
            $Questions.Add([pscustomobject]@{ Plugin = $f[1]; Key = $f[2]; Platforms = (Split-List $f[3]); WhenKey = $f[4]
                                              WhenValue = $f[5]; Choices = @($f[6].Split('|') | Where-Object { $_ })
                                              Default = $f[7]; Prompt = $f[8] })
        }
    }
}

$Previous = Split-List (Get-EnvValue 'AFTERCARE_INSTALL_PLUGINS')
$Declined = Split-List (Get-EnvValue 'AFTERCARE_INSTALL_PLUGINS_DECLINED')
$Available = @($Found | ForEach-Object { $_.Name })
$Chosen = New-Object System.Collections.Generic.List[string]
$NotChosen = New-Object System.Collections.Generic.List[string]
$Given = @()
if ($PSBoundParameters.ContainsKey('Plugins')) { $Given = @($Plugins | ForEach-Object { Split-List $_ }) }
foreach ($name in $Given) {
    if ($Available -notcontains $name) { Stop-Install "There's no plugin named $name in plugins\." }
}

foreach ($plugin in $Found) {
    $name = $plugin.Name
    if ($NoPlugins) { $NotChosen.Add($name) }
    elseif ($PSBoundParameters.ContainsKey('Plugins')) {
        if ($Given -contains $name) { $Chosen.Add($name) } else { $NotChosen.Add($name) }
    }
    elseif (-not $Reconfigure -and $Previous -contains $name) { $Chosen.Add($name) }
    elseif (-not $Reconfigure -and $Declined -contains $name) { $NotChosen.Add($name) }
    else {
        Say ''
        Say "Plugin: $name"
        Say "  $($plugin.Summary)"
        if (Read-YesNo 'Install it?' $true) { $Chosen.Add($name) } else { $NotChosen.Add($name) }
    }
}

foreach ($name in $Previous) {
    if ($Available -notcontains $name) {
        Say "Note: $name was installed before, but isn't in plugins\ any more, so it's left out. Its files in data\ are kept."
    } elseif (-not $Chosen.Contains($name)) {
        Say "Note: $name is being removed. Its files in data\ are kept."
    }
}

# Each chosen plugin's questions.
foreach ($q in $Questions) {
    if (-not $Chosen.Contains($q.Plugin)) { continue }
    if ($q.Platforms -notcontains 'windows') { continue }
    if ($q.WhenKey -and "$(Get-EnvValue $q.WhenKey)" -ne $q.WhenValue) { continue }
    if (-not $Reconfigure -and (Test-EnvKey $q.Key)) { continue }
    $default = $q.Default
    if (Test-EnvKey $q.Key) { $default = Get-EnvValue $q.Key }
    $prompt = "[$($q.Plugin)] $($q.Prompt)"
    if ($q.Choices.Count -gt 0) { $prompt = "$prompt ($($q.Choices -join ', '))" }
    while ($true) {
        $answer = Read-Answer $prompt $default
        if ($q.Choices.Count -eq 0 -or $q.Choices -contains $answer -or $Yes) { break }
        Say "  Please answer one of: $($q.Choices -join ', ')"
    }
    Set-EnvValue $q.Key $answer
}

New-Item -ItemType Directory -Force (Join-Path $Here 'data\keys'), (Join-Path $Here 'data\db') | Out-Null
$ChosenList = ($Chosen | Sort-Object) -join ','
$PluginsYaml = Join-Path $Here 'data\plugins-config\plugins.yaml'
$PluginsOverride = Join-Path $Here 'data\docker-compose.plugins.yml'
if ($Chosen.Count -gt 0) {
    New-Item -ItemType Directory -Force (Join-Path $Here 'data\plugins-config') | Out-Null
    $yaml = Invoke-Helper @('render-plugins-yaml', '--plugins', $ChosenList)
    if ($HelperCode -ne 0) { Stop-Install "Couldn't merge the plugins' settings (above). Nothing was started." }
    $override = Invoke-Helper @('render-override', '--plugins', $ChosenList)
    if ($HelperCode -ne 0) { Stop-Install "Couldn't write the plugins' Compose file (above). Nothing was started." }
    [System.IO.File]::WriteAllText($PluginsYaml, (($yaml -join "`n") + "`n"), $Utf8)
    [System.IO.File]::WriteAllText($PluginsOverride, (($override -join "`n") + "`n"), $Utf8)
    $files = @('docker-compose.yml') + @($Found | Where-Object { $Chosen.Contains($_.Name) } | ForEach-Object { $_.Override }) + @('data/docker-compose.plugins.yml')
    # ':' on every system: these paths are relative, so there's no drive letter to clash with.
    Set-EnvValue 'COMPOSE_PATH_SEPARATOR' ':'
    Set-EnvValue 'COMPOSE_FILE' ($files -join ':')
} else {
    Remove-Item $PluginsYaml, $PluginsOverride -Force -ErrorAction SilentlyContinue
    Remove-EnvValue 'COMPOSE_FILE'
    Remove-EnvValue 'COMPOSE_PATH_SEPARATOR'
}
Set-EnvValue 'AFTERCARE_INSTALL_PLUGINS' $ChosenList
Set-EnvValue 'AFTERCARE_INSTALL_PLUGINS_DECLINED' (($NotChosen | Sort-Object) -join ',')

# --- 4. Images and start -----------------------------------------------------

$build = @($Found | Where-Object { $Chosen.Contains($_.Name) -and $_.Build -eq 'local' }).Count -gt 0
if (-not $LocalImages -and $Chosen.Count -gt 0) {
    & docker compose pull --ignore-buildable --quiet
    if ($LASTEXITCODE -ne 0) { Say "Note: some images couldn't be pulled; starting with what's here." }
}
if ($build) {
    Say ''
    Say "Building the plugins' images on this computer (a few minutes the first time)..."
    & docker compose build
    if ($LASTEXITCODE -ne 0) { Stop-Install "Building a plugin's image failed (above). App Aftercare wasn't started." }
}

Say ''
Say 'Starting App Aftercare...'
& docker compose up -d --remove-orphans
if ($LASTEXITCODE -ne 0) { Stop-Install "Starting failed (above). If it says a port is already allocated, another program (perhaps another App Aftercare install) is using it: run install.ps1 -Reconfigure and choose other ports. See also 'If it doesn't start' in README.md." }

Say 'Waiting for App Aftercare to be ready (up to 3 minutes)...'
$status = ''
for ($waited = 0; $waited -lt 180; $waited += 5) {
    # By service, not by name: the container is named after this folder (CORE-73).
    $container = "$(& docker compose ps -q aftercare 2>$null | Select-Object -First 1)".Trim()
    $status = ''
    if ($container) { $status = "$(& docker inspect -f '{{.State.Health.Status}}' $container 2>$null)".Trim() }
    if ($status -eq 'healthy') { break }
    Start-Sleep -Seconds 5
}
if ($status -ne 'healthy') {
    & docker compose logs --tail 30 aftercare
    if (-not $status) { $status = 'unknown' }
    Stop-Install "App Aftercare didn't become ready in 3 minutes (status: $status). The log is above; see 'If it doesn't start' in README.md."
}

# --- 5. Plugins' after_start -------------------------------------------------

$summary = New-Object System.Collections.Generic.List[string]
foreach ($plugin in $Found) {
    if (-not $Chosen.Contains($plugin.Name)) { continue }
    $result = 'ready'
    if ($plugin.Ps1) {
        $reason = 'install'
        if ($Previous -contains $plugin.Name) { $reason = 'refresh' }
        Say ''
        Say "[$($plugin.Name)] running $($plugin.Ps1)"
        $env:AFTERCARE_INSTALL_NONINTERACTIVE = $(if ($Yes) { '1' } else { '0' })
        $env:AFTERCARE_INSTALL_REASON = $reason
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Here $plugin.Ps1)
        if ($LASTEXITCODE -ne 0) { $result = 'needs attention (see above)' }
        Remove-Item Env:AFTERCARE_INSTALL_NONINTERACTIVE, Env:AFTERCARE_INSTALL_REASON -ErrorAction SilentlyContinue
    }
    $summary.Add("  $($plugin.Name): $result")
}

Say ''
Say "App Aftercare is running. Open $WebUrl"
if ($FirstInstall) { Say 'Register an account: the first one is yours.' }
if ($summary.Count -gt 0) { Say 'Plugins:'; $summary | ForEach-Object { Say $_ } }
Say ''
Say "Before you store anything real, copy data\keys\db_encryption.key somewhere off this computer. It's the only key to your stored API keys."
try { [Console]::OutputEncoding = $PreviousOutputEncoding } catch { }
exit 0
