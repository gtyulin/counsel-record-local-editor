# 給 AI 安裝助手的指引（Claude Code、Codex 等）

你正在協助一位學校輔導老師（或資訊組老師），在一台 Windows 電腦上安裝「輔導紀錄本機編輯器」。這台電腦之後會處理學生的輔導紀錄，所以請照下面的規則做。

## 你的任務

把這台電腦裝到 `check.ps1` 全部通過，並讓老師自己完成第一次登入。完成標準：

1. `powershell -ExecutionPolicy Bypass -File .\check.ps1` 沒有任何「[缺]」項目（「[注意]」「[選用]」可以接受：沒有 NVIDIA 顯示卡、老師不用錄音功能而沒裝 Whisper／ffmpeg）。
2. 雙擊 `start.bat` 後，瀏覽器開啟 `http://127.0.0.1:8765/`，出現「第一次使用：建立管理者」畫面。
3. 老師用「示範」按鈕跑過一次三個模組。

## 規則（一定要遵守）

- **不要讀、不要複製、不要上傳 `data\` 資料夾裡的任何東西**。那裡是輔導紀錄與帳號資料。安裝與測試只用示範按鈕（虛構資料）。
- **管理者帳號與密碼由老師自己在瀏覽器裡建立**。你不要代設、不要問密碼、不要寫進任何檔案。
- 需要系統管理員權限的安裝（例如 Python、Ollama），先告訴老師要裝什麼、從哪裡下載、大約多大，取得同意再做。學校電腦可能有統一管理的政策；被擋時請老師洽資訊組，不要嘗試繞過。
- 程式資料夾不要放在 OneDrive、Google 雲端硬碟、Dropbox 等同步資料夾，也不要放在「文件」「桌面」（這兩個常被 OneDrive 備份）。建議 `C:\counsel-editor`。也請老師向資訊組確認這顆磁碟沒有還原卡／還原磁區。
- 這是單機工具，只接受 127.0.0.1 連線。不要設定成讓其他電腦連進來，也不要改防火牆。
- 刪除任何檔案前先問老師。

## 安裝步驟

老師可以自己執行 `install.ps1`（互動式一鍵安裝）。你協助時，先執行 `check.ps1`，只補做缺少的項目。

### 1. Python 3.9 以上

- 從 https://www.python.org/downloads/windows/ 安裝；或 `winget install Python.Python.3.12`。
- 安裝時勾選「Add python.exe to PATH」。
- 注意：Windows 內建的 `python` 捷徑可能只會打開 Microsoft Store，那不算安裝。

### 2. 簡轉繁工具
```
python -m pip install opencc-python-reimplemented
```

### 3. Ollama 與 AI 模型

- 從 https://ollama.com/download 安裝；或 `winget install Ollama.Ollama`。
- 下載模型（約 6.6 GB）：
```
ollama pull gemma4:e4b
```

### 4. Whisper 語音轉寫（老師不需要錄音功能可略過）
放在 `%USERPROFILE%\whisper\`：

- 程式（擇一，下載後解壓縮到該資料夾）：
  - 有 NVIDIA 顯示卡：https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-win-cuda-12.4.0-x64.zip （約 735 MB，內含 CUDA 執行檔）
  - 沒有 NVIDIA 顯示卡：https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip （約 9 MB）
- 模型（約 570 MB，與程式放在同一個資料夾的第一層）：https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin

PowerShell 下載範例：
```
$d="$env:USERPROFILE\whisper"; New-Item -ItemType Directory -Force $d | Out-Null; Set-Location $d
curl.exe -L --ssl-revoke-best-effort -o whisper.zip https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-win-cuda-12.4.0-x64.zip
Expand-Archive -Force whisper.zip .
curl.exe -L --ssl-revoke-best-effort -o ggml-large-v3-turbo-q5_0.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin
```

- 程式會自動在 `%USERPROFILE%\whisper\` 底下找 `whisper-cli.exe`（子資料夾也會找）和 `ggml-*.bin`；要放別處，設環境變數 `WHISPER_DIR`。

### 4b. ffmpeg（選用：30 分鐘以上的長錄音）

- 沒有 ffmpeg 時，錄音在瀏覽器裡轉檔，長錄音可能讓瀏覽器記憶體不夠。
- `winget install Gyan.FFmpeg`（約 150 MB），或把 `ffmpeg.exe` 放進 `%USERPROFILE%\whisper\`。裝好後要重新開啟 `start.bat`。

### 5. 程式資料夾
把本 repo 的檔案放到 `C:\counsel-editor`（或老師指定的非同步位置）。需要的檔案：

- `server.py`、`index.html`、`start.bat`、`check.ps1`、`install.ps1`、`cleanup_downloads.ps1`
- `demo\` 資料夾

### 6. 驗收

1. 重新執行 `check.ps1`。
2. 請老師雙擊 `start.bat`，建立管理者帳號。
3. 請老師用三個模組的示範按鈕各跑一次：
   - ① 用示範錄音試試 → AI 猜說話者 → 下一步：去識別化；
   - ② 載入示範 → 請 AI 整理事實；
   - ③ SOAP 檢視。
4. 開機後第一次用 AI 要等 1～2 分鐘載入模型，這是正常的。
5. 提醒老師：這台輔導專用電腦建議開啟 BitLocker；外接碟用 BitLocker To Go 加密；離開前按「登出」，並用 `cleanup_downloads.ps1` 清理「下載」資料夾。
6. **安裝與示範測試完成後，建議在這台輔導專用電腦上登出或移除雲端 AI 助手（日常使用不需要它）。**

## 常見問題

- **AI 很慢、或 Ollama 用不到顯示卡**：Ollama 必須在「已登入的桌面」裡啟動。從 SSH 或遠端工作階段啟動，可能出現 `CUDA ... initialization failed`，只能用 CPU。請老師在桌面雙擊 `start.bat`（它會自動啟動 Ollama），或從開始選單開啟 Ollama。
- **PowerShell 不准執行腳本**：用 `powershell -ExecutionPolicy Bypass -File .\check.ps1`，不要改系統的執行原則。
- **curl 出現 CRYPT_E_REVOCATION_OFFLINE**：加上 `--ssl-revoke-best-effort`（學校網路常擋憑證撤銷檢查）。
- **防毒軟體擋下腳本或程式**：請老師洽資訊組把程式資料夾加入例外，不要停用防毒。
- **錄音轉檔失敗**：沒有 ffmpeg 時錄音是在瀏覽器裡轉換的，請用新版 Edge 或 Chrome；長錄音請裝 ffmpeg；仍失敗就把錄音另存成 mp3 或 wav、分段再試。
- **老師想讓輔導室其他電腦連進來**：本工具不支援。網頁沒有加密，在區網傳輸密碼與學生個資不安全；請在要用的那台電腦另外安裝。
