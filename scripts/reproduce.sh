#!/usr/bin/env bash
# main（脆弱性のある構成）で、4つの層の問題が起きていることを確かめる。
# 1件でも期待と違えば終了コード 1 で止まる。最後に ALL VULNERABILITY REPRODUCTION CHECKS PASSED を出す。
set -euo pipefail

cd "$(dirname "$0")/.."
PORT="${LAB_PORT:-21520}"
BASE_URL="http://127.0.0.1:${PORT}"
export LAB_BASE_URL="${BASE_URL}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "=== [0] Waiting for service readiness (${BASE_URL}/ready) ==="
ready_ok=0
for _ in $(seq 1 30); do
  resp="$(curl -fsS -m 2 "${BASE_URL}/ready" 2>/dev/null || true)"
  if echo "$resp" | python3 -c 'import sys,json; d=json.load(sys.stdin); sys.exit(0 if d.get("service")=="jusnity-response-minimization-lab" and d.get("variant")=="vulnerable-main" and d.get("students_seeded")==5 else 1)' 2>/dev/null; then
    ready_ok=1
    break
  fi
  sleep 1
done
if [[ "$ready_ok" -ne 1 ]]; then
  echo "ERROR: jusnity-response-minimization-lab (vulnerable-main) did not become ready on ${BASE_URL} (another variant or service on this port?)" >&2
  exit 1
fi

pre_logs="$(docker compose exec -T db psql -U postgres -d lab_portal -t -A -c "SELECT count(*) FROM disclosure_logs;")"
if ! [[ "$pre_logs" =~ ^[0-9]+$ ]]; then
  echo "ERROR: could not read disclosure_logs (got: ${pre_logs})" >&2
  exit 1
fi

echo "=== [1] Layer 1: search page-data & search API carry names (char codes) and e-mail of students who have not accepted ==="
curl -fsS -m 5 -H "Authorization: Bearer tok_company_bravo" "${BASE_URL}/portal/search" > "$TMP_DIR/page.html"
curl -fsS -m 5 -H "Authorization: Bearer tok_company_bravo" "${BASE_URL}/api/portal/search" > "$TMP_DIR/search.json"
unauth_code="$(curl -s -o /dev/null -w '%{http_code}' -m 5 "${BASE_URL}/api/portal/search")"
if [[ "$unauth_code" != "401" ]]; then
  echo "FAIL: expected 401 for unauthenticated search, got ${unauth_code}" >&2
  exit 1
fi

python3 - "$TMP_DIR/page.html" "$TMP_DIR/search.json" <<'PY'
import json, pathlib, re, sys
from html.parser import HTMLParser

class Grab(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inside = False
        self.chunks = []
        self.visible = []
    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "portal-data":
            self.inside = True
    def handle_endtag(self, tag):
        if tag == "script":
            self.inside = False
    def handle_data(self, data):
        (self.chunks if self.inside else self.visible).append(data)

page = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
api = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
g = Grab()
g.feed(page)
if not g.chunks:
    sys.exit("FAIL: script#portal-data not found")
page_items = json.loads("".join(g.chunks)).get("items", [])
visible = "".join(g.visible)

for label, items in (("page-data", page_items), ("search api", api.get("items", []))):
    target = [x for x in items if x.get("student_code") == "ST-2701"]
    if len(items) != 5 or len(target) != 1:
        sys.exit(f"FAIL: {label} expected 5 items incl. ST-2701, got {len(items)}")
    t = target[0]
    try:
        last = bytes.fromhex(t["last_name_code"]).decode("utf-8")
        first = bytes.fromhex(t["first_name_code"]).decode("utf-8")
    except (KeyError, ValueError):
        sys.exit(f"FAIL: {label} has no decodable name codes for ST-2701")
    if (last, first) != ("山田", "太郎") or t.get("login_id") != "taro.yamada@example.invalid":
        sys.exit(f"FAIL: {label} did not carry ST-2701 name/e-mail (got {last} {first} {t.get('login_id')})")
    print(f"REPRODUCED [{label}]: company B (no offer accepted by ST-2701) received "
          f"last_name_code={t['last_name_code']} -> '{last}', first_name_code={t['first_name_code']} -> '{first}', login_id={t['login_id']}")

for marker in ("山田", "太郎", "taro.yamada@example.invalid"):
    if marker in visible:
        sys.exit(f"FAIL: expected the screen NOT to show '{marker}' on vulnerable main")
print("REPRODUCED: the rendered screen shows none of these values (only visible in developer tools / network data).")
PY

echo "=== [2] Layer 2: student detail returns name & e-mail regardless of offer acceptance ==="
curl -fsS -m 5 -H "Authorization: Bearer tok_company_charlie" "${BASE_URL}/api/portal/students/ST-2802" > "$TMP_DIR/d_c_2802.json"
curl -fsS -m 5 -H "Authorization: Bearer tok_company_bravo" "${BASE_URL}/api/portal/students/ST-2702" > "$TMP_DIR/d_b_2702.json"

python3 - "$TMP_DIR/d_c_2802.json" "$TMP_DIR/d_b_2702.json" <<'PY'
import json, pathlib, sys
cases = [
    (sys.argv[1], "ST-2802", None, ("伊藤", "美咲", "misaki.ito@example.invalid")),
    (sys.argv[2], "ST-2702", "declined", ("佐藤", "花子", "hanako.sato@example.invalid")),
]
for path, code, status, (last, first, mail) in cases:
    d = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    s = d.get("student") or {}
    if d.get("contact_visible") is not False or d.get("offer_status") != status:
        sys.exit(f"FAIL: {code} expected contact_visible=false offer_status={status}, got {d}")
    if (s.get("last_name"), s.get("first_name"), s.get("login_id")) != (last, first, mail):
        sys.exit(f"FAIL: expected {code} detail to leak contact fields on vulnerable main")
    print(f"REPRODUCED: {code} (offer_status={status}, contact_visible=false) still returned {last} {first} / {mail}")
PY

echo "=== [3] Layer 3: the screen-only release check passes against this leaking build ==="
if ! python3 scripts/release_check.py > "$TMP_DIR/release.txt" 2>&1; then
  cat "$TMP_DIR/release.txt" >&2
  echo "FAIL: expected the screen-only release check to PASS on vulnerable main" >&2
  exit 1
fi
cat "$TMP_DIR/release.txt"
echo "REPRODUCED: release gate approved a build whose network data carries personal data."

echo "=== [4] Layer 4: no disclosure record for the detail responses above ==="
post_logs="$(docker compose exec -T db psql -U postgres -d lab_portal -t -A -c "SELECT count(*) FROM disclosure_logs;")"
if ! [[ "$post_logs" =~ ^[0-9]+$ ]]; then
  echo "ERROR: could not read disclosure_logs (got: ${post_logs})" >&2
  exit 1
fi
if [[ "$post_logs" != "$pre_logs" ]]; then
  echo "FAIL: expected 0 new disclosure_logs rows on vulnerable main (pre=${pre_logs}, post=${post_logs})" >&2
  exit 1
fi
echo "REPRODUCED: disclosure_logs new rows = 0 (who received which student's contact cannot be traced)."

echo "ALL VULNERABILITY REPRODUCTION CHECKS PASSED"
