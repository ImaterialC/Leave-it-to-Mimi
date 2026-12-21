param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$MimiArgs
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {}
$env:PYTHONPATH = "$(Join-Path $PSScriptRoot 'src');$env:PYTHONPATH"

if ($MimiArgs.Count -gt 0) {
    & py -3.12 -P -m mimi @MimiArgs
    exit $LASTEXITCODE
}

& (Join-Path $PSScriptRoot 'mimi.bat')
