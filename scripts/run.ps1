param(
    [ValidateSet('test','demo','bench-demo','bench-check','bench-dev','latency','align-demo','validation-check','validation-sensors','seal-demo','fetch','small','audit','ingest','watch','snapshots','cv','freeze','queue','revise','workbench','check-ui','agent-check','tools','ask','ask-trace','agent','qwen-check','qwen-smoke')]
    [string]$Action = 'test',
    [string]$BasePython = 'python.exe',
    [string]$Wheelhouse,
    [string]$Question
)
$ErrorActionPreference = 'Stop'
if ($Action -in @('ask','ask-trace','agent') -and $PSBoundParameters.ContainsKey('Question') -and
    [string]::IsNullOrWhiteSpace($Question)) {
    throw 'Pass a nonempty -Question'
}
. (Join-Path $PSScriptRoot 'env.ps1')
if (-not (Test-Path -LiteralPath $python)) {
    & $BasePython -I -B -c "import sys; assert sys.version_info[:2] == (3,12), 'Requires CPython 3.12'"
    if ($LASTEXITCODE) { throw 'Pass -BasePython with the path to Python 3.12' }
    & $BasePython -I -B -m venv --copies .venv
    if ($LASTEXITCODE) { throw 'Could not create project environment' }
}
& $python -I -B -c "from pathlib import Path; import sys; assert sys.version_info[:2]==(3,12) and Path(sys.prefix).resolve()==Path('.venv').resolve() and sys.prefix!=sys.base_prefix"
if ($LASTEXITCODE) { throw 'Unexpected Python environment' }
$lock = (Get-FileHash -LiteralPath requirements.lock).Hash
$marker = '.venv\.installed'
if (!(Test-Path -LiteralPath $marker) -or (Get-Content -Raw -LiteralPath $marker).Trim() -ne $lock) {
    $options = @('--only-binary=:all:', '--no-input', '--no-compile')
    if ($Wheelhouse) { $options += @('--no-index', '--find-links', $Wheelhouse) }
    & $python -B -m pip --isolated --cache-dir $env:PIP_CACHE_DIR --disable-pip-version-check install @options -r requirements.lock
    if ($LASTEXITCODE) { throw 'Installation failed' }
    & $python -B -m pip check
    if ($LASTEXITCODE) { throw 'Incompatible packages' }
    Set-Content -LiteralPath $marker -Value $lock -Encoding ascii
}
switch ($Action) {
    'test'  { & $python -B -m pytest -q }
    'demo'  { & $python -B -m fleet.demo }
    'bench-demo' { & $python -B -m fleet.bench }
    'bench-check' { & $python -B -m fleet.bench_dev }
    'bench-dev' { & $python -B -m fleet.bench_dev --run }
    'latency' { & $python -B -m fleet.latency }
    'align-demo' { & $python -B -m fleet.alignment }
    'validation-check' { & $python -B -m fleet.validation_check }
    'validation-sensors' { & $python -B -m fleet.validation_sensors }
    'seal-demo' { & $python -B -m fleet.seal_demo }
    'fetch' { & $python -B -m fleet.download }
    'small' { & $python -B -m fleet.download --small }
    'audit' { & $python -B -m fleet.audit }
    'ingest' { & $python -B -m fleet.scheduler }
    'ask' {
        if ($PSBoundParameters.ContainsKey('Question')) { & $python -B -m fleet.handover $Question }
        else { & $python -B -m fleet.handover }
    }
    { $_ -in @('ask-trace','agent') } {
        $mode = if ($Action -eq 'agent') { 'qwen' } else { 'keywords' }
        if ($PSBoundParameters.ContainsKey('Question')) { & $python -B -m fleet.agent $mode $Question }
        else { & $python -B -m fleet.agent $mode }
    }
    'qwen-check' { & $python -B -m fleet.qwen }
    'qwen-smoke' { & $python -B -m fleet.qwen --smoke }
    'tools' { & $python -B -m fleet.tool_host }
    'agent-check' { & $python -B -m evaluation }
    'check-ui' { & $python -B scripts/check_workbench.py }
    'workbench' { & $python -B -m fleet.workbench }
    'revise' { & $python -B -m fleet.revision }
    'queue' { & $python -B -m fleet.queue }
    'freeze' { & $python -B -m fleet.freeze }
    'cv' { & $python -B -m fleet.cv }
    'snapshots' { & $python -B -m fleet.snapshots }
    'watch'  { & $python -B -m fleet.scheduler --watch 60 }
}
if ($LASTEXITCODE) { throw "Command failed: $Action" }
