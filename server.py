"""輔導紀錄本機編輯器：小型伺服器（只用 Python 內建模組；簡轉繁可選用 opencc 套件）。

- 提供 index.html；AI 請求轉給同一台電腦上的 Ollama（127.0.0.1:11434），不連外
- 錄音轉逐字稿：呼叫同一台電腦上的 whisper.cpp（whisper-cli.exe），不連外
- 帳號密碼：第一次開啟時建立管理者；管理者再替其他老師開帳號
- 紀錄存在本資料夾的 data/，依帳號分開；每人只看得到自己的紀錄
- 預設只接受本機連線；加 --lan 才開放校內其他電腦連進來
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
try:
    import opencc  # pip install opencc-python-reimplemented
    S2T = opencc.OpenCC("s2twp")
except Exception:
    S2T = None
JOBS = {}                       # job_id -> {"user","state","progress","text","error"}
IDLE_SECONDS = 30 * 60          # 30 分鐘沒動作就自動登出（公用電腦）
LOCK = threading.Lock()
SESSIONS = {}                   # sid -> {"name":..., "t": last_seen}
FAILS = {}                      # name -> [count, first_fail_time]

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


def do_soap(p):
    sents = p["sentences"]
    numbered = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(sents))
    msgs = [{"role": "system", "content": SOAP_SYS},
            {"role": "user", "content": f"共 {len(sents)} 句：\n{numbered}"}]
    for _ in range(2):
        try:
            labels = json.loads(ask_ollama(msgs, fmt=SOAP_SCHEMA, think=False))["labels"]
        except (ValueError, KeyError):
            continue
        if len(labels) == len(sents):
            return {"labels": labels}
    return {"error": "AI 分類的句數對不上，請再按一次，或直接手動分類。"}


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


def do_pii(p):
    text = p["text"]
    found, seen = [], set()
    for c in chunks(text):
        try:
            items = json.loads(ask_ollama([{"role": "system", "content": PII_SYS}, {"role": "user", "content": c}],
                                          fmt=PII_SCHEMA, think=False))["items"]
        except (ValueError, KeyError):
            continue
        for it in items:
            s = (it.get("text") or "").strip()
            if len(s) >= 2 and s in text and s not in seen:   # 只收原文裡真的有的字串
                seen.add(s); found.append({"text": s, "type": it.get("type", "其他")})
    return {"items": found}


def to_trad(text):
    return S2T.convert(text) if S2T else text


def parse_ts(h, m, sec):
    return int(h) * 3600 + int(m) * 60 + float(sec)


def run_whisper(job_id, wav_path):
    job = JOBS[job_id]
    try:
        cmd = [WHISPER_CLI, "-m", WHISPER_MODEL, "-l", "zh", "-f", wav_path, "-pp"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
        job.update(state="done", progress=100, result={"segs": segs, "converted": bool(S2T)})
    except Exception as e:
        job.update(state="error", error=f"轉逐字稿失敗：{e}")
    finally:
        try:
            os.remove(wav_path)          # 暫存錄音用完即刪（暫存檔，由程式自己產生）
        except OSError:
            pass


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
    "規則：每一條都要附上依據的行號 refs；只能寫逐字稿裡有的內容；不要寫評估或後續計畫的建議；同一件事不要重複列；"
    "老師的提問本身不是 S。輸出 JSON：{\"items\": [{\"kind\": \"S\", \"text\": \"…\", \"refs\": [3, 4]}]}"
)
FACTS_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "kind": {"type": "string", "enum": ["S", "O", "T"]}, "text": {"type": "string"},
    "refs": {"type": "array", "items": {"type": "integer"}}}, "required": ["kind", "text", "refs"]}}}, "required": ["items"]}

POLISH_SYS = (
    "下面是輔導紀錄草稿，分成幾個【】段落，段落內是條列。請把每段的條列改寫成通順的段落，只修銜接語句與標點。\n"
    "規則：保留所有【】標題與順序；不得新增、刪除或改變任何事實、人物、時間、數字；"
    "【A】【P】段是老師寫的評估與計畫，只能修標點與銜接，不得改意思或加內容；不要加結論或建議。只輸出改寫後全文。"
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


def job_polish(p, job):
    return {"text": ask_ollama([{"role": "system", "content": POLISH_SYS}, {"role": "user", "content": p["text"]}])}


AI_JOBS = {"speakers": job_speakers, "clean": job_clean, "facts": job_facts, "polish": job_polish}


def run_ai_job(jid, fn, p):
    job = JOBS[jid]
    try:
        job.update(state="done", progress=100, result=fn(p, job))
    except Exception as e:
        job.update(state="error", error=f"AI 沒有回應（{type(e).__name__}），請確認 Ollama 有在執行。")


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

    for el in body:
        if el.tag == W + "p":
            out.append(para(el))
        elif el.tag == W + "tbl":
            for tr in el.iter(W + "tr"):
                cells = ["".join(para(p) for p in tc.iter(W + "p")) for tc in tr.findall(W + "tc")]
                out.append("\t".join(cells))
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
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def current(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        sid = c["sid"].value if "sid" in c else None
        with LOCK:
            s = SESSIONS.get(sid)
            if not s:
                return None, None
            if time.time() - s["t"] > IDLE_SECONDS:
                SESSIONS.pop(sid, None)
                return None, None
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
            name, u = self.current()
            return self.send(200, {"ollama": ok, "model": MODEL, "setup": not load_users(),
                                   "user": name, "admin": bool(u and u.get("admin")),
                                   "whisper": bool(WHISPER_CLI and WHISPER_MODEL), "s2t": bool(S2T)})
        name, u = self.current()
        if not name:
            return self.send(401, {"error": "請先登入"})
        if url.path == "/api/records":
            d, out = user_dir(name), []
            for fn in os.listdir(d):
                if fn.endswith(".json"):
                    with open(os.path.join(d, fn), encoding="utf-8") as f:
                        r = json.load(f)
                    out.append({"id": r["id"], "title": r.get("title", ""), "updated": r.get("updated", 0)})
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
            res = {k: j.get(k) for k in ("state", "progress", "result", "error")}
            if j["state"] != "running":
                JOBS.pop(parse_qs(url.query)["id"][0], None)   # 結果交出後就從記憶體移除
            return self.send(200, res)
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
            if n <= 0 or n > 600 * 1024 * 1024:
                return self.send(400, {"error": "檔案是空的或太大（上限 600 MB）"})
            data = self.rfile.read(n)
            if self.path == "/api/docx":
                try:
                    return self.send(200, {"text": docx_text(data)})
                except Exception:
                    return self.send(400, {"error": "讀不出這個 Word 檔。請確認是 .docx（舊版 .doc 請先用 Word 另存成 .docx）。"})
            if not (WHISPER_CLI and WHISPER_MODEL):
                return self.send(400, {"error": "這台電腦還沒裝 Whisper（找不到 whisper-cli 或模型檔）。"})
            os.makedirs(TMP, exist_ok=True)
            jid = secrets.token_hex(8)
            wav = os.path.join(TMP, jid + ".wav")
            with open(wav, "wb") as f:
                f.write(data)
            JOBS[jid] = {"user": name, "state": "running", "progress": 0, "result": None, "error": ""}
            threading.Thread(target=run_whisper, args=(jid, wav), daemon=True).start()
            return self.send(200, {"job": jid})
        try:
            p = self.body()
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
                if cnt >= 5 and time.time() - t0 < 300:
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
                os.replace(src, os.path.join(tdir, rid + ".json"))
            return self.send(200, {"ok": True})

        if path.startswith("/api/ai/") and path[8:] in AI_JOBS:
            jid = secrets.token_hex(8)
            JOBS[jid] = {"user": name, "state": "running", "progress": 0, "result": None, "error": ""}
            threading.Thread(target=run_ai_job, args=(jid, AI_JOBS[path[8:]], p), daemon=True).start()
            return self.send(200, {"job": jid})

        if path in ("/api/rewrite", "/api/soap", "/api/pii"):
            try:
                fn = {"/api/rewrite": do_rewrite, "/api/soap": do_soap, "/api/pii": do_pii}[path]
                return self.send(200, fn(p))
            except Exception as e:
                return self.send(200, {"error": f"AI 沒有回應（{type(e).__name__}），請確認 Ollama 有在執行。"})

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
    ap.add_argument("--lan", action="store_true", help="開放校內其他電腦連線")
    a = ap.parse_args()
    os.makedirs(DATA, exist_ok=True)
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    print(f"輔導紀錄本機編輯器已啟動：http://127.0.0.1:{a.port}/")
    print(f"模型：{MODEL}；{'校內其他電腦也可連線' if a.lan else '只限這台電腦使用'}")
    print("關閉這個視窗就會停止。")
    ThreadingHTTPServer((host, a.port), H).serve_forever()
