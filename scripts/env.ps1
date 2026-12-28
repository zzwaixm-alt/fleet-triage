# Dot-source from PowerShell. All changes apply only to this process.
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if ($IsWindows -or $env:OS -eq 'Windows_NT') {
    if (-not $env:GITHUB_ACTIONS -and $root -notlike 'D:\projects\*') {
        throw 'Use a checkout under D:\projects.'
    }
}
Set-Location -LiteralPath $root -ErrorAction Stop
$env:TEMP = $env:TMP = $env:TMPDIR = "$root\.local\tmp"
$env:HOME = $env:USERPROFILE = "$root\.local\home"
$env:APPDATA = "$root\.local\home\AppData\Roaming"
$env:LOCALAPPDATA = "$root\.local\home\AppData\Local"
$env:PIP_CACHE_DIR = "$root\.local\pip"
$env:UV_CACHE_DIR = "$root\.local\uv"
$env:npm_config_cache = "$root\.local\npm"
$env:XDG_CACHE_HOME = "$root\.local\cache"
$env:HF_HOME = "$root\.local\hf"
$env:HF_HUB_CACHE = "$root\.local\hf\hub"
$env:HF_DATASETS_CACHE = "$root\.local\hf\datasets"
$env:TORCH_HOME = "$root\.local\torch"
$env:MPLCONFIGDIR = "$root\.local\mpl"
$env:CUDA_CACHE_PATH = "$root\.local\cuda"
$env:GH_CONFIG_DIR = "$root\.local\gh-config"
$env:GH_CACHE_DIR = "$root\.local\gh"
$env:GH_NO_UPDATE_NOTIFIER = $env:GH_NO_EXTENSION_UPDATE_NOTIFIER = '1'
$env:PYTHONUSERBASE = "$root\.local\python"
$env:PYTHONUTF8 = $env:PYTHONNOUSERSITE = $env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = ''
$env:PIP_PREFIX = $env:PIP_TARGET = $env:PIP_USER = $env:PIP_ROOT = $null
$env:PIP_CONFIG_FILE = 'NUL'
$env:PIP_DISABLE_PIP_VERSION_CHECK = $env:PIP_REQUIRE_VIRTUALENV = '1'
$env:OPENBLAS_NUM_THREADS = $env:MKL_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '4'
$env:PATH = "$root\.local\bin;$env:PATH"
foreach ($dir in @($env:TEMP, $env:HOME, $env:APPDATA, $env:LOCALAPPDATA, $env:GH_CONFIG_DIR)) {
    [IO.Directory]::CreateDirectory($dir) | Out-Null
}
$python = "$root\.venv\Scripts\python.exe"
