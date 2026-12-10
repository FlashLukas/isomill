# Builds the Windows release: dist\isomill\isomill.exe and dist\isomill-<version>-windows-x64.zip.
# Run from anywhere: powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# Uses the project's .venv (created if missing) with PyInstaller added.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    py -3 -m venv .venv
    if ($LASTEXITCODE) { throw "creating .venv failed" }
}
& $py -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller
if ($LASTEXITCODE) { throw "pip install failed" }

$version = & $py -c "import isomill; print(isomill.__version__)"
& $py -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\isomill.spec
if ($LASTEXITCODE) { throw "PyInstaller failed" }

Copy-Item README.md, LICENSE dist\isomill\
Copy-Item examples dist\isomill\examples -Recurse
$zip = "dist\isomill-$version-windows-x64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path dist\isomill -DestinationPath $zip
Write-Host "built $zip"
