<#
.SYNOPSIS
  BatchDrawIO 社内配布用ポータブルパッケージ作成スクリプト

.DESCRIPTION
  -Mode embed (第一推奨):
    公式 Windows Embeddable Python (署名済み python.exe) を同梱した ZIP を生成します。
    受け取った社内PCは ZIP 解凍 -> start_gui.bat ダブルクリックだけで利用できます。
  -Mode pyinstaller:
    PyInstaller を用いて .exe 化します (要 PyInstaller 導入環境)。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\build_dist.ps1 -Mode embed
#>
param(
    [ValidateSet("embed", "pyinstaller")]
    [string]$Mode = "embed",
    [string]$PythonVersion = "3.13.5",
    [string]$OutDir = "dist"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$OutRoot = Join-Path $RepoRoot $OutDir
New-Item -ItemType Directory -Force -Path $OutRoot | Out-Null

if ($Mode -eq "embed") {
    $PkgDir = Join-Path $OutRoot "BatchDrawIO_Portable"
    if (Test-Path $PkgDir) { Remove-Item -Recurse -Force $PkgDir }
    New-Item -ItemType Directory -Force -Path $PkgDir | Out-Null

    # Copy application files (only top-level public files under samples/)
    Copy-Item -Recurse -Force (Join-Path $RepoRoot "batchdrawio") (Join-Path $PkgDir "batchdrawio")
    $SamplesDst = Join-Path $PkgDir "samples"
    New-Item -ItemType Directory -Force -Path $SamplesDst | Out-Null
    Get-ChildItem -Path (Join-Path $RepoRoot "samples") -File | Copy-Item -Destination $SamplesDst -Force
    Copy-Item -Recurse -Force (Join-Path $RepoRoot "docs") (Join-Path $PkgDir "docs")
    Copy-Item -Force (Join-Path $RepoRoot "start_gui.bat") $PkgDir
    Copy-Item -Force (Join-Path $RepoRoot "README.md") $PkgDir
    Copy-Item -Force (Join-Path $RepoRoot "LICENSE") $PkgDir

    # Clean __pycache__
    Get-ChildItem -Path $PkgDir -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

    # Download official Windows embeddable package (amd64)
    $EmbedDir = Join-Path $PkgDir "python_embed"
    $EmbedZip = Join-Path $OutRoot "python-$PythonVersion-embed-amd64.zip"
    $Url = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"

    if (-not (Test-Path $EmbedZip)) {
        Write-Host "Downloading official Embeddable Python $PythonVersion ..."
        Invoke-WebRequest -Uri $Url -OutFile $EmbedZip
    }
    Expand-Archive -Path $EmbedZip -DestinationPath $EmbedDir -Force

    # Ensure current directory ("..") is included in python*._pth so `import batchdrawio` works
    $PthFile = Get-ChildItem -Path $EmbedDir -Filter "python*._pth" | Select-Object -First 1
    if ($PthFile) {
        $content = Get-Content $PthFile.FullName
        if ($content -notcontains "..") {
            Add-Content -Path $PthFile.FullName -Value ".."
        }
    }

    $ZipOut = Join-Path $OutRoot "BatchDrawIO_Portable_win64.zip"
    if (Test-Path $ZipOut) { Remove-Item -Force $ZipOut }
    Compress-Archive -Path $PkgDir -DestinationPath $ZipOut
    Write-Host "作成完了: $ZipOut"
}
elseif ($Mode -eq "pyinstaller") {
    Write-Host "PyInstaller --onedir ビルドを開始します..."
    $SamplesStage = Join-Path $OutRoot "_samples_stage"
    if (Test-Path $SamplesStage) { Remove-Item -Recurse -Force $SamplesStage }
    New-Item -ItemType Directory -Force -Path $SamplesStage | Out-Null
    Get-ChildItem -Path (Join-Path $RepoRoot "samples") -File | Copy-Item -Destination $SamplesStage -Force

    Push-Location $RepoRoot
    try {
        python -m PyInstaller `
            --noconfirm `
            --onedir `
            --name BatchDrawIO `
            --add-data "batchdrawio\gui\static;batchdrawio\gui\static" `
            --add-data "$SamplesStage;samples" `
            --add-data "docs;docs" `
            batchdrawio\__main__.py
        Copy-Item -Force (Join-Path $RepoRoot "LICENSE") (Join-Path $OutRoot "BatchDrawIO")
        Write-Host "ビルド完了: $(Join-Path $RepoRoot 'dist\BatchDrawIO')"
    } finally {
        Pop-Location
        if (Test-Path $SamplesStage) { Remove-Item -Recurse -Force $SamplesStage }
    }
}
