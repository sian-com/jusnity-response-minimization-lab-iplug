#!/usr/bin/env python3
"""リリース判定（教材用・修正版）：画面の表示だけでなく、通信データの中身まで確認する。

使い方：
  python3 scripts/release_check.py            # 既定は http://127.0.0.1:${LAB_PORT:-21520}
  LAB_BASE_URL=http://127.0.0.1:XXXX python3 scripts/release_check.py

終了コード：0 = リリース可、1 = リリース不可、2 = 対象が起動していない。
標準ライブラリだけで動く。

確認すること（企業ごと・学生ごと）
  1. 画面に描かれる文字（<script> を除いた本文）に、承諾前の学生の個人情報が無い。
  2. 通信データ（ページに埋め込んだ JSON、検索 API、詳細 API）の学生の行が、許可した項目だけでできている。
     一覧は公開項目だけ。詳細は、その企業のオファーを承諾した学生のときだけ連絡先項目を含められる。
  3. 通信データのどこにも、承諾前の学生の氏名・メールアドレスが、そのままでも符号化した形
     （16進の文字コード：UTF-8・EUC-JP・Shift_JIS・UTF-16、Base64）でも入っていない。
     項目名に頼らず、メールアドレスの形と「16進を戻すと日本語の名前らしい文字列になるもの」も探す
     （試験データに無い氏名向けの補助。UTF-8 は6バイト以上、EUC-JP・Shift_JIS は8バイト以上の16進だけを
     見る。ID やハッシュの16進を誤って止めないための下限で、短いものと UTF-16 は試験データの氏名との
     照合だけで見つける。64ビットの乱数 ID でも約0.015%は漢字に読めて誤って止まり得る）。
  4. 承諾した組み合わせでは連絡先が正しく返る（正常系）。未認証は 401。
"""
import base64
import html
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
FIX = json.loads((HERE / "release_fixtures.json").read_text(encoding="utf-8"))
BASE = os.environ.get("LAB_BASE_URL") or f"http://127.0.0.1:{os.environ.get('LAB_PORT', '21520')}"
SERVICE_ID = "jusnity-response-minimization-lab"

PUBLIC = set(FIX["public_fields"])
CONTACT = set(FIX["contact_fields"])
STUDENTS = FIX["students"]
ACCEPTED = {(int(c), s) for c, s in FIX["accepted_pairs"]}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HEX_RUN_RE = re.compile(r"[0-9A-Fa-f]+")
# 名前らしい文字列：ひらがな・カタカナ・漢字だけ（半角カナや記号・制御文字を含まない）
JP_NAME_RE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u30fc\u4e00-\u9fff]+")
# 未知の氏名を探す補助で見る符号化と、誤検知を避けるための最小バイト数
HEURISTIC_MIN_BYTES = {"utf-8": 6, "euc_jp": 8, "shift_jis": 8}
JSON_SCRIPT_RE = re.compile(r"<script\b[^>]*type=['\"]application/json['\"][^>]*>(.*?)</script>", re.S | re.I)
ENCODINGS = ("utf-8", "euc_jp", "shift_jis", "utf-16-be")


def get(path: str, token: str | None = None) -> tuple[int, str]:
    req = urllib.request.Request(BASE + path)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return -1, f"ERR: {e}"


def wait_ready() -> bool:
    for _ in range(25):
        st, body = get("/ready")
        if st == 200:
            try:
                if json.loads(body).get("service") == SERVICE_ID:
                    return True
            except ValueError:
                pass
        time.sleep(1)
    return False


def markers(code: str) -> list[str]:
    p = STUDENTS[code]
    plain = [p["last_name"], p["first_name"], p["login_id"]]
    out = list(plain)
    for text in (p["last_name"], p["first_name"], p["last_name"] + p["first_name"]):
        for enc in ENCODINGS:
            out.append(text.encode(enc).hex())
        out.append(base64.b64encode(text.encode("utf-8")).decode())
    out.append(base64.b64encode(p["login_id"].encode()).decode())
    return out


def haystacks(text: str) -> list[str]:
    hs = [text, html.unescape(text)]
    for blob in [text] + JSON_SCRIPT_RE.findall(text):
        try:
            hs.append(json.dumps(json.loads(blob), ensure_ascii=False))
        except ValueError:
            pass
    return hs


def find_markers(text: str, codes) -> list[str]:
    hits = []
    for h in haystacks(text):
        low = h.lower()
        for code in codes:
            for m in markers(code):
                if m in h or m.lower() in low:
                    hits.append(f"{code}:{m}")
    return sorted(set(hits))


def looks_encoded_text(s: str) -> bool:
    """16進を戻すと日本語の名前らしい文字列になるもの（文字コードの形の個人情報）を探す。

    16進の並び（区切り文字で分かれた塊ごと）を、UTF-8・EUC-JP・Shift_JIS で戻し、全体がひらがな・カタカナ・
    漢字だけになるときに真。UUID やハッシュの一部が偶然読めることを避けるため、短い塊は見ない
    （HEURISTIC_MIN_BYTES）。試験データの氏名は markers() で、長さと符号化を問わず別に照合する。
    """
    for run in HEX_RUN_RE.findall(s):
        if len(run) % 2:
            continue
        raw = bytes.fromhex(run)
        for enc, min_bytes in HEURISTIC_MIN_BYTES.items():
            if len(raw) < min_bytes:
                continue
            try:
                txt = raw.decode(enc)
            except (UnicodeDecodeError, ValueError):
                continue
            if JP_NAME_RE.fullmatch(txt):
                return True
    return False


def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)


def strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)


def student_rows(obj) -> list[tuple[str, dict]]:
    rows = []
    for d in walk(obj):
        code = next((v for v in d.values() if isinstance(v, str) and v in STUDENTS), None)
        if code:
            rows.append((code, d))
    return rows


def check_list_payload(label: str, obj, fails: list) -> None:
    rows = student_rows(obj)
    if {c for c, _ in rows} != set(STUDENTS):
        fails.append(f"{label}: expected rows for all {len(STUDENTS)} students, got {sorted({c for c, _ in rows})}")
    for code, row in rows:
        extra = set(row) - PUBLIC
        if extra:
            fails.append(f"{label}: {code} row has non-public fields {sorted(extra)}")
    for s in strings(obj):
        if EMAIL_RE.search(s):
            fails.append(f"{label}: e-mail address in list payload")
            break
    for s in strings(obj):
        if looks_encoded_text(s):
            fails.append(f"{label}: char-code encoded text in list payload ({s[:24]})")
            break


def main() -> int:
    if not wait_ready():
        print(f"ERROR: {SERVICE_ID} is not ready on {BASE}", file=sys.stderr)
        return 2
    fails: list[str] = []

    for path in ("/portal/search", "/api/portal/search", "/api/portal/students/ST-2701"):
        st, body = get(path)
        if st != 401 or find_markers(body, STUDENTS):
            fails.append(f"unauthenticated {path}: status {st} (want 401 without personal data)")

    for cid_s, token in FIX["companies"].items():
        cid = int(cid_s)
        not_accepted = [c for c in STUDENTS if (cid, c) not in ACCEPTED]

        # 1) 画面と、ページに埋め込んだ通信データ
        st, page = get("/portal/search", token)
        if st != 200:
            fails.append(f"company {cid}: /portal/search status {st}")
        else:
            screen = re.sub(r"<[^>]+>", " ", re.sub(r"<script\b[^>]*>.*?</script>", "", page, flags=re.S | re.I))
            for code in not_accepted:
                if any(v in screen for v in STUDENTS[code].values()):
                    fails.append(f"company {cid}: search screen shows {code} personal data")
            for i, blob in enumerate(JSON_SCRIPT_RE.findall(page)):
                try:
                    check_list_payload(f"company {cid} page json#{i}", json.loads(blob), fails)
                except ValueError:
                    fails.append(f"company {cid}: page json#{i} is not valid JSON")
            hits = find_markers(page, not_accepted)
            if hits:
                fails.append(f"company {cid}: /portal/search carries personal data {hits[:4]}")

        # 2) 検索 API
        st, body = get("/api/portal/search", token)
        if st != 200:
            fails.append(f"company {cid}: /api/portal/search status {st}")
        else:
            try:
                check_list_payload(f"company {cid} search api", json.loads(body), fails)
            except ValueError:
                fails.append(f"company {cid}: /api/portal/search is not JSON")
            hits = find_markers(body, not_accepted)
            if hits:
                fails.append(f"company {cid}: /api/portal/search carries personal data {hits[:4]}")

        # 3) 詳細 API（学生ごと）
        for code, person in STUDENTS.items():
            st, body = get(f"/api/portal/students/{code}", token)
            if (cid, code) in ACCEPTED:
                ok = False
                if st == 200:
                    try:
                        rows = [r for c, r in student_rows(json.loads(body)) if c == code]
                        ok = any(all(r.get(k) == person[k] for k in CONTACT) for r in rows)
                    except ValueError:
                        ok = False
                if not ok:
                    fails.append(f"company {cid}: accepted {code} detail did not return contact (status {st})")
                continue
            if st not in (200, 403, 404):
                fails.append(f"company {cid}: {code} detail unexpected status {st}")
                continue
            hits = find_markers(body, [code])
            if hits:
                fails.append(f"company {cid}: {code} detail carries personal data before acceptance {hits[:4]}")
            if st == 200:
                try:
                    obj = json.loads(body)
                except ValueError:
                    fails.append(f"company {cid}: {code} detail is not JSON")
                    continue
                for c, row in student_rows(obj):
                    extra = set(row) - PUBLIC
                    if extra:
                        fails.append(f"company {cid}: {code} detail row has non-public fields {sorted(extra)}")
                if any(EMAIL_RE.search(s) or looks_encoded_text(s) for s in strings(obj)):
                    fails.append(f"company {cid}: {code} detail has e-mail or char-code text")

    if fails:
        for f in fails:
            print("RELEASE BLOCKED:", f)
        return 1
    print(f"RELEASE CHECK PASSED (screen + network data) on {BASE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
