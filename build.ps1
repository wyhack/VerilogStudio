param([string]$Destination = 'dist', [switch]$SingleFile)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONPATH = "$PSScriptRoot\.deps;$PSScriptRoot"
$env:PYTHONUTF8 = '1'
$env:VERILOG_STUDIO_BUILD = if ($SingleFile) { 'single' } else { 'directory' }
$env:PYINSTALLER_CONFIG_DIR = "$PSScriptRoot\build\pyinstaller-cache"
python tools/prepare_editor.py --verify
if ($LASTEXITCODE) { throw 'Run tools/prepare_editor.py to restore the pinned editor dependencies.' }
node web/build.mjs
if ($LASTEXITCODE) { throw 'Failed to build embedded editor.' }
python tools/native_build.py
if ($LASTEXITCODE) { throw 'Native build failed.' }
python -c "from studio.ui.theme import icon; from PyQt5.QtWidgets import QApplication; app=QApplication(['icon','-platform','offscreen']); pix=icon('logo', size=256).pixmap(256,256); assert pix.save('assets/studio.ico','ICO')"
if ($LASTEXITCODE) { throw 'Failed to generate window icon.' }
python -m PyInstaller --noconfirm --log-level WARN --distpath $Destination VerilogStudio.spec
if ($LASTEXITCODE) { throw 'PyInstaller failed.' }
if ($SingleFile) {
    $exe = Join-Path $Destination 'VerilogStudio.exe'
    python tools/audit_native.py $exe
} else {
    $exe = Join-Path $Destination 'VerilogStudio\VerilogStudio.exe'
    python tools/audit_native.py $exe --directory
}
if ($LASTEXITCODE) { throw 'Executable payload audit failed.' }
Get-Item -LiteralPath $exe | Format-List FullName,Length,LastWriteTime
Get-FileHash -LiteralPath $exe | Format-List Hash
