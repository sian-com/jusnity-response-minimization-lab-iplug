-- 教材用の架空データベース初期化スクリプト（solution：最小権限・追記専用の開示記録）
-- 実在の人物・企業・学校・認証情報は一切含まない

CREATE ROLE lab_app WITH
    LOGIN
    PASSWORD 'lab_app_demo_pass'
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOINHERIT
    NOREPLICATION
    NOBYPASSRLS;

REVOKE ALL ON DATABASE lab_portal FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

GRANT CONNECT ON DATABASE lab_portal TO lab_app;
GRANT USAGE ON SCHEMA public TO lab_app;

-- 企業ユーザー（デモ用の固定トークン）
CREATE TABLE portal_companies (
    company_id INTEGER PRIMARY KEY,
    api_token TEXT NOT NULL UNIQUE,
    company_name TEXT NOT NULL
);

INSERT INTO portal_companies (company_id, api_token, company_name) VALUES
    (1, 'tok_company_alpha', '架空教材企業A'),
    (2, 'tok_company_bravo', '架空教材企業B'),
    (3, 'tok_company_charlie', '架空教材企業C');

-- 学生プロフィール（企業の検索対象）
--   公開項目：student_code, grad_year, major_field, skill_tags, area
--   承諾前は企業に開示しない項目：last_name, first_name, login_id（メールアドレス）
CREATE TABLE lab_students (
    student_code TEXT PRIMARY KEY,
    grad_year INTEGER NOT NULL,
    major_field TEXT NOT NULL,
    skill_tags TEXT NOT NULL,
    area TEXT NOT NULL,
    searchable BOOLEAN NOT NULL DEFAULT TRUE,
    last_name TEXT NOT NULL,
    first_name TEXT NOT NULL,
    login_id TEXT NOT NULL
);

INSERT INTO lab_students (student_code, grad_year, major_field, skill_tags, area, searchable, last_name, first_name, login_id) VALUES
    ('ST-2701', 2027, '情報系（架空サンプル大学）', 'Python, データ分析', '東京都サンプル区', TRUE, '山田', '太郎', 'taro.yamada@example.invalid'),
    ('ST-2702', 2027, '経済系（架空サンプル大学）', '統計, 表計算', '東京都サンプル区', TRUE, '佐藤', '花子', 'hanako.sato@example.invalid'),
    ('ST-2703', 2027, '機械系（架空サンプル工科大学）', 'CAD, 組込み', '架空県サンプル市', TRUE, '渡辺', '健太', 'kenta.watanabe@example.invalid'),
    ('ST-2801', 2028, '情報系（架空サンプル工科大学）', 'TypeScript, UI設計', '架空県サンプル市', TRUE, '鈴木', '一郎', 'ichiro.suzuki@example.invalid'),
    ('ST-2802', 2028, '文学系（架空サンプル大学）', '編集, 翻訳', '東京都サンプル区', TRUE, '伊藤', '美咲', 'misaki.ito@example.invalid');

-- オファーと学生の承諾状態（企業ごと）
CREATE TABLE lab_offers (
    company_id INTEGER NOT NULL REFERENCES portal_companies(company_id),
    student_code TEXT NOT NULL REFERENCES lab_students(student_code),
    offer_status TEXT NOT NULL CHECK (offer_status IN ('pending', 'accepted', 'declined')),
    PRIMARY KEY (company_id, student_code)
);

INSERT INTO lab_offers (company_id, student_code, offer_status) VALUES
    (1, 'ST-2701', 'accepted'),
    (1, 'ST-2702', 'pending'),
    (2, 'ST-2702', 'declined'),
    (2, 'ST-2801', 'accepted'),
    (3, 'ST-2703', 'pending');

-- 連絡先（氏名・メールアドレス）を企業に返した記録。値そのものは入れない
CREATE TABLE disclosure_logs (
    log_id SERIAL PRIMARY KEY,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    company_id INTEGER,
    student_code TEXT NOT NULL,
    endpoint_kind TEXT NOT NULL,
    disclosed_fields TEXT NOT NULL DEFAULT ''
        CHECK (disclosed_fields IN ('', 'last_name,first_name,login_id')),
    decision TEXT NOT NULL
        CHECK (decision IN ('disclosed', 'withheld_no_consent', 'denied_unauthenticated', 'not_found')),
    CHECK (student_code = '(invalid)' OR student_code ~ '^ST-[0-9]{4}$')
);

GRANT SELECT ON portal_companies, lab_students, lab_offers TO lab_app;
-- 記録はアプリから追記だけできる（読む・書き換える・消すことはできない）
GRANT INSERT ON disclosure_logs TO lab_app;
GRANT USAGE ON SEQUENCE disclosure_logs_log_id_seq TO lab_app;
