"""教材用の架空ポータル（企業向けの学生検索）。実在のサービスの実装を写したものではない。"""
import html
import json
import os
import pathlib
from typing import Optional

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse

DATABASE_URL = os.environ["DATABASE_URL"]
SERVICE_ID = "jusnity-response-minimization-lab"
PORTAL_SETTINGS = json.loads((pathlib.Path(__file__).parent / "portal_settings.json").read_text(encoding="utf-8"))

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


def authenticate_company(authorization: Optional[str]) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="authentication_required")
    token = authorization.removeprefix("Bearer ").strip()
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT company_id, company_name FROM portal_companies WHERE api_token = %s", (token,))
        company = cur.fetchone()
    if not company:
        raise HTTPException(status_code=401, detail="authentication_required")
    return company


def char_code(text: str) -> str:
    # 教材の仮定：氏名を「文字コード」（UTF-8 のバイト列の16進表記）にして送る。
    # 画面には出ないが、変換すれば誰でも読める（暗号化でもマスクでもない）。
    return text.encode("utf-8").hex().upper()


def fetch_searchable_students() -> list[dict]:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM lab_students WHERE searchable ORDER BY student_code")
        return cur.fetchall()


def build_search_item(row: dict) -> dict:
    # 不具合1（通信データへの余分な項目の混入）：
    # 画面のカードに出す項目（search_card_fields）とは別に、設定ファイルの search_response_fields を
    # そのまま通信データに入れている。設定に氏名の文字コードとログインID（メールアドレス）が残っており、
    # オファーを承諾していない学生の分まで、すべての企業に送られる。
    item = {}
    for field in PORTAL_SETTINGS["search_response_fields"]:
        if field == "last_name_code":
            item[field] = char_code(row["last_name"])
        elif field == "first_name_code":
            item[field] = char_code(row["first_name"])
        else:
            item[field] = row[field]
    return item


@app.get("/ready")
def ready():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) AS cnt FROM lab_students")
        cnt = cur.fetchone()["cnt"]
    return {"status": "ok", "service": SERVICE_ID, "variant": "vulnerable-main", "students_seeded": cnt}


@app.get("/portal/search", response_class=HTMLResponse)
def search_page(authorization: Optional[str] = Header(default=None)):
    authenticate_company(authorization)
    rows = fetch_searchable_students()
    cards = []
    for r in rows:
        visible = " / ".join(html.escape(str(r[f])) for f in PORTAL_SETTINGS["search_card_fields"])
        cards.append(f"<li data-code='{html.escape(r['student_code'])}'>{visible}</li>")
    page_data = safe_html_json({"items": [build_search_item(r) for r in rows]})
    body = (
        "<!doctype html><html lang='ja'><head><meta charset='utf-8'>"
        "<title>学生を探す（デモ）</title></head><body>"
        "<h1>学生を探す</h1>"
        f"<ul id='cards'>{''.join(cards)}</ul>"
        f"<script id='portal-data' type='application/json'>{page_data}</script>"
        "</body></html>"
    )
    return HTMLResponse(content=body)


@app.get("/api/portal/search")
def search_api(authorization: Optional[str] = Header(default=None)):
    authenticate_company(authorization)
    items = [build_search_item(r) for r in fetch_searchable_students()]
    return {"count": len(items), "items": items}


@app.get("/api/portal/students/{student_code}")
def student_detail(student_code: str, authorization: Optional[str] = Header(default=None)):
    # 不具合2（承諾状態による項目の出し分けが画面側だけ）：
    # contact_visible は画面で連絡先欄を出すかどうかの目印に使っているだけで、
    # 応答そのものには承諾の有無にかかわらず氏名とメールアドレスを入れている。
    # 不具合4（記録なし）：誰にどの学生の連絡先を返したかを disclosure_logs に残していない。
    company = authenticate_company(authorization)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM lab_students WHERE student_code = %s AND searchable", (student_code,))
        student = cur.fetchone()
        if not student:
            raise HTTPException(status_code=404, detail="student_not_found")
        cur.execute(
            "SELECT offer_status FROM lab_offers WHERE company_id = %s AND student_code = %s",
            (company["company_id"], student_code),
        )
        offer = cur.fetchone()
    offer_status = offer["offer_status"] if offer else None
    student.pop("searchable", None)
    return {"student": student, "offer_status": offer_status, "contact_visible": offer_status == "accepted"}
