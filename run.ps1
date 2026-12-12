$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Resolve-Python {
    $cmd = Get-Command py -ErrorAction SilentlyContinue
    if ($cmd) {
        try {
            & py -3.12 -c "import sys" *> $null
            if ($LASTEXITCODE -eq 0) { return @("py", "-3.12") }
        } catch { }
        return @("py", "-3")
    }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($python) { return @("python") }
    throw "Python was not found. Install Python 3.12+ and make sure 'py' or 'python' is on PATH."
}

$py = Resolve-Python
$venvPython = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Host "Creating virtual environment in .venv ..."
    & $py[0] @($py[1..($py.Length - 1)] + @("-m", "venv", ".venv"))
}

if (-not (Test-Path $venvPython)) {
    throw "Virtual environment was not created at $venvPython."
}

Write-Host "Installing dependencies ..."
& $venvPython -m pip install -q -r (Join-Path $Root "requirements.txt")

$sampleCsv = Join-Path $Root "data\sample\sales_2024_2025.csv"
if (-not (Test-Path $sampleCsv)) {
    Write-Host "Generating demo dataset ..."
    & $venvPython (Join-Path $Root "scripts\generate_sample_data.py")
}

Write-Host "Starting Thiranex dashboard at http://127.0.0.1:8000"
& $venvPython -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
