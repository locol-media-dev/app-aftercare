<#
.SYNOPSIS
    List and requeue async plugin deliveries (the plugin_outbox table).

.DESCRIPTION
    Thin wrapper over plugin_outbox.py next to this script (standard library only).
    Envelopes are never printed: they hold emails and redeem links. Only dead rows
    can be requeued; they go back to pending, due immediately, with a fresh attempt
    budget, and the running BackEnd delivers them within seconds.

.EXAMPLE
    ./scripts/plugin-outbox.ps1 list
.EXAMPLE
    ./scripts/plugin-outbox.ps1 list --status pending
.EXAMPLE
    ./scripts/plugin-outbox.ps1 requeue 12 13
#>

$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'plugin_outbox.py'

if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 $script @args
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    & python $script @args
} else {
    Write-Error 'Python 3 is required (py or python on PATH).'
    exit 1
}
exit $LASTEXITCODE
