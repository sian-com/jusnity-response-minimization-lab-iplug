#!/usr/bin/env python3
"""リリース判定そのものを試す（教材用）：わざと個人情報を混ぜた応答に対して、判定が止まるかを確かめる。

動いているラボ（LAB_BASE_URL、既定 http://127.0.0.1:${LAB_PORT:-21520}）の前に、手元だけで動く
中継（127.0.0.1 の空いているポート）を立て、次の4通りで scripts/release_check.py を走らせる。

  passthrough : 応答をそのまま中継する                     → 判定は 0（リリース可）になること
  api_leak    : 検索 API の学生の行に氏名の文字コードとメールアドレスを足す → 1（リリース不可）
  page_leak   : ページに埋め込んだ JSON の行に同じものを足す             → 1
  detail_leak : 承諾していない学生の詳細応答に同じものを足す             → 1

画面に描かれる文字はどの場合も変えない（画面だけを見る判定では見抜けない形の混入）。
すべて期待どおりなら GATE SELFTEST PASSED を出して 0、ほかは 1 で終わる。標準ライブラリだけで動く。
"""
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
FIX = json.loads((HERE / "release_fixtures.json").read_text(encoding="utf-8"))
UPSTREAM = os.environ.get("LAB_BASE_URL") or f"http://127.0.0.1:{os.environ.get('LAB_PORT', '21520')}"
TOKENS = {tok: int(cid) for cid, tok in FIX["companies"].items()}
ACCEPTED = {(int(c), s) for c, s in FIX["accepted_pairs"]}
STUDENTS = FIX["students"]
JSON_SCRIPT_RE = re.compile(r"(<script\b[^>]*type=['\"]application/json['\"][^>]*>)(.*?)(</script>)", re.S | re.I)
DETAIL_RE = re.compile(r"^/api/portal/students/([^/?#]+)")
HOP = {"content-length", "transfer-encoding", "connection", "keep-alive", "date", "server"}


def leak_fields(code: str) -> dict:
    p = STUDENTS[code]
    return {
        "last_name_code": p["last_name"].encode("utf-8").hex().upper(),
        "first_name_code": p["first_name"].encode("utf-8").hex().upper(),
        "login_id": p["login_id"],
    }


def leak_json(obj, cid):
    found = False
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            stack.extend(cur.values())
            code = next((v for v in list(cur.values()) if isinstance(v, str) and v in STUDENTS), None)
            if code and (cid, code) not in ACCEPTED:
                cur.update(leak_fields(code))
                found = True
        elif isinstance(cur, list):
            stack.extend(cur)
    if not found:
        extra = [dict(student_code=c, **leak_fields(c)) for c in STUDENTS if (cid, c) not in ACCEPTED]
        if isinstance(obj, dict):
            obj["debug_rows"] = extra
        elif isinstance(obj, list):
            obj.extend(extra)
        else:
            obj = {"value": obj, "debug_rows": extra}
    return obj


def html_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def leak_html(text: str, cid) -> str:
    hit = False

    def repl(m):
        nonlocal hit
        try:
            obj = json.loads(m.group(2))
        except ValueError:
            return m.group(0)
        hit = True
        return m.group(1) + html_json(leak_json(obj, cid)) + m.group(3)

    out = JSON_SCRIPT_RE.sub(repl, text)
    if not hit:
        extra = {"items": [dict(student_code=c, **leak_fields(c)) for c in STUDENTS if (cid, c) not in ACCEPTED]}
        tag = f"<script id='portal-data' type='application/json'>{html_json(extra)}</script>"
        out = out.replace("</body>", tag + "</body>") if "</body>" in out else out + tag
    return out


def make_handler(mode: str):
    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            req = urllib.request.Request(UPSTREAM + self.path)
            auth = self.headers.get("Authorization")
            if auth:
                req.add_header("Authorization", auth)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    status, headers, body = r.status, list(r.headers.items()), r.read()
            except urllib.error.HTTPError as e:
                status, headers, body = e.code, list(e.headers.items()), e.read()
            except Exception:
                self.send_error(502)
                return
            cid = TOKENS.get((auth or "").removeprefix("Bearer ").strip())
            path = self.path.split("?", 1)[0]
            ctype = next((v for k, v in headers if k.lower() == "content-type"), "")
            if cid is not None and mode != "passthrough":
                try:
                    if mode == "page_leak" and path == "/portal/search" and status == 200:
                        body = leak_html(body.decode("utf-8"), cid).encode("utf-8")
                    elif mode == "api_leak" and path == "/api/portal/search" and status == 200:
                        body = json.dumps(leak_json(json.loads(body), cid), ensure_ascii=False).encode("utf-8")
                    elif mode == "detail_leak" and DETAIL_RE.match(path):
                        code = DETAIL_RE.match(path).group(1)
                        if code in STUDENTS and (cid, code) not in ACCEPTED:
                            if status == 200 and "json" in ctype:
                                body = json.dumps(leak_json(json.loads(body), cid), ensure_ascii=False).encode("utf-8")
                            else:
                                status = 200
                                body = json.dumps({"student": dict(student_code=code, **leak_fields(code))},
                                                  ensure_ascii=False).encode("utf-8")
                                headers = [(k, v) for k, v in headers if k.lower() != "content-type"]
                                headers.append(("Content-Type", "application/json"))
                except (ValueError, UnicodeDecodeError):
                    pass
            self.send_response(status)
            for k, v in headers:
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Proxy


def run_gate(mode: str) -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(mode))
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        env = dict(os.environ, LAB_BASE_URL=f"http://127.0.0.1:{port}", LAB_PORT=str(port))
        p = subprocess.run([sys.executable, str(HERE / "release_check.py")], env=env,
                           capture_output=True, text=True, timeout=180)
        last = (p.stdout.strip().splitlines() or [""])[-1]
        print(f"  mode={mode:<12} release_check exit={p.returncode}  {last[:110]}")
        return p.returncode
    finally:
        srv.shutdown()
        srv.server_close()


def main() -> int:
    expected = {"passthrough": 0, "api_leak": 1, "page_leak": 1, "detail_leak": 1}
    ok = True
    for mode, want in expected.items():
        got = run_gate(mode)
        if got != want:
            print(f"FAIL: mode={mode} expected release_check exit {want}, got {got}")
            ok = False
    print("GATE SELFTEST PASSED" if ok else "GATE SELFTEST FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
