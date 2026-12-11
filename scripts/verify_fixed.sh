#!/usr/bin/env bash
# solution（修正済み）の4つの層を、それぞれ独立に実機で確かめる。
# 1件でも期待と違えば終了コード 1 で止まる。最後に ALL FIXED VERIFICATION CHECKS PASSED を出す。
set -euo pipefail

cd "$(dirname "$0")/.."
PORT="${LAB_PORT:-21520}"
BASE_URL="http://127.0.0.1:${PORT}"
export LAB_BASE_URL="${BASE_URL}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

psql_value() {
  local out
  out="$(docker compose exec -T db psql -U postgres -d lab_portal -t -A -c "$1")" || fail "psql failed: $1"
  printf '%s' "$out"
}

echo "=== [0] Waiting for service readiness (${BASE_URL}/ready) ==="
ready_ok=0
for _ in $(seq 1 30); do
  resp="$(curl -fsS -m 2 "${BASE_URL}/ready" 2>/dev/null || true)"
  if echo "$resp" | python3 -c 'import sys,json; d=json.load(sys.stdin); sys.exit(0 if d.get("service")=="jusnity-response-minimization-lab" and d.get("variant")=="hardened-solution" and d.get("students_seeded")==5 else 1)' 2>/dev/null; then
    ready_ok=1
    break
  fi
  sleep 1
done
[[ "$ready_ok" -eq 1 ]] || fail "jusnity-response-minimization-lab (hardened-solution) did not become ready on ${BASE_URL}"

start_id="$(psql_value "SELECT coalesce(max(log_id), 0) FROM disclosure_logs;")"
[[ "$start_id" =~ ^[0-9]+$ ]] || fail "could not read disclosure_logs (got: ${start_id})"

# 承諾前の学生の個人情報を、そのままの形と符号化した形（16進・Base64）の両方で探す共通の検査
cat > "$TMP_DIR/pii.py" <<'PY'
import base64, html, json, re
STUDENTS = {
    "ST-2701": ("山田", "太郎", "taro.yamada@example.invalid"),
    "ST-2702": ("佐藤", "花子", "hanako.sato@example.invalid"),
    "ST-2703": ("渡辺", "健太", "kenta.watanabe@example.invalid"),
    "ST-2801": ("鈴木", "一郎", "ichiro.suzuki@example.invalid"),
    "ST-2802": ("伊藤", "美咲", "misaki.ito@example.invalid"),
}
ACCEPTED = {(1, "ST-2701"), (2, "ST-2801")}
PUBLIC = {"student_code", "grad_year", "major_field", "skill_tags", "area"}
CONTACT = {"last_name", "first_name", "login_id"}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

def markers(code):
    last, first, mail = STUDENTS[code]
    out = [last, first, mail]
    for t in (last, first, last + first):
        for enc in ("utf-8", "euc_jp", "shift_jis", "utf-16-be"):
            out.append(t.encode(enc).hex())
        out.append(base64.b64encode(t.encode("utf-8")).decode())
    return out

def leaked(text, codes):
    hs = [text, html.unescape(text)]
    for blob in [text] + re.findall(r"<script\b[^>]*>(.*?)</script>", text, re.S):
        try:
            hs.append(json.dumps(json.loads(blob), ensure_ascii=False))
        except ValueError:
            pass
    hits = set()
    for h in hs:
        low = h.lower()
        for c in codes:
            for m in markers(c):
                if m in h or m.lower() in low:
                    hits.add(f"{c}:{m}")
    return sorted(hits)
PY

echo "=== [1] Layer 1: search page-data & search API carry public fields only (no names in any encoding, no e-mail) ==="
for cid in 1 2 3; do
  case "$cid" in 1) tok=tok_company_alpha ;; 2) tok=tok_company_bravo ;; 3) tok=tok_company_charlie ;; esac
  curl -fsS -D "$TMP_DIR/p${cid}.hdr" -m 5 -H "Authorization: Bearer ${tok}" "${BASE_URL}/portal/search" > "$TMP_DIR/p${cid}.html"
  curl -fsS -D "$TMP_DIR/a${cid}.hdr" -m 5 -H "Authorization: Bearer ${tok}" "${BASE_URL}/api/portal/search" > "$TMP_DIR/a${cid}.json"
done
PYTHONPATH="$TMP_DIR" python3 - "$TMP_DIR" <<'PY'
import json, pathlib, re, sys
from html.parser import HTMLParser
from pii import STUDENTS, PUBLIC, EMAIL_RE, leaked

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

d = pathlib.Path(sys.argv[1])
codes = sorted(STUDENTS)
for cid in (1, 2, 3):
    page = (d / f"p{cid}.html").read_text(encoding="utf-8")
    api_text = (d / f"a{cid}.json").read_text(encoding="utf-8")
    for h in ("p", "a"):
        if "cache-control: no-store" not in (d / f"{h}{cid}.hdr").read_text(encoding="utf-8").lower():
            sys.exit(f"FAIL: company {cid} {h} response lacks Cache-Control: no-store")
    g = Grab()
    g.feed(page)
    if not g.chunks:
        sys.exit(f"FAIL: company {cid} script#portal-data missing")
    page_obj = json.loads("".join(g.chunks))
    api_obj = json.loads(api_text)
    if set(page_obj) != {"items"} or set(api_obj) != {"count", "items"} or api_obj["count"] != 5:
        sys.exit(f"FAIL: company {cid} unexpected top-level structure")
    for label, items in (("page-data", page_obj["items"]), ("api", api_obj["items"])):
        if [x.get("student_code") for x in items] != codes:
            sys.exit(f"FAIL: company {cid} {label} codes {[x.get('student_code') for x in items]} != {codes}")
        for x in items:
            if set(x) != PUBLIC:
                sys.exit(f"FAIL: company {cid} {label} item keys {sorted(x)} != {sorted(PUBLIC)}")
    for code in codes:
        if code not in "".join(g.visible):
            sys.exit(f"FAIL: company {cid} screen card for {code} missing")
    hits = leaked(page, codes) + leaked(api_text, codes)
    if hits:
        sys.exit(f"FAIL: company {cid} list carries personal data {hits[:5]}")
    if EMAIL_RE.search(page) or EMAIL_RE.search(api_text):
        sys.exit(f"FAIL: company {cid} list carries an e-mail address")
print("PASS [1a]: 3 companies x (page-data, search API) = 5 students each, exactly 5 public fields, no names/char codes/Base64/e-mail.")
PY

for spec in "none:/portal/search" "none:/api/portal/search" "bad:/api/portal/search"; do
  kind="${spec%%:*}"; path="${spec#*:}"
  if [[ "$kind" == "none" ]]; then
    code="$(curl -s -o "$TMP_DIR/err.json" -w '%{http_code}' -m 5 "${BASE_URL}${path}")"
  else
    code="$(curl -s -o "$TMP_DIR/err.json" -w '%{http_code}' -m 5 -H "Authorization: Bearer tok_invalid_xyz" "${BASE_URL}${path}")"
  fi
  [[ "$code" == "401" ]] || fail "expected 401 for ${spec}, got ${code}"
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d=={"detail":"authentication_required"} else 1)' "$TMP_DIR/err.json" \
    || fail "unexpected 401 body for ${spec}"
done

# 設定ファイルに公開項目以外を書いたら起動を止める（設定の誤りをコードで止める）
guard="$(docker compose exec -T api python3 - <<'PY'
from main import validate_settings, PUBLIC_FIELDS
base = list(PUBLIC_FIELDS)
results = []
for extra in ("last_name_code", "login_id", "last_name"):
    try:
        validate_settings({"search_card_fields": base, "search_response_fields": base + [extra]})
        results.append(f"accepted:{extra}")
    except ValueError:
        results.append("rejected")
try:
    validate_settings({"search_card_fields": base + ["first_name"], "search_response_fields": base})
    results.append("accepted:card_first_name")
except ValueError:
    results.append("rejected")
try:
    validate_settings({"search_card_fields": base, "search_response_fields": base})
    results.append("ok")
except ValueError:
    results.append("wrongly_rejected")
print(",".join(results))
PY
)" || fail "could not run validate_settings inside api container"
[[ "$guard" == "rejected,rejected,rejected,rejected,ok" ]] || fail "settings guard did not behave as expected: ${guard}"
echo "PASS [1b]: unauthenticated/invalid token -> 401; settings with non-public fields are rejected at startup."

echo "=== [2] Layer 2: contact fields only for the company whose offer the student accepted ==="
# 順番は [4] の記録の照合で使う
requests=(
  "tok_company_alpha:ST-2701:accepted"
  "tok_company_bravo:ST-2801:accepted"
  "tok_company_alpha:ST-2702:withheld"
  "tok_company_bravo:ST-2702:withheld"
  "tok_company_bravo:ST-2701:withheld"
  "tok_company_charlie:ST-2802:withheld"
  "tok_company_charlie:ST-2703:withheld"
  "none:ST-2701:unauth"
  "tok_invalid_xyz:ST-2701:unauth"
  "tok_company_alpha:ST-9999:notfound"
  "tok_company_alpha:ST-2701%27%20OR%20%271%27=%271:notfound"
)
i=0
for spec in "${requests[@]}"; do
  IFS=: read -r tok code kind <<< "$spec"
  i=$((i + 1))
  if [[ "$tok" == "none" ]]; then
    st="$(curl -s -D "$TMP_DIR/d${i}.hdr" -o "$TMP_DIR/d${i}.json" -w '%{http_code}' -m 5 "${BASE_URL}/api/portal/students/${code}")"
  else
    st="$(curl -s -D "$TMP_DIR/d${i}.hdr" -o "$TMP_DIR/d${i}.json" -w '%{http_code}' -m 5 -H "Authorization: Bearer ${tok}" "${BASE_URL}/api/portal/students/${code}")"
  fi
  PYTHONPATH="$TMP_DIR" python3 - "$TMP_DIR/d${i}.json" "$TMP_DIR/d${i}.hdr" "$st" "$tok" "$code" "$kind" <<'PY'
import json, pathlib, sys
from pii import STUDENTS, PUBLIC, CONTACT, EMAIL_RE, leaked
body_p, hdr_p, st, tok, code, kind = sys.argv[1:7]
st = int(st)
body = pathlib.Path(body_p).read_text(encoding="utf-8")
hdr = pathlib.Path(hdr_p).read_text(encoding="utf-8").lower()
if "cache-control: no-store" not in hdr:
    sys.exit(f"FAIL: {tok} {code} lacks Cache-Control: no-store")
d = json.loads(body)
if kind == "accepted":
    last, first, mail = STUDENTS[code]
    s = d.get("student") or {}
    if st != 200 or set(s) != PUBLIC | CONTACT or (s["last_name"], s["first_name"], s["login_id"]) != (last, first, mail) \
            or d.get("contact_visible") is not True or d.get("offer_status") != "accepted":
        sys.exit(f"FAIL: accepted {tok} {code} expected 200 with contact, got {st} {d}")
elif kind == "withheld":
    s = d.get("student") or {}
    if st != 200 or set(s) != PUBLIC or s.get("student_code") != code or d.get("contact_visible") is not False:
        sys.exit(f"FAIL: withheld {tok} {code} expected 200 with public fields only, got {st} {d}")
    hits = leaked(body, [code])
    if hits or EMAIL_RE.search(body):
        sys.exit(f"FAIL: withheld {tok} {code} carries personal data {hits[:5]}")
elif kind == "unauth":
    if st != 401 or d != {"detail": "authentication_required"}:
        sys.exit(f"FAIL: unauth {tok} {code} expected 401, got {st} {d}")
elif kind == "notfound":
    if st != 404 or d != {"detail": "student_not_found"}:
        sys.exit(f"FAIL: notfound {tok} {code} expected 404, got {st} {d}")
PY
done
echo "PASS [2]: 2 accepted pairs return contact; 5 non-accepted pairs (pending/declined/other company/no offer) return public fields only; 401/404 cases verified (all no-store)."

end_id="$(psql_value "SELECT coalesce(max(log_id), 0) FROM disclosure_logs;")"
[[ "$end_id" =~ ^[0-9]+$ ]] || fail "could not read disclosure_logs (got: ${end_id})"

echo "=== [3] Layer 3: release gate inspects network data (passes the fixed build, blocks injected leaks) ==="
if ! python3 scripts/release_check.py > "$TMP_DIR/release.txt" 2>&1; then
  cat "$TMP_DIR/release.txt" >&2
  fail "release_check.py did not pass against the fixed build"
fi
grep -q "RELEASE CHECK PASSED" "$TMP_DIR/release.txt" || fail "release_check.py did not print its pass marker"
if ! python3 scripts/gate_selftest.py > "$TMP_DIR/gate.txt" 2>&1; then
  cat "$TMP_DIR/gate.txt" >&2
  fail "gate_selftest.py failed (release gate does not block leaks in network data)"
fi
cat "$TMP_DIR/gate.txt"
grep -q "^GATE SELFTEST PASSED$" "$TMP_DIR/gate.txt" || fail "gate_selftest.py did not print its pass marker"
echo "PASS [3]: release gate passes the fixed build and blocks all 8 injected leak shapes in API / page-data / HTML attribute / detail (screen unchanged)."

# 試験データに無い氏名を探す補助の判定が、ID やハッシュの16進を誤って止めないこと（と、名前の16進は止めること）
python3 - <<'PY' || fail "release_check.looks_encoded_text misclassified hex values"
import hashlib, random, sys, uuid
sys.dont_write_bytecode = True
sys.path.insert(0, "scripts")
import release_check as rc
benign = ["550e8400-e29b-41d4-a716-446655440000", "deadbeef", "0123456789abcdef",
          hashlib.sha256(b"x").hexdigest(), hashlib.sha1(b"x").hexdigest(), hashlib.md5(b"x").hexdigest()]
rnd = random.Random(20261211)
benign += [str(uuid.UUID(int=rnd.getrandbits(128), version=4)) for _ in range(2000)]
benign += ["%032x" % rnd.getrandbits(128) for _ in range(2000)]
fp = [b for b in benign if rc.looks_encoded_text(b)]
if fp:
    sys.exit(f"FAIL: benign hex flagged as encoded name: {fp[:3]} ({len(fp)} of {len(benign)})")
names = ["山田太郎", "新井由美", "高橋健一"]
encoded = [n.encode(e).hex() for n in names for e in ("utf-8", "euc_jp", "shift_jis")]
encoded += [x.upper() for x in encoded]
missed = [e for e in encoded if not rc.looks_encoded_text(e)]
if missed:
    sys.exit(f"FAIL: encoded names not flagged: {missed[:3]}")
print(f"PASS [3b]: {len(benign)} UUID/hash/ID hex values not flagged; {len(encoded)} hex-encoded unknown names (UTF-8/EUC-JP/Shift_JIS) flagged.")
PY

echo "=== [4] Layer 4: disclosure_logs rows match the 11 detail requests 1-to-1, without personal values, append-only ==="
psql_value "SELECT coalesce(json_agg(t ORDER BY t.log_id)::text, '[]') FROM (SELECT log_id, company_id, student_code, endpoint_kind, disclosed_fields, decision FROM disclosure_logs WHERE log_id > ${start_id} AND log_id <= ${end_id}) t;" > "$TMP_DIR/logs.json"
PYTHONPATH="$TMP_DIR" python3 - "$TMP_DIR/logs.json" <<'PY'
import json, pathlib, sys
from pii import STUDENTS, EMAIL_RE, leaked
raw = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
rows = json.loads(raw)
C = "last_name,first_name,login_id"
expected = [
    (1, "ST-2701", "student_detail", C, "disclosed"),
    (2, "ST-2801", "student_detail", C, "disclosed"),
    (1, "ST-2702", "student_detail", "", "withheld_no_consent"),
    (2, "ST-2702", "student_detail", "", "withheld_no_consent"),
    (2, "ST-2701", "student_detail", "", "withheld_no_consent"),
    (3, "ST-2802", "student_detail", "", "withheld_no_consent"),
    (3, "ST-2703", "student_detail", "", "withheld_no_consent"),
    (None, "ST-2701", "student_detail", "", "denied_unauthenticated"),
    (None, "ST-2701", "student_detail", "", "denied_unauthenticated"),
    (1, "ST-9999", "student_detail", "", "not_found"),
    (1, "(invalid)", "student_detail", "", "not_found"),
]
actual = [(r["company_id"], r["student_code"], r["endpoint_kind"], r["disclosed_fields"], r["decision"]) for r in rows]
if actual != expected:
    sys.exit(f"FAIL: disclosure_logs mismatch\nexpected ({len(expected)}): {expected}\nactual   ({len(actual)}): {actual}")
hits = leaked(raw, sorted(STUDENTS))
if hits or EMAIL_RE.search(raw) or "tok_" in raw:
    sys.exit(f"FAIL: personal data or token in disclosure_logs {hits[:5]}")
print(f"PASS [4a]: {len(actual)} detail requests matched {len(rows)} disclosure_logs rows 1-to-1 with no personal values.")
PY

docker compose exec -T api python3 - <<'PY' || fail "DB privilege checks failed"
import os, sys, psycopg
checks = [
    ("select_logs", "SELECT * FROM disclosure_logs LIMIT 1", "42501"),
    ("update_logs", "UPDATE disclosure_logs SET decision = 'disclosed'", "42501"),
    ("delete_logs", "DELETE FROM disclosure_logs", "42501"),
    ("insert_name_into_fields", "INSERT INTO disclosure_logs (company_id, student_code, endpoint_kind, disclosed_fields, decision) VALUES (1, 'ST-2701', 'student_detail', '山田 太郎', 'disclosed')", "23514"),
    ("insert_mail_as_ref", "INSERT INTO disclosure_logs (company_id, student_code, endpoint_kind, disclosed_fields, decision) VALUES (1, 'taro.yamada@example.invalid', 'student_detail', '', 'disclosed')", "23514"),
    ("update_students", "UPDATE lab_students SET last_name = 'x' WHERE student_code = 'ST-2701'", "42501"),
]
with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
    if conn.execute("SELECT usesuper FROM pg_user WHERE usename = current_user").fetchone()[0] is not False:
        sys.exit("FAIL: lab_app is superuser")
    for label, sql, want in checks:
        try:
            with conn.transaction():
                conn.execute(sql)
                raise RuntimeError("unexpected success")
        except psycopg.Error as e:
            if e.sqlstate != want:
                sys.exit(f"FAIL: {label} sqlstate={e.sqlstate}, want {want}")
        except RuntimeError:
            sys.exit(f"FAIL: {label} unexpectedly succeeded")
print("PASS [4b]: lab_app is not superuser; disclosure_logs is append-only (SELECT/UPDATE/DELETE 42501) and rejects personal values (23514).")
PY

echo "=== [5] Runtime settings described in README: non-root api, host exposure, internal network, fail-closed logging ==="
api_uid="$(docker compose exec -T api id -u | tr -d '[:space:]')" || fail "could not run id in api container"
[[ "$api_uid" == "10001" ]] || fail "api runs as uid ${api_uid}, want 10001"

# コンテナの ID はコンテナ内の /etc/hostname（短い ID）から取る
cid_of() { docker compose exec -T "$1" cat /etc/hostname | tr -d '[:space:]'; }
nets_of() { docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$1" | sed '/^$/d' | sort; }
db_id="$(cid_of db)"; api_id="$(cid_of api)"
gw_id="$(cid_of gateway)"
[[ -n "$db_id" && -n "$api_id" && -n "$gw_id" ]] || fail "could not find db/api/gateway containers"
db_nets="$(nets_of "$db_id")"; gw_nets="$(nets_of "$gw_id")"
[[ -n "$db_nets" ]] || fail "db has no networks"
while read -r n; do
  [[ "$(docker network inspect -f '{{.Internal}}' "$n")" == "true" ]] || fail "db network ${n} is not internal"
  if grep -qx "$n" <<< "$gw_nets"; then fail "gateway shares network ${n} with db"; fi
done <<< "$db_nets"
[[ -z "$(docker port "$db_id")" && -z "$(docker port "$api_id")" ]] || fail "db or api publishes a host port"
gw_ports="$(docker port "$gw_id")"
[[ "$gw_ports" == "8080/tcp -> 127.0.0.1:${PORT}" ]] || fail "gateway host ports unexpected: ${gw_ports}"
echo "PASS [5a]: api runs as uid 10001; db is only on internal networks not shared with gateway; only gateway publishes 127.0.0.1:${PORT}."

# 記録に失敗したら応答しない：記録への追記権限を一時的に外し、承諾済みの詳細を要求する
before_fc="$(psql_value "SELECT count(*) FROM disclosure_logs;")"
# 権限を外している間に中断・失敗しても、終了時に必ず追記の権限を戻す（戻さないと詳細 API が 500 のままになる）
restore_insert_grant() {
  docker compose exec -T db psql -U postgres -d lab_portal -t -A -c "GRANT INSERT ON disclosure_logs TO lab_app;" > /dev/null 2>&1 \
    || echo "WARN: could not restore INSERT on disclosure_logs; run: docker compose down -v" >&2
}
trap 'restore_insert_grant; rm -rf "$TMP_DIR"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
psql_value "REVOKE INSERT ON disclosure_logs FROM lab_app;" > /dev/null
fc_st="$(curl -s -o "$TMP_DIR/fc.body" -w '%{http_code}' -m 5 -H "Authorization: Bearer tok_company_alpha" "${BASE_URL}/api/portal/students/ST-2701" || true)"
psql_value "GRANT INSERT ON disclosure_logs TO lab_app;" > /dev/null
trap 'rm -rf "$TMP_DIR"' EXIT
trap - INT TERM
after_fc="$(psql_value "SELECT count(*) FROM disclosure_logs;")"
[[ "$fc_st" == "500" ]] || fail "expected 500 when the disclosure record cannot be written, got ${fc_st}"
[[ "$before_fc" == "$after_fc" ]] || fail "disclosure_logs changed while INSERT was revoked (${before_fc} -> ${after_fc})"
PYTHONPATH="$TMP_DIR" python3 - "$TMP_DIR/fc.body" <<'PY' || fail "response body carried personal data although the record failed"
import pathlib, sys
from pii import STUDENTS, EMAIL_RE, leaked
body = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
if leaked(body, sorted(STUDENTS)) or EMAIL_RE.search(body):
    sys.exit(1)
PY
ok_st="$(curl -s -o /dev/null -w '%{http_code}' -m 5 -H "Authorization: Bearer tok_company_alpha" "${BASE_URL}/api/portal/students/ST-2701")"
[[ "$ok_st" == "200" ]] || fail "detail did not recover after restoring INSERT (got ${ok_st})"
echo "PASS [5b]: when the disclosure record cannot be written, the detail API returns 500 without contact data (fail-closed), and recovers afterwards."

echo "ALL FIXED VERIFICATION CHECKS PASSED"
