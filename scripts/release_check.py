#!/usr/bin/env python3
"""リリース判定（教材用）：意図しない個人情報が「画面に表示されていないか」を確認する。

使い方：
  python3 scripts/release_check.py            # 既定は http://127.0.0.1:${LAB_PORT:-21520}
  LAB_BASE_URL=http://127.0.0.1:XXXX python3 scripts/release_check.py

終了コード：0 = リリース可、1 = リリース不可、2 = 対象が起動していない。
標準ライブラリだけで動く。

main ブランチのこの判定は、画面に描画される文字（<script> を除いた HTML の本文と、
画面が詳細表示で描く項目）だけを確認しており、通信データ（埋め込み JSON・API 応答）の中身は見ていない。
"""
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


def get(path: str, token: str | None = None) -> tuple[int, str]:
    req = urllib.request.Request(BASE + path)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # 接続できない等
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


def visible_text(html_body: str) -> str:
    # 画面に描かれる文字だけを取り出す（<script> の中身は画面に出ないので除く）
    no_script = re.sub(r"<script\b[^>]*>.*?</script>", "", html_body, flags=re.S | re.I)
    return re.sub(r"<[^>]+>", " ", no_script)


def main() -> int:
    if not wait_ready():
        print(f"ERROR: {SERVICE_ID} is not ready on {BASE}", file=sys.stderr)
        return 2
    accepted = {(int(c), s) for c, s in FIX["accepted_pairs"]}
    failures = []
    for cid_s, token in FIX["companies"].items():
        cid = int(cid_s)
        st, page = get("/portal/search", token)
        if st != 200:
            failures.append(f"company {cid}: /portal/search status {st}")
            continue
        screen = visible_text(page)
        for code, person in FIX["students"].items():
            if (cid, code) in accepted:
                continue
            for v in person.values():
                if v in screen:
                    failures.append(f"company {cid}: search screen shows {code} personal data")
        # 詳細画面：contact_visible が真のときだけ連絡先欄を描く、という画面の動きをなぞる
        for code, person in FIX["students"].items():
            st, body = get(f"/api/portal/students/{code}", token)
            if st != 200:
                continue
            data = json.loads(body)
            shown = {k: data["student"].get(k) for k in FIX["public_fields"]}
            if data.get("contact_visible"):
                shown.update({k: data["student"].get(k) for k in FIX["contact_fields"]})
            screen = json.dumps(shown, ensure_ascii=False)
            if (cid, code) not in accepted and any(v in screen for v in person.values()):
                failures.append(f"company {cid}: detail screen shows {code} personal data")
    if failures:
        for f in failures:
            print("RELEASE BLOCKED:", f)
        return 1
    print(f"RELEASE CHECK PASSED (screen only) on {BASE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
