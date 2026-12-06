# 輔導紀錄本機編輯器：一鍵安裝（互動式，每一步都先說明、你同意才做）
# 用法：在本資料夾開 PowerShell，執行
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
# 只補裝缺少的項目；學校電腦若有統一管理政策而被擋，請洽資訊組，不要嘗試繞過。
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$wd = if ($env:WHISPER_DIR) { $env:WHISPER_DIR } else { Join-Path $env:USERPROFILE 'whisper' }
$model = if ($env:COUNSEL_MODEL) { $env:COUNSEL_MODEL } else { 'gemma4:e4b' }
$hasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)

function Ask($what, $from, $size) {
  Write-Host ""
  Write-Host "要安裝：$what" -ForegroundColor Cyan
  Write-Host "  來源：$from"
  Write-Host "  大小：約 $size"
  $a = (Read-Host "  要安裝嗎？輸入 Y 安裝，直接按 Enter 跳過").Trim().ToUpper()
  return $a -eq 'Y'
}
function Get-Py {
  foreach ($c in @((Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'), (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'), 'python')) {
    $v = & $c -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($v -and [version]$v -ge [version]'3.9') { return $c }
  }
  return $null
}
function Get-Ollama {
  $c = Get-Command ollama -ErrorAction SilentlyContinue; if ($c) { return $c.Source }
  foreach ($p in @((Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'), (Join-Path $env:ProgramFiles 'Ollama\ollama.exe'))) { if (Test-Path $p) { return $p } }
  return $null
}
function Download($url, $out) {
  & curl.exe -L --ssl-revoke-best-effort --fail -o $out $url
  return $LASTEXITCODE -eq 0
}

Write-Host "=== 輔導紀錄本機編輯器 安裝 ===" -ForegroundColor Green
Write-Host "安裝時需要連網下載約 8 GB，裝好後約佔 12 GB，建議硬碟至少預留 15 GB（加裝 ffmpeg 約另需 150 MB）。"
if ($here -match 'OneDrive|Google Drive|GoogleDrive|Dropbox|iCloud|\\Desktop|\\Documents|桌面|文件') {
  Write-Host "[注意] 程式資料夾在 $here，這裡常被雲端同步或備份。建議先把整個資料夾搬到 C:\counsel-editor 再安裝。" -ForegroundColor Yellow
  if ((Read-Host "仍要在這裡安裝嗎？輸入 Y 繼續").Trim().ToUpper() -ne 'Y') { exit 1 }
}
if (-not $hasWinget) { Write-Host "[注意] 這台電腦沒有 winget，Python 與 Ollama 需要手動從官網下載安裝（下面會給網址）。" -ForegroundColor Yellow }

# 1. Python 與簡轉繁工具
$py = Get-Py
if ($py) { Write-Host "[OK] Python 已安裝（$py）" -ForegroundColor Green }
elseif ($hasWinget -and (Ask 'Python 3.12（執行編輯器的程式語言）' 'winget（Microsoft 官方套件管理）／python.org' '30 MB')) {
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements
  $py = Get-Py
} else { Write-Host "請從 https://www.python.org/downloads/windows/ 安裝 Python 3.12，安裝時勾選「Add python.exe to PATH」。" }
if ($py) {
  $cc = & $py -c "import opencc;print('ok')" 2>$null
  if ($cc -eq 'ok') { Write-Host "[OK] 簡轉繁工具 OpenCC" -ForegroundColor Green }
  elseif (Ask '簡轉繁工具 OpenCC（語音轉寫結果轉成台灣繁體）' 'pypi.org（Python 官方套件庫）' '1 MB') { & $py -m pip install opencc-python-reimplemented }
}

# 2. Ollama 與 AI 模型
$ol = Get-Ollama
if ($ol) { Write-Host "[OK] Ollama 已安裝（$ol）" -ForegroundColor Green }
elseif ($hasWinget -and (Ask 'Ollama（在這台電腦執行 AI 模型）' 'winget／ollama.com' '1 GB')) {
  winget install -e --id Ollama.Ollama --accept-package-agreements
  $ol = Get-Ollama
} else { Write-Host "請從 https://ollama.com/download 安裝 Ollama。" }
if ($ol) {
  $running = $true; try { Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 | Out-Null } catch { $running = $false }
  if (-not $running) { Start-Process -WindowStyle Minimized $ol 'serve'; Start-Sleep 5 }
  $tags = $null; try { $tags = Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 5 } catch {}
  if ($tags -and ($tags.models.name -contains $model)) { Write-Host "[OK] AI 模型 $model 已下載" -ForegroundColor Green }
  elseif (Ask "AI 模型 $model（Google Gemma 4，Apache 2.0 授權）" 'ollama.com' '6.6 GB') { & $ol pull $model }
}

# 3. Whisper（選用：錄音轉逐字稿）
$cli = $null; $wm = $null
if (Test-Path -LiteralPath $wd -PathType Container) {
  $cli = Get-ChildItem -LiteralPath $wd -Recurse -Filter 'whisper-cli.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
  $wm = Get-ChildItem -LiteralPath $wd -Filter 'ggml-*.bin' -ErrorAction SilentlyContinue | Select-Object -First 1
}
if ($cli -and $wm) { Write-Host "[OK] Whisper 語音轉寫" -ForegroundColor Green }
else {
  $gpu = [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue)
  $zip = if ($gpu) { 'whisper-bin-win-cuda-12.4.0-x64.zip' } else { 'whisper-bin-x64.zip' }
  $zsize = if ($gpu) { '735 MB（偵測到 NVIDIA 顯示卡，用 CUDA 版）' } else { '9 MB（沒有 NVIDIA 顯示卡，用 CPU 版，轉寫較慢）' }
  if (Ask '（選用）Whisper 語音轉寫：錄音轉逐字稿。只用文字紀錄可以跳過' 'github.com/ggml-org/whisper.cpp 與 huggingface.co' "$zsize ＋ 模型 570 MB") {
    New-Item -ItemType Directory -Force $wd | Out-Null
    if (-not $cli) {
      $zp = Join-Path $wd 'whisper.zip'
      if (Download "https://github.com/ggml-org/whisper.cpp/releases/download/b5907/$zip" $zp) { Expand-Archive -Force $zp $wd; Remove-Item -LiteralPath $zp }
      else { Write-Host "下載 Whisper 程式失敗，請稍後再試或洽資訊組。" -ForegroundColor Red }
    }
    if (-not $wm) {
      if (-not (Download 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin' (Join-Path $wd 'ggml-large-v3-turbo-q5_0.bin'))) { Write-Host "下載 Whisper 模型失敗。" -ForegroundColor Red }
    }
  }
}

# 4. ffmpeg（選用：長錄音轉檔）
if (Get-Command ffmpeg -ErrorAction SilentlyContinue) { Write-Host "[OK] ffmpeg" -ForegroundColor Green }
elseif ($hasWinget -and (Ask '（選用）ffmpeg：長錄音（30 分鐘以上）轉檔用，不裝也能轉短錄音' 'winget（Gyan.FFmpeg）' '150 MB')) {
  winget install -e --id Gyan.FFmpeg --accept-package-agreements
  Write-Host "ffmpeg 裝好後，請關掉這個視窗、重新開啟，編輯器才找得到它。"
}

Write-Host "`n=== 安裝結束，執行環境檢查 ===`n"
& powershell -ExecutionPolicy Bypass -File (Join-Path $here 'check.ps1')
Write-Host "`n下一步：雙擊 start.bat，在瀏覽器建立管理者帳號（密碼請自己保管，不要告訴任何 AI 助手）。"
