$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

$PythonExe = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }
$SamExe = if (Get-Command sam -ErrorAction SilentlyContinue) { "sam" } else { "C:\Program Files\Amazon\AWSSAMCLI\bin\sam.cmd" }

$StrandsPythonDir = Join-Path $RootDir "backend\layers\strands\python"
if (Test-Path $StrandsPythonDir) {
    Remove-Item -Recurse -Force $StrandsPythonDir
}
New-Item -ItemType Directory -Force -Path $StrandsPythonDir | Out-Null

Write-Host "Installing Linux x86_64 manylinux wheels for StrandsLayer..."
& $PythonExe -m pip install `
    --platform manylinux2014_x86_64 `
    --platform manylinux_2_17_x86_64 `
    --implementation cp `
    --python-version 3.12 `
    --only-binary=:all: `
    --no-deps `
    --target $StrandsPythonDir `
    -r "backend\layers\strands\requirements-linux.txt"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Running sam validate --lint..."
& $SamExe validate --lint
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Running sam build..."
& $SamExe build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# Verify native Linux .so binaries and ensure zero Windows .pyd binaries exist.
$PydFiles = @(Get-ChildItem -Recurse ".aws-sam\build" -Filter "*.pyd") + @(Get-ChildItem -Recurse $StrandsPythonDir -Filter "*.pyd")
if ($PydFiles.Count -gt 0) {
    Write-Error "Found Windows .pyd binaries in build/layer: $($PydFiles.FullName -join ', ')"
    exit 1
}

$SoChecks = @(Get-ChildItem -Recurse ".aws-sam\build" -Filter "*.so" | Select-Object -ExpandProperty Name) + @(Get-ChildItem -Recurse $StrandsPythonDir -Filter "*.so" | Select-Object -ExpandProperty Name)
$SampleSo = ($SoChecks | Select-Object -First 8) -join ', '
Write-Host "Verified Linux .so extensions in build/layer: $($SoChecks.Count) files (e.g. $SampleSo)"

$LayerBytes = (Get-ChildItem -Recurse $StrandsPythonDir -File | Measure-Object -Property Length -Sum).Sum
Write-Host ("Built size StrandsLayer (Strands + Gemini SDK): {0} MB (unzipped)" -f ([Math]::Round($LayerBytes / 1MB, 2)))

$BuildSubdirs = Get-ChildItem ".aws-sam\build" -Directory | Where-Object { $_.Name -in @("ExtractBedrockVisionFunction", "CategorizeAgentFunction", "ChatAgentFunction") }
foreach ($dir in $BuildSubdirs) {
    $bytes = (Get-ChildItem -Recurse $dir.FullName -File | Measure-Object -Property Length -Sum).Sum
    $mb = [Math]::Round($bytes / 1MB, 2)
    Write-Host ("Built size {0}: {1} MB (unzipped)" -f $dir.Name, $mb)
}
