# 輔導紀錄本機編輯器：清理「下載」資料夾裡本編輯器存出的檔案
# 只會找本編輯器固定檔名的檔案，列出來給你看，你確認後才處理；其他檔案一律不碰。
# 用法：在本資料夾開 PowerShell，執行
#   powershell -ExecutionPolicy Bypass -File .\cleanup_downloads.ps1
#   （要清別的資料夾，例如外接碟：加上 -Folder E:\輔導）
param([string]$Folder = '')
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$dl = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -ErrorAction SilentlyContinue).'{374DE290-123F-4565-9164-39C4925E467B}'
if ($dl) { $dl = [Environment]::ExpandEnvironmentVariables($dl) } else { $dl = Join-Path $env:USERPROFILE 'Downloads' }
if ($Folder) { $dl = $Folder }
if (-not (Test-Path -LiteralPath $dl -PathType Container)) { Write-Host "找不到「下載」資料夾：$dl"; exit 1 }
$patterns = '輔導草稿_*', '*_輔導紀錄.txt', '*_SOAP.txt', '*_逐字稿.txt', '*_去識別化.txt', '*.deid-map.json', '*.counsel.json'
$files = foreach ($p in $patterns) { Get-ChildItem -LiteralPath $dl -File -Filter $p -ErrorAction SilentlyContinue }
$files = $files | Sort-Object FullName -Unique
Write-Host "=== 檢查「下載」資料夾：$dl ===`n"
if (-not $files) { Write-Host "沒有找到本編輯器存出的檔案。" -ForegroundColor Green; exit 0 }
$i = 0
foreach ($f in $files) { $i++; Write-Host ("{0,3}. {1}   （{2:yyyy-MM-dd HH:mm}，{3:N0} KB）" -f $i, $f.Name, $f.LastWriteTime, [math]::Ceiling($f.Length / 1KB)) }
Write-Host "`n共 $($files.Count) 個檔案。請先確認需要保留的已經存到你的外接碟。"
Write-Host "  輸入 Y：永久刪除（建議，個資不留在這台電腦）"
Write-Host "  輸入 R：移到資源回收筒（之後記得清空資源回收筒）"
Write-Host "  直接按 Enter：不處理"
$ans = (Read-Host "你的選擇").Trim().ToUpper()
if ($ans -eq 'Y') {
  foreach ($f in $files) { Remove-Item -LiteralPath $f.FullName -Force; Write-Host "已刪除：$($f.Name)" }
} elseif ($ans -eq 'R') {
  Add-Type -AssemblyName Microsoft.VisualBasic
  foreach ($f in $files) { [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($f.FullName, 'OnlyErrorDialogs', 'SendToRecycleBin'); Write-Host "已移到資源回收筒：$($f.Name)" }
} else { Write-Host "沒有處理任何檔案。" }
