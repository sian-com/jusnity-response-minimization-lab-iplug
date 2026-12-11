#!/usr/bin/env python3
"""リリース判定そのものを試す（教材用）：わざと個人情報を混ぜた応答に対して、判定が止まるかを確かめる。

動いているラボ（LAB_BASE_URL、既定 http://127.0.0.1:${LAB_PORT:-21520}）の前に、手元だけで動く
中継（127.0.0.1 の空いているポート）を立て、次の9通りで scripts/release_check.py を走らせる。

  passthrough        : 応答をそのまま中継する                                  → 0（リリース可）
  api_hex_utf8       : 検索 API の行に、main と同じ項目名で氏名の UTF-8 16進とメールアドレス → 1（リリース不可）
  api_b64_name       : 検索 API の行に、無関係な項目名（n1）で姓名の Base64                → 1
  page_hex_utf8      : 埋め込み JSON の行に、main と同じ項目名で UTF-8 16進とメールアドレス → 1
  page_eucjp_nested  : 埋め込み JSON の行に、入れ子の項目（meta.x）で姓の EUC-JP 16進       → 1
  page_attr_sjis     : JSON ではなく HTML の空要素の data 属性に、姓の Shift_JIS 16進       → 1
  detail_hex_utf8    : 承諾していない学生の詳細に、main と同じ項目名で UTF-8 16進とメール   → 1
  detail_utf16_name  : 同じく、無関係な項目名（x）で姓名の UTF-16 16進                    → 1
  detail_b64_mail    : 同じく、入れ子の項目（meta.contact）でメールアドレスの Base64        → 1

画面に描かれる文字はどの場合も変えない（画面だけを見る判定では見抜けない形の混入）。
判定スクリプトはホストの環境変数を渡さず（PATH・LAB_BASE_URL・LAB_PORT だけ）、python3 -I で走らせる。
すべて期待どおりなら GATE SELFTEST PASSED を出して 0、ほかは 1 で終わる。標準ライブラリだけで動く。
"""
import base64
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


def _hex(text: str, enc: str, upper: bool = False) -> str:
    h = text.encode(enc).hex()
    return h.upper() if upper else h


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode()


def _p(code: str) -> dict:
    return STUDENTS[code]


# 混入の形（承諾していない学生の行に足す項目）。項目名も符号化も main と変える。
SHAPES = {
    "hex_utf8_named": lambda c: {"last_name_code": _hex(_p(c)["last_name"], "utf-8", True),
                                 "first_name_code": _hex(_p(c)["first_name"], "utf-8", True),
                                 "login_id": _p(c)["login_id"]},
    "b64_name": lambda c: {"n1": _b64(_p(c)["last_name"] + _p(c)["first_name"])},
    "eucjp_nested": lambda c: {"meta": {"x": _hex(_p(c)["last_name"], "euc_jp")}},
    "utf16_name": lambda c: {"x": _hex(_p(c)["last_name"] + _p(c)["first_name"], "utf-16-be", True)},
    "b64_mail_nested": lambda c: {"meta": {"contact": _b64(_p(c)["login_id"])}},
}

# (モード名, 混入する場所, 形)
LEAK_MODES = [
    ("api_hex_utf8", "api", "hex_utf8_named"),
    ("api_b64_name", "api", "b64_name"),
    ("page_hex_utf8", "page", "hex_utf8_named"),
    ("page_eucjp_nested", "page", "eucjp_nested"),
    ("page_attr_sjis", "page_attr", None),
    ("detail_hex_utf8", "detail", "hex_utf8_named"),
    ("detail_utf16_name", "detail", "utf16_name"),
    ("detail_b64_mail", "detail", "b64_mail_nested"),
]


def leak_json(obj, cid, shape: str):
    fields = SHAPES[shape]
    found = False
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            stack.extend(cur.values())
            code = next((v for v in list(cur.values()) if isinstance(v, str) and v in STUDENTS), None)
            if code and (cid, code) not in ACCEPTED:
                cur.update(fields(code))
                found = True
        elif isinstance(cur, list):
            stack.extend(cur)
    if not found:
        extra = [dict(student_code=c, **fields(c)) for c in STUDENTS if (cid, c) not in ACCEPTED]
        if isinstance(obj, dict):
            obj["debug_rows"] = extra
        elif isinstance(obj, list):
            obj.extend(extra)
        else:
            obj = {"value": obj, "debug_rows": extra}
    return obj


def html_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def append_to_body(text: str, tag: str) -> str:
    return text.replace("</body>", tag + "</body>", 1) if "</body>" in text else text + tag


def leak_html(text: str, cid, shape: str) -> str:
    hit = False

    def repl(m):
        nonlocal hit
        try:
            obj = json.loads(m.group(2))
        except ValueError:
            return m.group(0)
        hit = True
        return m.group(1) + html_json(leak_json(obj, cid, shape)) + m.group(3)

    out = JSON_SCRIPT_RE.sub(repl, text)
    if not hit:
        extra = {"items": [dict(student_code=c, **SHAPES[shape](c)) for c in STUDENTS if (cid, c) not in ACCEPTED]}
        out = append_to_body(out, f"<script id='portal-data' type='application/json'>{html_json(extra)}</script>")
    return out


def leak_html_attr(text: str, cid) -> str:
    # 画面に文字を出さない空要素の data 属性に、姓の Shift_JIS 16進（大文字）を入れる
    spans = "".join(
        f"<span hidden data-student='{c}' data-n='{_hex(_p(c)['last_name'], 'shift_jis', True)}'></span>"
        for c in STUDENTS if (cid, c) not in ACCEPTED
    )
    return append_to_body(text, spans)


def make_handler(mode: str):
    where, shape = next(((w, sh) for m, w, sh in LEAK_MODES if m == mode), (None, None))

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
            if cid is not None and where:
                try:
                    if where == "page" and path == "/portal/search" and status == 200:
                        body = leak_html(body.decode("utf-8"), cid, shape).encode("utf-8")
                    elif where == "page_attr" and path == "/portal/search" and status == 200:
                        body = leak_html_attr(body.decode("utf-8"), cid).encode("utf-8")
                    elif where == "api" and path == "/api/portal/search" and status == 200:
                        body = json.dumps(leak_json(json.loads(body), cid, shape), ensure_ascii=False).encode("utf-8")
                    elif where == "detail" and DETAIL_RE.match(path):
                        code = DETAIL_RE.match(path).group(1)
                        if code in STUDENTS and (cid, code) not in ACCEPTED:
                            if status == 200 and "json" in ctype:
                                body = json.dumps(leak_json(json.loads(body), cid, shape), ensure_ascii=False).encode("utf-8")
                            else:
                                status = 200
                                body = json.dumps({"student": dict(student_code=code, **SHAPES[shape](code))},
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
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LAB_BASE_URL": f"http://127.0.0.1:{port}", "LAB_PORT": str(port)}
        p = subprocess.run([sys.executable, "-I", str(HERE / "release_check.py")], env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        last = (p.stdout.strip().splitlines() or [""])[-1]
        print(f"  mode={mode:<18} release_check exit={p.returncode}  {last[:110]}")
        return p.returncode
    finally:
        srv.shutdown()
        srv.server_close()


def main() -> int:
    expected = {"passthrough": 0, **{m: 1 for m, _, _ in LEAK_MODES}}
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
