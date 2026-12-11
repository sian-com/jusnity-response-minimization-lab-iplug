"""教材用の架空ポータル（企業向けの学生検索）の修正版。実在のサービスの実装を写したものではない。

修正の要点
- 層1：一覧（埋め込み JSON・検索 API）は公開項目だけを SELECT して返す。設定ファイルに公開項目以外が
        書かれていたら起動しない（設定の誤りをコード側で止める）。
- 層2：詳細 API は、その企業のオファーを学生が承諾しているときだけ氏名とメールアドレスを返す。
- 層4：詳細 API で連絡先を返した／返さなかった／拒否したことを、値を入れずに disclosure_logs へ記録する
        （記録に失敗したら応答しない）。
"""
import html
import json
import os
import pathlib
import re
from typing import Optional

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

DATABASE_URL = os.environ["DATABASE_URL"]
SERVICE_ID = "jusnity-response-minimization-lab"

# 企業に返してよい項目（承諾の前後を問わない）と、承諾後だけ返す連絡先項目
PUBLIC_FIELDS = ("student_code", "grad_year", "major_field", "skill_tags", "area")
CONTACT_FIELDS = ("last_name", "first_name", "login_id")
STUDENT_CODE_RE = re.compile(r"^ST-\d{4}$")
NO_STORE = {"Cache-Control": "no-store"}


def validate_settings(settings: dict) -> dict:
    """設定ファイルの項目が公開項目の範囲を超えていたら例外にする（起動を止める）。"""
    for key in ("search_card_fields", "search_response_fields"):
        fields = settings.get(key)
        if not isinstance(fields, list) or not fields:
            raise ValueError(f"{key} must be a non-empty list")
        extra = [f for f in fields if f not in PUBLIC_FIELDS]
        if extra:
            raise ValueError(f"{key} contains non-public fields: {extra}")
    if "student_code" not in settings["search_response_fields"]:
        raise ValueError("search_response_fields must contain student_code")
    return settings


PORTAL_SETTINGS = validate_settings(
    json.loads((pathlib.Path(__file__).parent / "portal_settings.json").read_text(encoding="utf-8"))
)
# 列名は上の許可リストを通ったものだけ（SQL に入れても安全）
RESPONSE_FIELDS = tuple(f for f in PUBLIC_FIELDS if f in PORTAL_SETTINGS["search_response_fields"])
CARD_FIELDS = tuple(f for f in PUBLIC_FIELDS if f in PORTAL_SETTINGS["search_card_fields"])

app = FastAPI(title="Demo Offer Portal Lab", docs_url=None, redoc_url=None, openapi_url=None)


def safe_html_json(data) -> str:
    return (
        json.dumps(data, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def get_conn():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def find_company(authorization: Optional[str]) -> Optional[dict]:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        return None
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT company_id FROM portal_companies WHERE api_token = %s", (token,))
        return cur.fetchone()


def unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="authentication_required", headers=NO_STORE)


def fetch_public_students() -> list[dict]:
    cols = ", ".join(sorted(set(RESPONSE_FIELDS) | set(CARD_FIELDS), key=PUBLIC_FIELDS.index))
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {cols} FROM lab_students WHERE searchable ORDER BY student_code")
        return cur.fetchall()


def public_item(row: dict) -> dict:
    return {f: row[f] for f in RESPONSE_FIELDS}


def write_log(conn, company_id, student_ref: str, disclosed_fields: str, decision: str) -> None:
    conn.execute(
        "INSERT INTO disclosure_logs (company_id, student_code, endpoint_kind, disclosed_fields, decision) "
        "VALUES (%s, %s, 'student_detail', %s, %s)",
        (company_id, student_ref, disclosed_fields, decision),
    )


@app.get("/ready")
def ready():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) AS cnt FROM lab_students")
        cnt = cur.fetchone()["cnt"]
    return {"status": "ok", "service": SERVICE_ID, "variant": "hardened-solution", "students_seeded": cnt}


@app.get("/portal/search", response_class=HTMLResponse)
def search_page(authorization: Optional[str] = Header(default=None)):
    if not find_company(authorization):
        raise unauthorized()
    rows = fetch_public_students()
    cards = []
    for r in rows:
        visible = " / ".join(html.escape(str(r[f])) for f in CARD_FIELDS)
        cards.append(f"<li data-code='{html.escape(r['student_code'])}'>{visible}</li>")
    page_data = safe_html_json({"items": [public_item(r) for r in rows]})
    body = (
        "<!doctype html><html lang='ja'><head><meta charset='utf-8'>"
        "<title>学生を探す（デモ）</title></head><body>"
        "<h1>学生を探す</h1>"
        f"<ul id='cards'>{''.join(cards)}</ul>"
        f"<script id='portal-data' type='application/json'>{page_data}</script>"
        "</body></html>"
    )
    return HTMLResponse(content=body, headers=NO_STORE)


@app.get("/api/portal/search")
def search_api(authorization: Optional[str] = Header(default=None)):
    if not find_company(authorization):
        raise unauthorized()
    items = [public_item(r) for r in fetch_public_students()]
    return JSONResponse({"count": len(items), "items": items}, headers=NO_STORE)


@app.get("/api/portal/students/{student_code}")
def student_detail(student_code: str, authorization: Optional[str] = Header(default=None)):
    student_ref = student_code if STUDENT_CODE_RE.fullmatch(student_code) else "(invalid)"
    company = find_company(authorization)
    with get_conn() as conn:
        if not company:
            write_log(conn, None, student_ref, "", "denied_unauthenticated")
            conn.commit()
            raise unauthorized()
        cid = company["company_id"]
        student = None
        if student_ref != "(invalid)":
            cols = ", ".join(PUBLIC_FIELDS + CONTACT_FIELDS)
            student = conn.execute(
                f"SELECT {cols} FROM lab_students WHERE student_code = %s AND searchable", (student_ref,)
            ).fetchone()
        if not student:
            write_log(conn, cid, student_ref, "", "not_found")
            conn.commit()
            raise HTTPException(status_code=404, detail="student_not_found", headers=NO_STORE)
        offer = conn.execute(
            "SELECT offer_status FROM lab_offers WHERE company_id = %s AND student_code = %s",
            (cid, student_ref),
        ).fetchone()
        offer_status = offer["offer_status"] if offer else None
        consented = offer_status == "accepted"
        fields = PUBLIC_FIELDS + CONTACT_FIELDS if consented else PUBLIC_FIELDS
        payload = {
            "student": {f: student[f] for f in fields},
            "offer_status": offer_status,
            "contact_visible": consented,
        }
        # 応答を組み立て終えてから記録し、記録に失敗したら応答しない（例外で 500）
        write_log(
            conn, cid, student_ref,
            ",".join(CONTACT_FIELDS) if consented else "",
            "disclosed" if consented else "withheld_no_consent",
        )
        conn.commit()
    return JSONResponse(payload, headers=NO_STORE)
