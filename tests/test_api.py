"""The HTTP API against a real Postgres (TEST_DATABASE_URL)."""

import json
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from lode.api.app import create_app
from lode.etl.load import SCHEMA
from lode.model.score import CITY_SCORES, MAIN_ESTABLISHMENT

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

METRICS = {
    "chosen": "logistic",
    "holdout": {
        "logistic": {
            "base_rate": 0.009,
            "pr_auc": 0.176,
            "roc_auc": 0.91,
            "precision_at_100": 0.28,
            "lift_at_10pct": 7.8,
        }
    },
    "holdout_pr_auc_interval": {"logistic": [0.135, 0.233]},
}


@pytest.fixture
def db():
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute(SCHEMA.read_text())
        conn.execute(
            "truncate site_check, company_score, city_score, score_info, public_contract, "
            "pncp_info, establishment, company, municipality, municipality_ibge, cnae, load_info"
        )
        yield conn


@pytest.fixture
def client():
    with TestClient(create_app(URL, ["http://localhost:3000"])) as client:
        yield client


def load_meta(conn):
    conn.execute(
        "insert into load_info (month, companies, establishments, rows_read) "
        "values ('2026-10', 3, 3, '{}')"
    )
    conn.execute(
        "insert into pncp_info (period_start, period_end, contracts_read, contracts_kept) "
        "values ('2025-11-01', '2026-10-31', 100, 10)"
    )
    conn.execute(
        "insert into score_info (cutoff, model_version, model, companies, metrics) "
        "values ('2026-11-01', 'abc123', 'LogisticRegression', 3, %s)",
        (json.dumps(METRICS),),
    )


def test_health(db, client):
    assert client.get("/health").json() == {"status": "ok"}


def test_meta_before_scoring_says_so(db, client):
    response = client.get("/meta")
    assert response.status_code == 503


def test_meta_tells_where_the_data_comes_from_and_how_good_the_model_is(db, client):
    load_meta(db)
    meta = client.get("/meta").json()
    assert meta["receita_month"] == "2026-10"
    assert (meta["contracts_from"], meta["contracts_to"]) == ("2025-11-01", "2026-10-31")
    assert meta["score_cutoff"] == "2026-11-01" and meta["companies"] == 3
    assert meta["model_version"] == "abc123"
    assert meta["holdout"] == {
        "pr_auc": 0.176,
        "pr_auc_interval": [0.135, 0.233],
        "precision_at_100": 0.28,
        "lift_at_10pct": 7.8,
        "base_rate": 0.009,
    }


def test_docs_are_published(db, client):
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/health", "/meta"} <= set(paths)


def load_companies(conn):
    """Three scored companies. B's headquarters is in another state: its São Paulo branch, the
    only establishment we have, stands for it."""
    conn.execute("insert into municipality values ('7107', 'SAO PAULO'), ('6291', 'CAMPINAS')")
    conn.execute("insert into municipality_ibge values ('7107', '3550308', 'São Paulo')")
    for cnpj, name, size, email in [
        ("11111111", "ALFA SOFTWARE LTDA", "05", "contato@alfa.example"),
        ("22222222", "BETA SISTEMAS LTDA", "01", None),
        ("33333333", "GAMA DADOS LTDA", "01", "gama@example.com"),
    ]:
        conn.execute(
            "insert into company (cnpj_basico, legal_name, legal_nature, capital, size_code, "
            "is_simples, is_mei, partners, partners_person, partners_company, "
            "partners_foreign) values (%s, %s, '2062', 1000, %s, false, false, 1, 1, 0, 0)",
            (cnpj, name, size),
        )
        conn.execute(
            "insert into establishment (cnpj, cnpj_basico, is_headquarters, trade_name, "
            "opened_on, cnae_main, cnaes_secondary, uf, municipality_code, phone1, email) "
            "values (%s, %s, %s, %s, '2015-01-01', '6201501', '{}', 'SP', %s, '1199999999', %s)",
            (
                cnpj + "000100",
                cnpj,
                cnpj != "22222222",
                f"{name.split()[0]} TECH",
                "6291" if cnpj == "33333333" else "7107",
                email,
            ),
        )
    conn.execute(
        "insert into company_score (cnpj_basico, score, rank, reasons) values "
        "('11111111', 0.9, 1, '{\"capital\": 2.0}'), "
        "('33333333', 0.2, 2, '{\"capital\": 0.5}'), "
        "('22222222', 0.01, 3, '{\"capital\": -1.0}')"
    )
    conn.execute(MAIN_ESTABLISHMENT)  # as the score command does
    conn.execute(CITY_SCORES)


def test_companies_come_by_rank_without_contact_data(db, client):
    load_companies(db)
    page = client.get("/companies").json()
    assert page["total"] == 3
    assert [c["cnpj_basico"] for c in page["items"]] == ["11111111", "33333333", "22222222"]
    first = page["items"][0]
    assert first["size"] == "other" and first["municipality"] == "São Paulo"  # official name
    assert first["trade_name"] == "ALFA TECH"
    assert not {"email", "phone1", "phone2"} & set(first)
    assert page["items"][2]["municipality"] == "São Paulo"  # branch stands for the company
    assert page["items"][1]["municipality"] == "CAMPINAS"  # no IBGE match: Receita name


def test_companies_filters(db, client):
    load_companies(db)

    def ids(**params):
        return [c["cnpj_basico"] for c in client.get("/companies", params=params).json()["items"]]

    assert ids(size="micro") == ["33333333", "22222222"]
    assert ids(municipality="6291") == ["33333333"]
    assert ids(min_score=0.5) == ["11111111"]
    assert ids(q="beta") == ["22222222"]
    assert ids(q="gama tech") == ["33333333"]  # trade name


def test_companies_pagination(db, client):
    load_companies(db)
    page = client.get("/companies", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 3 and [c["rank"] for c in page["items"]] == [2]
    past_the_end = client.get("/companies", params={"offset": 10}).json()
    assert past_the_end["total"] == 3 and past_the_end["items"] == []
    assert client.get("/companies", params={"limit": 101}).status_code == 422


def test_company_detail_explains_the_score(db, client):
    load_companies(db)
    db.execute("insert into cnae values ('6201501', 'Desenvolvimento de programas sob encomenda')")
    db.execute(
        "update company_score set reasons = %s where cnpj_basico = '11111111'",
        ('{"capital": 2.0, "age_years": -0.4, "size_code": 0.7}',),
    )
    db.execute(
        "insert into public_contract (id, cnpj, cnpj_basico, value, published_at) values "
        "('a', '11111111000100', '11111111', 1000.50, '2026-01-10'), "
        "('b', '11111111000100', '11111111', 2000, '2026-05-02 14:00')"
    )
    detail = client.get("/companies/11111111").json()
    assert detail["legal_name"] == "ALFA SOFTWARE LTDA" and detail["rank"] == 1
    assert detail["main_activity_name"] == "Desenvolvimento de programas sob encomenda"
    assert detail["establishments"] == 1 and detail["opened_on"] == "2015-01-01"
    assert detail["public_contracts"] == {
        "count": 2,
        "total_value": 3000.5,
        "last_published": "2026-05-02",
    }
    assert detail["reasons"] == [  # largest effect first, in either direction
        {"feature": "capital", "contribution": 2.0},
        {"feature": "size_code", "contribution": 0.7},
        {"feature": "age_years", "contribution": -0.4},
    ]
    assert not {"email", "phone1", "phone2"} & set(detail)


def test_company_detail_without_contracts(db, client):
    load_companies(db)
    detail = client.get("/companies/22222222").json()
    assert detail["public_contracts"] == {"count": 0, "total_value": None, "last_published": None}


def test_unknown_or_malformed_company(db, client):
    load_companies(db)
    assert client.get("/companies/99999999").status_code == 404
    assert client.get("/companies/1234").status_code == 422


def test_municipalities_sum_the_probabilities(db, client):
    load_companies(db)
    cities = client.get("/municipalities").json()
    assert [(c["municipality"], c["ibge_code"]) for c in cities] == [
        ("São Paulo", "3550308"),
        ("CAMPINAS", None),
    ]
    sao_paulo = cities[0]
    assert sao_paulo["companies"] == 2
    assert sao_paulo["expected_winners"] == pytest.approx(0.91)  # 0.9 + 0.01
    assert sao_paulo["mean_score"] == pytest.approx(0.455)
    assert (sao_paulo["best_cnpj_basico"], sao_paulo["best_score"]) == ("11111111", 0.9)
    micro = client.get("/municipalities", params={"size": "micro"}).json()
    assert [(c["municipality"], c["companies"]) for c in micro] == [
        ("CAMPINAS", 1),
        ("São Paulo", 1),
    ]


def test_only_the_web_app_may_call_from_a_browser(db, client):
    allowed = client.get("/health", headers={"Origin": "http://localhost:3000"})
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    other = client.get("/health", headers={"Origin": "https://example.com"})
    assert "access-control-allow-origin" not in other.headers


def test_company_detail_shows_the_checked_website(db, client):
    load_companies(db)
    db.execute(
        "insert into site_check (cnpj_basico, domain, url, readable, page_company, "
        "is_company_site, public_sector, what_it_does, what_it_does_pt, evidence, model, "
        "prompt_version) values "
        "('11111111', 'alfa.com.br', 'https://alfa.com.br', true, 'Alfa', 'yes', 'yes', "
        "'ERP for city halls.', 'ERP para prefeituras.', 'clientes: prefeituras', "
        "'gpt-oss', 'v1'), "
        "('33333333', 'contabil.com.br', 'https://contabil.com.br', true, 'Contabil', 'no', "
        "'unclear', 'Accounting.', 'Contabilidade.', 'Contabil Assessoria', 'gpt-oss', 'v1')"
    )
    assert client.get("/companies/11111111").json()["website"] == {
        "url": "https://alfa.com.br",
        "domain": "alfa.com.br",
        "verified": True,
        "what_it_does": "ERP for city halls.",
        "what_it_does_pt": "ERP para prefeituras.",
        "public_sector_evidence": "clientes: prefeituras",
    }
    # someone else's site: no summary and no public-sector quote leak into the company's page
    assert client.get("/companies/33333333").json()["website"] == {
        "url": "https://contabil.com.br",
        "domain": "contabil.com.br",
        "verified": False,
        "what_it_does": None,
        "what_it_does_pt": None,
        "public_sector_evidence": None,
    }
    assert client.get("/companies/22222222").json()["website"] is None  # never checked


def test_answers_may_be_cached_but_health_may_not(db, client):
    load_companies(db)
    cache = client.get("/companies").headers["cache-control"]
    assert "s-maxage" in cache and "stale-while-revalidate" in cache
    assert "cache-control" not in client.get("/health").headers
    assert "cache-control" not in client.get("/companies/99999999").headers  # errors are not
