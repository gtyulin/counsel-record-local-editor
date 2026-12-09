"""輔導紀錄本機編輯器：小型伺服器（只用 Python 內建模組；簡轉繁可選用 opencc 套件）。

- 提供 index.html；AI 請求轉給同一台電腦上的 Ollama（127.0.0.1:11434），不連外
- 錄音轉逐字稿：呼叫同一台電腦上的 whisper.cpp（whisper-cli.exe），不連外
- 帳號密碼：第一次開啟時建立管理者；管理者再替其他老師開帳號
- 紀錄存在本資料夾的 data/，依帳號分開；每人只看得到自己的紀錄
- 這是「本機草稿處理工具」：只接受這台電腦自己連線（127.0.0.1）；草稿超過保留天數自動清除
"""
import argparse
import glob
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
TMP = os.path.join(DATA, "tmp")
USERS_FILE = os.path.join(DATA, "users.json")
OLLAMA = "http://127.0.0.1:11434/api/chat"
MODEL = os.environ.get("COUNSEL_MODEL", "gemma4:e4b")
WHISPER_DIR = os.environ.get("WHISPER_DIR", os.path.join(os.path.expanduser("~"), "whisper"))


def find_first(patterns):
    for p in patterns:
        hits = glob.glob(p, recursive=True)
        if hits:
            return hits[0]
    return None


WHISPER_CLI = find_first([os.path.join(WHISPER_DIR, "**", "whisper-cli.exe"), os.path.join(WHISPER_DIR, "**", "whisper-cli")])
WHISPER_MODEL = find_first([os.path.join(WHISPER_DIR, "ggml-*.bin")])
WHISPER_PROMPT = os.environ.get("WHISPER_PROMPT", "").strip()
FFMPEG_BIN = (shutil.which("ffmpeg") or find_first([os.path.join(WHISPER_DIR, "ffmpeg.exe"), os.path.join(WHISPER_DIR, "**", "ffmpeg.exe"),
                                                    os.path.join(HERE, "ffmpeg.exe")]))
try:
    import opencc  # pip install opencc-python-reimplemented
    S2T = opencc.OpenCC("s2twp")
except Exception:
    S2T = None
JOBS = {}                       # job_id -> {"user","state","progress","result","error","t_done"}
IDLE_SECONDS = int(os.environ.get("COUNSEL_IDLE_SECONDS", 30 * 60))   # 30 分鐘沒動作就自動登出（公用電腦）
JOB_KEEP_SECONDS = 10 * 60      # 做完的工作 10 分鐘沒人領就從記憶體移除
MAX_JSON = 20 * 1024 * 1024     # 一般請求上限 20 MB
MAX_AUDIO = 600 * 1024 * 1024   # 錄音上限 600 MB
LOCK = threading.Lock()
GPU_LOCK = threading.Lock()     # 顯示卡一次只做一件事（Whisper 與文字 AI 輪流），避免 6 GB 顯卡記憶體不夠
SESSIONS = {}                   # sid -> {"name":..., "t": last_seen}
FAILS = {}                      # name -> [count, first_fail_time]
CONFIG_FILE = os.path.join(DATA, "config.json")
DEFAULT_RETAIN_DAYS = 7

REWRITE_SYS = (
    "你是輔導紀錄的文字修改助手。只根據老師的修改意見，改寫「指定段落」。規則：\n"
    "1. 只輸出改寫後的段落文字，不要加說明、引號或標題。\n"
    "2. 只做意見要求的修改，意見沒提到的字盡量保留原樣。\n"
    "3. 不得新增原段落與前後文沒有的事實、人名、日期、處置。\n"
    "4. 意見要求補充、但原文沒有相關資訊時，寫成［待老師補充：要補什麼］，不要自己編。\n"
    "5. 使用台灣繁體中文。"
)
SOAP_SYS = (
    "你是輔導紀錄分類助手。下面是一份輔導紀錄，已逐句編號。請為每一句標一個類別：\n"
    "S＝學生（或家長等當事人）的主觀陳述：自述的感受、想法、經驗；學生轉述別人做了什麼，也屬 S。\n"
    "O＝輔導老師親自觀察到或可查證的客觀事實：晤談中的行為表現、外觀、出缺席、文件紀錄。\n"
    "A＝輔導老師的評估、推論、判斷。\n"
    "P＝後續計畫、處置、約定、轉介。\n"
    "X＝無法歸類（寒暄、行政事項）。\n"
    "只做分類，不改寫任何句子。輸出 JSON：{\"labels\": [\"S\", ...]}，陣列長度必須等於句數，順序與編號相同。"
)
SOAP_SCHEMA = {
    "type": "object",
    "properties": {"labels": {"type": "array", "items": {"type": "string", "enum": ["S", "O", "A", "P", "X"]}}},
    "required": ["labels"],
}


# ---------- 帳號 ----------
def load_users():
    if not os.path.exists(USERS_FILE):
        return {}
    with open(USERS_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_users(u):
    os.makedirs(DATA, exist_ok=True)
    tmp = USERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(u, f, ensure_ascii=False, indent=1)
    os.replace(tmp, USERS_FILE)


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return salt, h


def check_pw(user, pw):
    _, h = hash_pw(pw, user["salt"])
    return hmac.compare_digest(h, user["hash"])


def valid_name(n):
    return isinstance(n, str) and 1 <= len(n.strip()) <= 30


def valid_pw(p):
    return isinstance(p, str) and len(p) >= 8


def user_dir(name):
    d = os.path.join(DATA, "u_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:16])
    os.makedirs(d, exist_ok=True)
    return d


# ---------- 草稿保留天數與自動清除 ----------
def load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            c = json.load(f)
    except (OSError, ValueError):
        c = {}
    d = c.get("retain_days", DEFAULT_RETAIN_DAYS)
    c["retain_days"] = d if isinstance(d, int) and 1 <= d <= 30 else DEFAULT_RETAIN_DAYS
    if not isinstance(c.get("since"), (int, float)):
        # 第一次啟用「自動清除」（新安裝或從舊版升級）：從今天起算，舊版留下的草稿也有完整的保留天數
        c["since"] = time.time()
        save_config(c)
    return c


def save_config(c):
    os.makedirs(DATA, exist_ok=True)
    with open(CONFIG_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)
    os.replace(CONFIG_FILE + ".tmp", CONFIG_FILE)


def purge_expired():
    """這台電腦只放草稿：最後修改超過保留天數的草稿、丟進 trash 超過保留天數的檔案，都從這台電腦清除。"""
    c = load_config()
    limit, since = c["retain_days"] * 86400, c["since"]
    now, n = time.time(), 0
    for d in glob.glob(os.path.join(DATA, "u_*")):
        for fp in glob.glob(os.path.join(d, "*.json")):
            try:
                with open(fp, encoding="utf-8") as f:
                    upd = json.load(f).get("updated", 0)
            except (OSError, ValueError):
                upd = os.path.getmtime(fp)
            if now - max(upd or os.path.getmtime(fp), since) > limit:
                os.remove(fp); n += 1
        for fp in glob.glob(os.path.join(d, "trash", "*.json")):
            if now - max(os.path.getmtime(fp), since) > limit:   # 丟進 trash 時會把修改時間設成丟的那一刻
                os.remove(fp); n += 1
    return n


def housekeeping():
    while True:
        try:
            purge_expired()
            now = time.time()
            with LOCK:
                for k in [k for k, j in JOBS.items() if j.get("t_done") and now - j["t_done"] > JOB_KEEP_SECONDS]:
                    JOBS.pop(k, None)
                for k in [k for k, s in SESSIONS.items() if now - s["t"] > IDLE_SECONDS]:
                    SESSIONS.pop(k, None)
        except Exception:
            pass
        time.sleep(600)


def kick_sessions(name, keep=None):
    with LOCK:
        for sid in [k for k, v in SESSIONS.items() if v["name"] == name and k != keep]:
            SESSIONS.pop(sid, None)


# ---------- AI ----------
def ask_ollama(messages, fmt=None, think=True):
    body = {"model": MODEL, "messages": messages, "stream": False, "think": think,
            "options": {"temperature": 0, "num_ctx": 8192}}
    if fmt is not None:
        body["format"] = fmt
    payload = json.dumps(body).encode("utf-8")
    for attempt in range(3):   # 模型剛載入或顯卡記憶體剛被 Whisper 釋放時，偶爾會失敗一次，自動重試
        try:
            req = urllib.request.Request(OLLAMA, data=payload, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=600) as r:
                data = json.loads(r.read().decode("utf-8"))
            return data["message"]["content"].strip()
        except urllib.error.HTTPError:
            if attempt == 2:
                raise
            time.sleep(5)


def do_rewrite(p):
    user = ("前後文（僅供理解，不要改）：\n" + p.get("context", "") +
            "\n\n指定段落：\n" + p["quote"] + "\n\n老師的修改意見：\n" + p["note"])
    return {"text": ask_ollama([{"role": "system", "content": REWRITE_SYS}, {"role": "user", "content": user}])}


def unload_ollama():
    """Whisper 要用顯示卡前，先請 Ollama 把文字模型移出顯示卡記憶體。"""
    try:
        req = urllib.request.Request(OLLAMA.replace("/api/chat", "/api/generate"),
                                     data=json.dumps({"model": MODEL, "keep_alive": 0}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=30).read()
    except Exception:
        pass


def job_soap(p, job):
    """長文稿分塊標記：每塊 20 句，第 2 塊起附上前 3 句當語境；單塊對不上只讓那一塊退回 X。"""
    sents, labels, bad = p["sentences"], [], 0
    parts = batched(len(sents), 20)
    for k, (a, b) in enumerate(parts):
        seg = sents[a:b]
        ctx = sents[max(0, a - 3):a]
        user = ""
        if ctx:
            user += "（前文，只供理解語境，不要輸出這幾句的分類）\n" + "\n".join(f"- {s}" for s in ctx) + "\n\n"
        user += f"要分類的共 {len(seg)} 句：\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(seg))
        msgs = [{"role": "system", "content": SOAP_SYS}, {"role": "user", "content": user}]
        got = None
        for _ in range(3):
            try:
                arr = json.loads(ask_ollama(msgs, fmt=SOAP_SCHEMA, think=False))["labels"]
            except (ValueError, KeyError):
                continue
            if len(arr) == len(seg):
                got = arr
                break
        if got is None:
            got, bad = ["X"] * len(seg), bad + len(seg)
        labels.extend(got)
        job["progress"] = int((k + 1) * 100 / len(parts))
    return {"labels": labels, "failed": bad}


PII_SYS = (
    "你是個資檢查助手。找出下面文字中所有可能識別到特定個人的字串：人名、綽號、學校名稱、班級、"
    "地址、電話、學號、身分證號、email、社群帳號、特殊職稱加姓氏（如張主任）。\n"
    "規則：每個字串必須和原文一字不差（照抄原文，包括錯字）；同一字串只列一次；不要改寫原文。\n"
    "輸出 JSON：{\"items\": [{\"text\": \"原文字串\", \"type\": \"人名|學校|班級|地址|電話|學號|身分證|email|職稱|其他\"}]}"
)
PII_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "properties": {"text": {"type": "string"}, "type": {"type": "string"}},
        "required": ["text", "type"]}}},
    "required": ["items"],
}


def chunks(text, size=1500):
    out, buf = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            out.append(line[:size]); line = line[size:]
        if len(buf) + len(line) + 1 > size and buf:
            out.append(buf); buf = ""
        buf += line + "\n"
    if buf.strip():
        out.append(buf)
    return out


def job_pii(p, job):
    text = p["text"]
    found, seen = [], set()
    parts = chunks(text)
    for k, c in enumerate(parts):
        try:   # 找個資要「想清楚」：開思考模式（實測 E4B 開思考才全對）
            items = json.loads(ask_ollama([{"role": "system", "content": PII_SYS}, {"role": "user", "content": c}],
                                          fmt=PII_SCHEMA, think=True))["items"]
        except (ValueError, KeyError):
            items = []
        for it in items:
            s = (it.get("text") or "").strip()
            if len(s) >= 2 and s in text and s not in seen:   # 只收原文裡真的有的字串
                seen.add(s); found.append({"text": s, "type": it.get("type", "其他")})
        job["progress"] = int((k + 1) * 100 / len(parts))
    return {"items": found}


def to_trad(text):
    return S2T.convert(text) if S2T else text


def parse_ts(h, m, sec):
    return int(h) * 3600 + int(m) * 60 + float(sec)


NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_whisper(job_id, in_path, raw=False):
    job = JOBS[job_id]
    wav_path = in_path
    try:
        if raw:   # 原始錄音（m4a、mp3…）由 ffmpeg 轉成 16kHz 單聲道 wav，不經過瀏覽器記憶體
            job["stage"] = "convert"
            wav_path = in_path + ".wav"
            r = subprocess.run([FFMPEG_BIN, "-y", "-v", "error", "-i", in_path, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav_path],
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=NOWIN)
            if r.returncode != 0:
                raise RuntimeError("ffmpeg 讀不出這個錄音檔")
        job["state"] = "queued"
        with GPU_LOCK:
            job["state"] = "running"; job["stage"] = "whisper"
            unload_ollama()
            run_whisper_cli(job, wav_path)
    except Exception as e:
        job.update(state="error", error=f"轉逐字稿失敗：{e}")
    finally:
        job["t_done"] = time.time()
        for fp in {in_path, wav_path}:
            try:
                os.remove(fp)          # 暫存錄音用完即刪（暫存檔，由程式自己產生）
            except OSError:
                pass


# Whisper 在靜音或雜音段常「幻聽」出影片網站的片尾字幕；這類句子不可能出現在晤談，直接拿掉並告知老師
HALLU = re.compile(r"點贊|點讚|訂閱|轉發|打賞|明鏡|點點欄目|字幕由|字幕志願者|Amara|感謝觀看|謝謝觀看|請不吝")


def run_whisper_cli(job, wav_path):
    cmd = [WHISPER_CLI, "-m", WHISPER_MODEL, "-l", "zh", "-f", wav_path, "-pp"]
    if WHISPER_PROMPT:
        cmd += ["--prompt", WHISPER_PROMPT]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NOWIN)
    def read_err():
        for raw in proc.stderr:
            m = re.search(rb"progress\s*=\s*(\d+)%", raw)
            if m:
                job["progress"] = int(m.group(1))
    t = threading.Thread(target=read_err, daemon=True); t.start()
    out = proc.stdout.read().decode("utf-8", "replace")
    proc.wait(); t.join(2)
    if proc.returncode != 0:
        raise RuntimeError(f"whisper 結束碼 {proc.returncode}")
    segs = []
    for ln in out.splitlines():
        m = re.match(r"\s*\[(\d+):(\d+):([\d.]+)\s*-->\s*[\d:.]+\]\s*(.*)", ln)
        if m and m.group(4).strip():
            segs.append({"t": round(parse_ts(*m.group(1, 2, 3)), 1), "text": to_trad(m.group(4).strip())})
        elif ln.strip() and not m:
            segs.append({"t": None, "text": to_trad(ln.strip())})
    keep = [x for x in segs if not HALLU.search(x["text"])]
    dropped = [x["text"] for x in segs if HALLU.search(x["text"])]
    job.update(state="done", progress=100, result={"segs": keep, "dropped": dropped, "converted": bool(S2T)})


# ---------- 模組一、二用的 AI 工作（逐段處理，回報進度） ----------
SPK_SYS = (
    "下面是一段輔導晤談的語音辨識逐字稿，沒有標說話者，已逐行編號。晤談的人是「輔導老師」和「學生」。\n"
    "判斷每一行是誰說的：\n"
    "老師＝提問、回應學生的感受、說明、約定、引導。\n"
    "學生＝回答問題、敘述自己的經驗與感受。\n"
    "其他＝真的無法判斷。\n"
    "提示：如果一行是在回答上一行的問題（例如以「有」「沒有」「不太好」「還好」開頭），通常是學生；"
    "通常兩人輪流說話，但也可能連續幾行是同一人。輸出 JSON：{\"labels\": [\"老師\", ...]}，陣列長度必須等於行數。"
)
SPK_SCHEMA = {"type": "object", "properties": {"labels": {"type": "array", "items": {"type": "string", "enum": ["老師", "學生", "其他"]}}}, "required": ["labels"]}

CLEAN_SYS = (
    "你是逐字稿整理助手。把每一行口語整理成看得懂的句子，一行對一行。可以做的：\n"
    "1. 刪掉贅字與口頭禪（嗯、啊、呃、那個、就是、然後 的多餘重複）。\n"
    "2. 合併說話時的重複與口吃。\n"
    "3. 修正明顯的語音辨識錯字（依上下文判斷，例如「下課」被聽成「小課」）。\n"
    "4. 補標點。\n"
    "不可以做的：增加原句沒有的資訊；改變意思或語氣強弱（例如「有點累」不能變「很累」）；刪掉有內容的部分；把幾行合併；改人名、代號。\n"
    "原句已經通順就照抄。輸出 JSON：{\"lines\": [\"整理後的句子\", ...]}，陣列長度必須等於行數，不要加說話者。"
)
CLEAN_SCHEMA = {"type": "object", "properties": {"lines": {"type": "array", "items": {"type": "string"}}}, "required": ["lines"]}

FACTS_SYS = (
    "你是輔導紀錄助手。下面是一份晤談逐字稿，每行有編號與說話者；「〔補註〕」是老師事後補上的觀察。\n"
    "請只整理三類「事實」，不做任何推論：\n"
    "S＝學生自己說出的經驗、事件、感受、想法。寫成「學生表示……」的短句，關鍵話語用「」保留原話。\n"
    "O＝學生在晤談當下可以觀察到的反應：動作、表情、沉默、停頓、哭泣、語氣或說法的改變。主要根據〔補註〕，以及逐字稿裡看得出的反應。"
    "只寫看到或聽到什麼，不要寫這代表什麼（不可以寫「顯示他很焦慮」「可能是害怕」）。"
    "O 不要用「學生表示」開頭，直接描述行為，例如「談到被丟鉛筆盒時低頭、聲音變小」。\n"
    "T＝老師在晤談中的重要回應或處置，例如說明、提問重點、約定、提供求助管道。\n"
    "凡涉及自傷、自殺、暴力、霸凌、受虐、性平等安全風險的關鍵陳述，必須逐字以「」保留學生原話，不得改寫、淡化、概括或省略。\n"
    "規則：每一條都要附上依據的行號 refs；只能寫逐字稿裡有的內容；不要寫評估或後續計畫的建議；同一件事不要重複列；"
    "老師的提問本身不是 S。輸出 JSON：{\"items\": [{\"kind\": \"S\", \"text\": \"…\", \"refs\": [3, 4]}]}"
)
FACTS_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "kind": {"type": "string", "enum": ["S", "O", "T"]}, "text": {"type": "string"},
    "refs": {"type": "array", "items": {"type": "integer"}}}, "required": ["kind", "text", "refs"]}}}, "required": ["items"]}

POLISH_SYS = (
    "下面是輔導紀錄草稿的一個段落，內容多是條列。請把條列改寫成通順的段落，只修銜接語句與標點。\n"
    "規則：不得新增、刪除或改變任何事實、人物、時間、數字、範圍與程度；不要加結論、評估或建議；"
    "「」裡的原話一字不改；銜接只用中性的連接詞（此外、接著、並、之後），"
    "不要加入詮釋或標籤性的字眼（例如「內心的掙扎」「自傷行為」「情緒低落」），原文沒寫的感受與判斷一律不加；"
    "凡涉及自傷、自殺、暴力、霸凌、受虐、性平等安全風險的關鍵陳述，必須逐字以「」保留學生原話，不得改寫、淡化、概括或省略。"
    "只輸出改寫後的段落，不要加標題。"
)


def batched(n, size):
    return [(i, min(n, i + size)) for i in range(0, n, size)]


def label_lines(sys_prompt, schema, key, lines, size, job, think=False, fmt_line=None):
    out = []
    parts = batched(len(lines), size)
    for k, (a, b) in enumerate(parts):
        seg = lines[a:b]
        numbered = "\n".join(f"{i + 1}. {fmt_line(x) if fmt_line else x}" for i, x in enumerate(seg))
        msgs = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": f"共 {len(seg)} 行：\n{numbered}"}]
        got = None
        for _ in range(3):
            try:
                arr = json.loads(ask_ollama(msgs, fmt=schema, think=think))[key]
            except (ValueError, KeyError):
                continue
            if len(arr) == len(seg):
                got = arr
                break
        out.extend(got if got is not None else [None] * len(seg))   # 對不上的那一段留空，老師自己處理
        job["progress"] = int((k + 1) * 100 / len(parts))
    return out


def job_speakers(p, job):
    labels = label_lines(SPK_SYS, SPK_SCHEMA, "labels", p["lines"], 40, job)
    return {"labels": labels}


def job_clean(p, job):
    return {"lines": label_lines(CLEAN_SYS, CLEAN_SCHEMA, "lines", p["lines"], 20, job)}


def job_facts(p, job):
    lines = p["lines"]
    items = []
    parts = batched(len(lines), 60)
    for k, (a, b) in enumerate(parts):
        numbered = "\n".join(f"{i + 1}. {lines[i]}" for i in range(a, b))
        msgs = [{"role": "system", "content": FACTS_SYS}, {"role": "user", "content": numbered}]
        for _ in range(2):
            try:
                got = json.loads(ask_ollama(msgs, fmt=FACTS_SCHEMA, think=p.get("think", True)))["items"]
                break
            except (ValueError, KeyError):
                got = []
        for it in got:
            refs = sorted({r for r in it.get("refs", []) if isinstance(r, int) and a < r <= b})
            if it.get("kind") in ("S", "O", "T") and (it.get("text") or "").strip():
                items.append({"kind": it["kind"], "text": it["text"].strip(), "refs": refs})
        job["progress"] = int((k + 1) * 100 / len(parts))
    return {"items": items}


def split_long(body, limit=1200, per=15):
    """段落太長就依條列分批（每批最多 15 條或 1,200 字），避免超過模型可讀長度或逾時。"""
    lines = body.split("\n")
    out, buf = [], []
    for ln in lines:
        if buf and (len(buf) >= per or len("\n".join(buf + [ln])) > limit):
            out.append("\n".join(buf)); buf = []
        buf.append(ln)
    if buf:
        out.append("\n".join(buf))
    return out


def job_polish(p, job):
    """依【】段落逐段修順；只處理老師勾選的段落（預設只有 S、O），其他段落原樣保留。"""
    text, want = p["text"], set(p.get("sections") or ["S", "O"])
    parts = re.split(r"(?m)^(【[^】\n]*】[^\n]*)$", text)   # [前文, 標題, 內容, 標題, 內容, ...]
    todo = [i for i in range(1, len(parts), 2)
            if (m := re.match(r"【\s*([SOAP])", parts[i], re.I)) and m.group(1).upper() in want and parts[i + 1].strip()]
    if not todo:
        return {"text": text, "done": []}
    pieces = sum(len(split_long(parts[i + 1].strip("\n"))) for i in todo)
    n, done = 0, []
    for i in todo:
        body = parts[i + 1].strip("\n")
        outs = []
        for chunk in split_long(body):
            sub = re.sub(r"(?m)^（晤談中老師的主要回應）$", "", chunk).strip()
            if not sub:
                outs.append(chunk); continue
            keep_head = "（晤談中老師的主要回應）\n" if "（晤談中老師的主要回應）" in chunk else ""
            outs.append(keep_head + ask_ollama([{"role": "system", "content": POLISH_SYS}, {"role": "user", "content": sub}]).strip())
            n += 1; job["progress"] = int(n * 100 / pieces)
        parts[i + 1] = "\n" + "\n".join(outs) + "\n\n"
        done.append(re.match(r"【\s*([SOAP])", parts[i], re.I).group(1).upper())
    return {"text": re.sub(r"\n{3,}", "\n\n", "".join(parts)).strip(), "done": done}


AI_JOBS = {"speakers": job_speakers, "clean": job_clean, "facts": job_facts, "polish": job_polish,
           "pii": job_pii, "soap": job_soap}


def run_ai_job(jid, fn, p):
    job = JOBS[jid]
    try:
        job["state"] = "queued"
        with GPU_LOCK:
            job["state"] = "running"
            res = fn(p, job)
        job.update(state="done", progress=100, result=res)
    except Exception as e:
        job.update(state="error", error=f"AI 沒有回應（{type(e).__name__}），請確認 Ollama 有在執行。")
    finally:
        job["t_done"] = time.time()


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(W + "body")
    out = []

    def para(p):
        s = ""
        for el in p.iter():
            if el.tag == W + "t":
                s += el.text or ""
            elif el.tag == W + "tab":
                s += "\t"
            elif el.tag in (W + "br", W + "cr"):
                s += "\n"
        return s

    def cell(tc):   # 只取這一格自己的段落；格子裡的巢狀表格另外處理，不重複讀
        lines = []
        for ch in tc:
            if ch.tag == W + "p":
                lines.append(para(ch))
            elif ch.tag == W + "tbl":
                lines.extend(table(ch))
        return "\n".join(lines).strip()

    def table(tbl):
        return ["\t".join(cell(tc) for tc in tr.findall(W + "tc")) for tr in tbl.findall(W + "tr")]

    for el in body:
        if el.tag == W + "p":
            out.append(para(el))
        elif el.tag == W + "tbl":
            out.extend(table(el))
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # 不把請求內容寫進主控台
        pass

    def send(self, code, obj=None, ctype="application/json; charset=utf-8", raw=None, cookie=None):
        body = raw if raw is not None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length", 0))
        if n > MAX_JSON:
            self.discard(n)
            raise OverflowError
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def discard(self, n):   # 太大的請求：分塊讀掉丟棄（不放進記憶體），瀏覽器才收得到錯誤訊息
        while n > 0:
            c = self.rfile.read(min(1 << 20, n))
            if not c:
                break
            n -= len(c)

    def current(self, touch=True):
        """touch=False：只查狀態、不算「有在操作」（定時檢查不能讓閒置計時歸零）。"""
        c = SimpleCookie(self.headers.get("Cookie", ""))
        sid = c["sid"].value if "sid" in c else None
        with LOCK:
            s = SESSIONS.get(sid)
            if not s:
                return None, None
            if time.time() - s["t"] > IDLE_SECONDS:
                SESSIONS.pop(sid, None)
                return None, None
            if touch:
                s["t"] = time.time()
        u = load_users().get(s["name"])
        return (s["name"], u) if u else (None, None)

    # ----- GET -----
    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.send(200, ctype="text/html; charset=utf-8", raw=f.read())
        demo = {"/demo/demo_interview.m4a": "audio/mp4", "/demo/demo_notes.txt": "text/plain; charset=utf-8",
                "/demo/demo_transcript.txt": "text/plain; charset=utf-8"}
        if url.path in demo:
            with open(os.path.join(HERE, url.path.lstrip("/")), "rb") as f:
                return self.send(200, ctype=demo[url.path], raw=f.read())
        if url.path == "/api/status":
            try:
                urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3)
                ok = True
            except Exception:
                ok = False
            name, u = self.current(touch=False)
            return self.send(200, {"ollama": ok, "model": MODEL, "setup": not load_users(),
                                   "user": name, "admin": bool(u and u.get("admin")),
                                   "whisper": bool(WHISPER_CLI and WHISPER_MODEL), "s2t": bool(S2T),
                                   "ffmpeg": bool(FFMPEG_BIN), "retain_days": load_config()["retain_days"],
                                   "idle": IDLE_SECONDS})
        name, u = self.current()
        if not name:
            return self.send(401, {"error": "請先登入"})
        if url.path == "/api/records":
            d, out, cfg = user_dir(name), [], load_config()
            for fn in os.listdir(d):
                if fn.endswith(".json"):
                    with open(os.path.join(d, fn), encoding="utf-8") as f:
                        r = json.load(f)
                    out.append({"id": r["id"], "title": r.get("title", ""), "updated": r.get("updated", 0),
                                "expires": max(r.get("updated", 0), cfg["since"]) + cfg["retain_days"] * 86400})
            return self.send(200, sorted(out, key=lambda r: -r["updated"]))
        if url.path == "/api/record":
            rid = parse_qs(url.query).get("id", [""])[0]
            if not re.fullmatch(r"[0-9a-f]{16}", rid):
                return self.send(400, {"error": "編號錯誤"})
            p = os.path.join(user_dir(name), rid + ".json")
            if not os.path.exists(p):
                return self.send(404, {"error": "找不到這份紀錄"})
            with open(p, encoding="utf-8") as f:
                return self.send(200, json.load(f))
        if url.path == "/api/job":
            j = JOBS.get(parse_qs(url.query).get("id", [""])[0])
            if not j or j["user"] != name:
                return self.send(404, {"error": "找不到這個工作（伺服器可能重新啟動過）"})
            res = {k: j.get(k) for k in ("state", "progress", "result", "error", "stage")}
            if j["state"] in ("done", "error"):
                JOBS.pop(parse_qs(url.query)["id"][0], None)   # 結果交出後就從記憶體移除
            return self.send(200, res)
        if url.path == "/api/config" and u.get("admin"):
            return self.send(200, load_config())
        if url.path == "/api/users" and u.get("admin"):
            return self.send(200, [{"name": k, "admin": bool(v.get("admin"))} for k, v in load_users().items()])
        return self.send(404, {"error": "not found"})

    # ----- POST -----
    def do_POST(self):
        if self.path in ("/api/transcribe", "/api/docx"):
            name, u = self.current()
            if not name:
                return self.send(401, {"error": "請先登入"})
            n = int(self.headers.get("Content-Length", 0))
            if self.path == "/api/docx":
                if n <= 0 or n > MAX_JSON:
                    self.discard(n)
                    return self.send(413, {"error": "Word 檔是空的或太大（上限 20 MB）"})
                try:
                    return self.send(200, {"text": docx_text(self.rfile.read(n))})
                except Exception:
                    return self.send(400, {"error": "讀不出這個 Word 檔。請確認是 .docx（舊版 .doc 請先用 Word 另存成 .docx）。"})
            if n <= 0 or n > MAX_AUDIO:
                return self.send(400, {"error": "檔案是空的或太大（上限 600 MB）"})
            if not (WHISPER_CLI and WHISPER_MODEL):
                return self.send(400, {"error": "這台電腦還沒裝 Whisper（找不到 whisper-cli 或模型檔）。"})
            raw = self.headers.get("X-Audio-Raw") == "1"
            if raw and not FFMPEG_BIN:
                return self.send(400, {"error": "這台電腦沒有 ffmpeg，無法直接轉原始錄音檔。"})
            os.makedirs(TMP, exist_ok=True)
            jid = secrets.token_hex(8)
            path = os.path.join(TMP, jid + (".bin" if raw else ".wav"))
            left = n
            with open(path, "wb") as f:   # 分塊寫進暫存檔，不把整個錄音讀進記憶體
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk); left -= len(chunk)
            JOBS[jid] = {"user": name, "state": "running", "progress": 0, "result": None, "error": "", "stage": "upload"}
            threading.Thread(target=run_whisper, args=(jid, path, raw), daemon=True).start()
            return self.send(200, {"job": jid})
        try:
            p = self.body()
        except OverflowError:
            return self.send(413, {"error": "資料太大（上限 20 MB）"})
        except ValueError:
            return self.send(400, {"error": "格式錯誤"})
        path = self.path

        if path == "/api/setup":
            with LOCK:
                if load_users():
                    return self.send(400, {"error": "已經設定過管理者"})
                if not valid_name(p.get("name")):
                    return self.send(400, {"error": "請填帳號（姓名或代號）"})
                if not valid_pw(p.get("password")):
                    return self.send(400, {"error": f"密碼只有 {len(p.get('password') or '')} 個字元，至少要 8 個"})
                salt, h = hash_pw(p["password"])
                save_users({p["name"].strip(): {"salt": salt, "hash": h, "admin": True}})
            return self.send(200, {"ok": True})

        if path == "/api/login":
            name = (p.get("name") or "").strip()
            with LOCK:
                cnt, t0 = FAILS.get(name, [0, 0])
                if cnt and time.time() - t0 >= 300:   # 5 分鐘一輪，過了就重新計算
                    FAILS.pop(name, None); cnt = 0
                if cnt >= 5:
                    return self.send(429, {"error": "錯誤太多次，請 5 分鐘後再試"})
            u = load_users().get(name)
            if not u or not check_pw(u, p.get("password", "")):
                with LOCK:
                    cnt, t0 = FAILS.get(name, [0, time.time()])
                    FAILS[name] = [cnt + 1, t0 if cnt else time.time()]
                time.sleep(1)
                return self.send(401, {"error": "帳號或密碼錯誤"})
            sid = secrets.token_urlsafe(32)
            with LOCK:
                FAILS.pop(name, None)
                SESSIONS[sid] = {"name": name, "t": time.time()}
            return self.send(200, {"ok": True}, cookie=f"sid={sid}; HttpOnly; SameSite=Strict; Path=/")

        if path == "/api/logout":
            c = SimpleCookie(self.headers.get("Cookie", ""))
            if "sid" in c:
                with LOCK:
                    SESSIONS.pop(c["sid"].value, None)
            return self.send(200, {"ok": True}, cookie="sid=; Max-Age=0; Path=/")

        name, u = self.current()
        if not name:
            return self.send(401, {"error": "請先登入（閒置 30 分鐘會自動登出）"})

        if path == "/api/password":
            if not check_pw(u, p.get("old", "")):
                return self.send(400, {"error": "舊密碼錯誤"})
            if not valid_pw(p.get("new")):
                return self.send(400, {"error": "新密碼至少 8 個字元"})
            with LOCK:
                users = load_users()
                users[name]["salt"], users[name]["hash"] = hash_pw(p["new"])
                save_users(users)
            c = SimpleCookie(self.headers.get("Cookie", ""))
            kick_sessions(name, keep=c["sid"].value if "sid" in c else None)   # 其他地方登入的同帳號一律登出
            return self.send(200, {"ok": True})

        if path == "/api/record":
            rid = p.get("id") or secrets.token_hex(8)
            if not re.fullmatch(r"[0-9a-f]{16}", rid):
                return self.send(400, {"error": "編號錯誤"})
            rec = {"id": rid, "title": str(p.get("title", ""))[:80], "updated": time.time(), "data": p.get("data", {})}
            fp = os.path.join(user_dir(name), rid + ".json")
            with open(fp + ".tmp", "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False)
            os.replace(fp + ".tmp", fp)
            return self.send(200, {"id": rid})

        if path == "/api/record/delete":
            rid = p.get("id", "")
            if not re.fullmatch(r"[0-9a-f]{16}", rid):
                return self.send(400, {"error": "編號錯誤"})
            src = os.path.join(user_dir(name), rid + ".json")
            if os.path.exists(src):  # 不直接刪，移到 trash/ 可還原
                tdir = os.path.join(user_dir(name), "trash")
                os.makedirs(tdir, exist_ok=True)
                dst = os.path.join(tdir, rid + ".json")
                os.replace(src, dst)
                os.utime(dst, None)   # 記下丟進 trash 的時間，保留天數由此起算
            return self.send(200, {"ok": True})

        if path.startswith("/api/ai/") and path[8:] in AI_JOBS:
            jid = secrets.token_hex(8)
            JOBS[jid] = {"user": name, "state": "running", "progress": 0, "result": None, "error": ""}
            threading.Thread(target=run_ai_job, args=(jid, AI_JOBS[path[8:]], p), daemon=True).start()
            return self.send(200, {"job": jid})

        if path == "/api/rewrite":
            try:
                with GPU_LOCK:   # 和其他 AI 工作、Whisper 輪流用顯示卡
                    return self.send(200, do_rewrite(p))
            except Exception as e:
                return self.send(200, {"error": f"AI 沒有回應（{type(e).__name__}），請確認 Ollama 有在執行。"})

        if path == "/api/config":
            if not u.get("admin"):
                return self.send(403, {"error": "只有管理者可以改設定"})
            d = p.get("retain_days")
            if not (isinstance(d, int) and 1 <= d <= 30):
                return self.send(400, {"error": "保留天數要在 1～30 天之間"})
            c = load_config(); c["retain_days"] = d; save_config(c)
            return self.send(200, {"ok": True, "removed": purge_expired()})

        if path.startswith("/api/users/"):
            if not u.get("admin"):
                return self.send(403, {"error": "只有管理者可以管理帳號"})
            with LOCK:
                users = load_users()
                target = (p.get("name") or "").strip()
                if path == "/api/users/add":
                    if not (valid_name(target) and valid_pw(p.get("password"))):
                        return self.send(400, {"error": "名稱必填；密碼至少 8 個字元"})
                    if target in users:
                        return self.send(400, {"error": "這個帳號已經存在"})
                    salt, h = hash_pw(p["password"])
                    users[target] = {"salt": salt, "hash": h, "admin": bool(p.get("admin"))}
                elif path == "/api/users/reset":
                    if target not in users or not valid_pw(p.get("password")):
                        return self.send(400, {"error": "帳號不存在或密碼少於 8 個字元"})
                    users[target]["salt"], users[target]["hash"] = hash_pw(p["password"])
                    for sid in [k for k, v in SESSIONS.items() if v["name"] == target]:
                        SESSIONS.pop(sid)   # 重設密碼後，這個帳號原本的登入一律失效
                elif path == "/api/users/delete":
                    if target == name:
                        return self.send(400, {"error": "不能刪除自己"})
                    users.pop(target, None)  # 只刪帳號；該帳號的紀錄檔留在 data/ 不動
                    for sid in [k for k, v in SESSIONS.items() if v["name"] == target]:
                        SESSIONS.pop(sid)
                else:
                    return self.send(404, {"error": "not found"})
                save_users(users)
            return self.send(200, {"ok": True})

        return self.send(404, {"error": "not found"})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    os.makedirs(DATA, exist_ok=True)
    shutil.rmtree(TMP, ignore_errors=True)   # 上次沒刪掉的暫存錄音（程式自己產生的暫存檔）
    removed = purge_expired()
    print(f"輔導紀錄本機編輯器已啟動：http://127.0.0.1:{a.port}/")
    print(f"模型：{MODEL}；只限這台電腦使用。草稿保留 {load_config()['retain_days']} 天"
          + (f"，本次清除 {removed} 份過期草稿" if removed else ""))
    print("關閉這個視窗就會停止。")
    threading.Thread(target=housekeeping, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
