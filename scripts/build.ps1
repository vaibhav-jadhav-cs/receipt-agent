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

$SamCacheDir = Join-Path $RootDir ".aws-sam\cache"
if (Test-Path $SamCacheDir) {
    Remove-Item -Recurse -Force $SamCacheDir
}
Write-Host "Running sam build (--no-cached)..."
& $SamExe build --no-cached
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

$BuildSubdirs = Get-ChildItem ".aws-sam\build" -Directory | Where-Object { $_.Name -in @("ExtractBedrockVisionFunction", "CategorizeAgentFunction", "ChatAgentFunction", "BatchesApiFunction", "TelegramWebhookFunction") }
foreach ($dir in $BuildSubdirs) {
    $bytes = (Get-ChildItem -Recurse $dir.FullName -File | Measure-Object -Property Length -Sum).Sum
    $mb = [Math]::Round($bytes / 1MB, 2)
    Write-Host ("Built size {0}: {1} MB (unzipped)" -f $dir.Name, $mb)
}

Write-Host "Running clean-environment handler import smoke check on .aws-sam/build..."
$SmokeScript = @'
import importlib, pathlib, sys
# Preload only AWS Lambda runtime-provided packages before stripping .venv site-packages
for _rt in (
    "boto3", "boto3.dynamodb", "boto3.dynamodb.conditions",
    "botocore", "botocore.config", "botocore.exceptions",
    "dateutil", "dateutil.parser", "urllib3", "jmespath", "s3transfer",
):
    try:
        importlib.import_module(_rt)
    except Exception:
        pass
sys.path = [p for p in sys.path if "site-packages" not in p.lower() and ".venv" not in p.lower()]
build_root = pathlib.Path(".aws-sam/build")
built_common = build_root / "CommonLayer" / "python"
common_py = str((built_common if built_common.exists() else pathlib.Path("backend/layers/common/python")).resolve())
strands_py = str(pathlib.Path("backend/layers/strands/python").resolve())
strands_fns = {
    "ChatAgentFunction", "VoiceEditFunction", "MonthlySummaryFunction",
    "MonthlySummaryApiFunction", "ExtractBedrockVisionFunction", "CategorizeAgentFunction",
    "EnrichFunction", "RecordPricesFunction",
}
base_sys_path = list(sys.path)
baseline_mods = set(sys.modules.keys())
failed = []
for d in sorted(build_root.iterdir()):
    if not d.is_dir() or d.name.endswith("Layer") or not (d / "app.py").exists():
        continue
    for k in list(sys.modules.keys()):
        if k not in baseline_mods:
            sys.modules.pop(k, None)
    layers = [common_py] + ([strands_py] if d.name in strands_fns else [])
    sys.path = [str(d.resolve())] + layers + base_sys_path
    try:
        importlib.import_module("app")
    except ImportError as exc:
        msg = str(exc)
        # On Windows, Linux x86_64 manylinux .so extensions (e.g. PIL._imaging, pydantic_core._pydantic_core, rpds.rpds) cannot dlopen
        if any(tok in msg for tok in ("_imaging", "_pydantic_core", "_cffi_backend", "rpds.rpds", "DLL load failed")):
            continue
        failed.append(f"{d.name}: {type(exc).__name__}: {exc}")
    except Exception as exc:
        failed.append(f"{d.name}: {type(exc).__name__}: {exc}")
if failed:
    print("Build import smoke check FAILED:")
    for item in failed:
        print("  -", item)
    sys.exit(1)
print("Build import smoke check passed for all built functions.")

# Functional smoke test on built ExportFunction & JobsWorkerFunction artifacts
for fn_name in ("ExportFunction", "JobsWorkerFunction"):
    fn_dir = build_root / fn_name
    if fn_dir.exists():
        for k in list(sys.modules.keys()):
            if k not in baseline_mods:
                sys.modules.pop(k, None)
        sys.path = [str(fn_dir.resolve()), common_py] + base_sys_path
        from export_workbook import build_xlsx_bytes
        from pack_builder import render_summary_pdf_bytes
        from tally_xml import build_tally_purchase_vouchers_xml
        sample = [{"expenseId": "s1", "vendorName": "Smoke Vendor", "invoiceDate": "2026-12-01", "total": "118.00", "tax": "18.00", "subtotal": "100.00", "status": "CONFIRMED"}]
        xb = build_xlsx_bytes(sample, from_date="2026-12-01", to_date="2026-12-31", status_filter="CONFIRMED")
        assert len(xb) > 1000
        tx = build_tally_purchase_vouchers_xml(sample)
        assert b"<ENVELOPE>" in tx
        if fn_name == "JobsWorkerFunction":
            assert (fn_dir / "reportlab").is_dir(), "Missing reportlab in JobsWorkerFunction"
            assert any((fn_dir / "PIL").glob("_imaging*.so")), "Missing Linux PIL _imaging*.so in JobsWorkerFunction"
print("Built ExportFunction & JobsWorkerFunction functional smoke check passed.")
'@
$SmokeScript | & $PythonExe -
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
