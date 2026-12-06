# 輔導紀錄本機編輯器：環境檢查（只讀取，不安裝、不修改任何東西）
# 用法：在本資料夾開 PowerShell，執行
#   powershell -ExecutionPolicy Bypass -File .\check.ps1
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$script:bad = 0
function OK($m)   { Write-Host "[OK] $m" -ForegroundColor Green }
function BAD($m)  { Write-Host "[缺] $m" -ForegroundColor Red; $script:bad++ }
function WARN($m) { Write-Host "[注意] $m" -ForegroundColor Yellow }

Write-Host "=== 輔導紀錄本機編輯器 環境檢查 ===`n"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# 1. 程式檔
foreach ($f in 'server.py','index.html','start.bat') { if (-not (Test-Path (Join-Path $here $f))) { BAD "找不到 $f，請在程式資料夾裡執行本檢查" } }
if ($here -match 'OneDrive|Google Drive|GoogleDrive|Dropbox|iCloud') { BAD "程式資料夾在雲端同步資料夾裡（$here），紀錄會被同步上雲，請搬到例如 C:\counsel-editor" }
else { OK "程式資料夾：$here" }

# 2. Python
$py = Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'
if (-not (Test-Path $py)) { $py = 'python' }
$ver = & $py -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
if ($ver -and [version]$ver -ge [version]'3.9') {
  OK "Python $ver（$py）"
  $cc = & $py -c "import opencc;print('ok')" 2>$null
  if ($cc -eq 'ok') { OK "簡轉繁工具 OpenCC" } else { BAD "沒有 OpenCC：執行 $py -m pip install opencc-python-reimplemented" }
} else { BAD "沒有可用的 Python 3.9 以上版本（注意：Windows 內建的 python 捷徑會打開市集，不算安裝）" }

# 3. Ollama 與模型
$model = if ($env:COUNSEL_MODEL) { $env:COUNSEL_MODEL } else { 'gemma4:e4b' }
$ol = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
if ((Test-Path $ol) -or (Get-Command ollama)) { OK "Ollama 已安裝" } else { BAD "沒有 Ollama：從 ollama.com 下載安裝，或 winget install Ollama.Ollama" }
try {
  $tags = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 -ErrorAction Stop
  OK "Ollama 正在執行"
  if ($tags.models.name -contains $model) { OK "AI 模型 $model 已下載" } else { BAD "還沒下載模型：執行 ollama pull $model（約 6.6 GB）" }
} catch { WARN "Ollama 沒有在執行，無法確認模型是否已下載（start.bat 會自動啟動它；也可以先從開始選單開啟 Ollama 再檢查一次）" }

# 4. 顯示卡
$smi = Get-Command nvidia-smi
if ($smi) {
  $g = (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits) -split "`n" | Select-Object -First 1
  $p = $g -split ',\s*'
  $vram = [math]::Round([int]$p[1] / 1024, 1)
  if ($vram -ge 8) { OK "顯示卡 $($p[0])，VRAM $vram GB，驅動 $($p[2])" }
  elseif ($vram -ge 6) { WARN "顯示卡 $($p[0])，VRAM $vram GB（可用，但語音轉寫和 AI 同時用會接近上限），驅動 $($p[2])" }
  else { WARN "顯示卡 $($p[0]) 的 VRAM 只有 $vram GB，AI 會部分改用 CPU，速度較慢" }
} else { WARN "找不到 NVIDIA 顯示卡（或驅動）：系統仍可使用，但 AI 與語音轉寫會改用 CPU，慢很多" }

# 5. Whisper
$wd = if ($env:WHISPER_DIR) { $env:WHISPER_DIR } else { Join-Path $env:USERPROFILE 'whisper' }
$cli = $null; $wm = $null
if (Test-Path -LiteralPath $wd -PathType Container) {
  $cli = Get-ChildItem -LiteralPath $wd -Recurse -Filter 'whisper-cli.exe' | Select-Object -First 1
  $wm = Get-ChildItem -LiteralPath $wd -Filter 'ggml-*.bin' | Select-Object -First 1
}
if ($cli -and $wm) { OK "Whisper 語音轉寫：$($cli.FullName)；模型 $($wm.Name)" }
elseif (-not $cli) { BAD "沒有 Whisper 程式：把 whisper.cpp 的 Windows 版解壓縮到 $wd（不用錄音功能可略過）" }
else { BAD "沒有 Whisper 模型檔：把 ggml-large-v3-turbo-q5_0.bin 放進 $wd（不用錄音功能可略過）" }

# 6. 埠與硬碟
$used = $false; try { Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/status' -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop | Out-Null; $used = $true } catch {}
if ($used) { WARN "編輯器已經在執行（瀏覽器開 http://127.0.0.1:8765/ 就能用；不要再雙擊 start.bat）" } else { OK "8765 埠可用" }
$drv = (Get-Item $here).PSDrive
if ($drv -and $drv.Free) { $free = [math]::Round($drv.Free / 1GB, 1); if ($free -ge 15) { OK "硬碟 $($drv.Name): 剩餘 $free GB" } else { WARN "硬碟 $($drv.Name): 只剩 $free GB（模型約需 8 GB，建議保留 15 GB）" } }

Write-Host ""
if ($script:bad -eq 0) { Write-Host "檢查完成：沒有缺少的項目。雙擊 start.bat 開始使用。" -ForegroundColor Green }
else { Write-Host "檢查完成：有 $($script:bad) 個項目要處理（標 [缺] 的）。" -ForegroundColor Red }
exit $script:bad
