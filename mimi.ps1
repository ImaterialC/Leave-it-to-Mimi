param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$MimiArgs
)

$ErrorActionPreference = 'Stop'
$env:PYTHONPATH = "$(Join-Path $PSScriptRoot 'src');$env:PYTHONPATH"

if ($MimiArgs.Count -gt 0) {
    & py -3.12 -m mimi @MimiArgs
    exit $LASTEXITCODE
}

& (Join-Path $PSScriptRoot 'mimi.bat')
