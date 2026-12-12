"""End-to-end API tests for the dataset + analytics + export routes."""

from __future__ import annotations

import csv
import io
import sqlite3

import pytest


def test_health(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["version"]
    assert isinstance(body["datasets"], int)


def test_list_and_get_dataset(client, seeded_dataset):
    listed = client.get("/api/datasets").json()["datasets"]
    ids = [d["id"] for d in listed]
    assert seeded_dataset["id"] in ids

    one = client.get(f"/api/datasets/{seeded_dataset['id']}")
    assert one.status_code == 200
    meta = one.json()
    assert meta["row_count"] == seeded_dataset["row_count"]
    assert meta["date_min"] == seeded_dataset["date_min"]
    assert "revenue" in meta["columns"]


def test_unknown_dataset_is_404(client):
    assert client.get("/api/datasets/nope1234").status_code == 404
    assert client.get("/api/datasets/nope1234/filters").status_code == 404
    assert client.delete("/api/datasets/nope1234").status_code == 404
    assert (
        client.post("/api/datasets/nope1234/query", json={}).status_code == 404
    )


def test_preview(client, seeded_dataset):
    body = client.get(f"/api/datasets/{seeded_dataset['id']}/preview?limit=5").json()
    assert body["row_count"] == seeded_dataset["row_count"]
    assert len(body["rows"]) == 5
    assert len(body["columns"]) == len(body["rows"][0])


def test_filter_options(client, seeded_dataset):
    body = client.get(f"/api/datasets/{seeded_dataset['id']}/filters").json()
    assert body["date_min"] == seeded_dataset["date_min"]
    assert body["date_max"] == seeded_dataset["date_max"]
    assert set(body["regions"]) == {"North", "South", "West"}
    assert len(body["products"]) == 6
    assert body["categories"] == sorted(body["categories"])


def test_query_full_payload(client, seeded_dataset):
    resp = client.post(f"/api/datasets/{seeded_dataset['id']}/query", json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["row_count"] == seeded_dataset["row_count"]
    assert body["kpis"]["orders"] > 0
    assert body["kpis"]["revenue"] > 0
    assert body["kpis"]["margin"] == pytest.approx(
        body["kpis"]["profit"] / body["kpis"]["revenue"], abs=5e-5
    )
    assert len(body["weekday"]) == 7
    assert len(body["top_products"]) <= 10
    assert body["table"]["total"] == body["row_count"]
    assert len(body["table"]["rows"]) <= 200
    assert body["heatmap"]["data"]
    assert 4 <= len(body["insights"]) <= 6
    assert body["trend"] == sorted(body["trend"], key=lambda p: p["period"])

    trend_revenue = sum(p["revenue"] for p in body["trend"])
    assert trend_revenue == pytest.approx(body["kpis"]["revenue"], rel=1e-6)


def test_query_filters(client, seeded_dataset):
    dataset_id = seeded_dataset["id"]
    filtered = client.post(
        f"/api/datasets/{dataset_id}/query",
        json={"regions": ["North"], "granularity": "week"},
    ).json()

    expected = sum(r["revenue"] for r in seeded_dataset["rows"] if r["region"] == "North")
    assert filtered["kpis"]["revenue"] == pytest.approx(expected, rel=1e-6)
    assert filtered["row_count"] < seeded_dataset["row_count"]
    assert filtered["filters"]["granularity"] == "week"

    searched = client.post(
        f"/api/datasets/{dataset_id}/query", json={"search": "aurora"}
    ).json()
    assert searched["row_count"] > 0
    assert all("Aurora" in p["product"] for p in searched["top_products"])


def test_query_rejects_bad_granularity(client, seeded_dataset):
    resp = client.post(
        f"/api/datasets/{seeded_dataset['id']}/query",
        json={"granularity": "fortnight"},
    )
    assert resp.status_code == 422


def test_export_csv(client, seeded_dataset):
    resp = client.get(f"/api/datasets/{seeded_dataset['id']}/export?regions=North")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]
    assert "attachment" in resp.headers["content-disposition"]

    text = resp.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    header, data = rows[0], rows[1:]
    assert header[0] == "order_date"
    assert len(data) == sum(1 for r in seeded_dataset["rows"] if r["region"] == "North")


def test_upload_csv_roundtrip(client):
    csv_bytes = (
        "Order Date,Order ID,Item,Qty,Unit Price,Discount,Sales,Region\n"
        "2025-01-05,A-1,Widget,2,500,10%,900,North\n"
        "2025-01-06,A-2,Widget,1,500,0,500,South\n"
    ).encode("utf-8-sig")
    resp = client.post(
        "/api/datasets/upload",
        files={"file": ("tiny.csv", csv_bytes, "text/csv")},
        data={"name": "Tiny Upload", "currency": "INR"},
    )
    assert resp.status_code == 201, resp.text
    meta = resp.json()
    assert meta["name"] == "Tiny Upload"
    assert meta["row_count"] == 2

    payload = client.post(f"/api/datasets/{meta['id']}/query", json={}).json()
    assert payload["kpis"]["revenue"] == pytest.approx(1400.0)
    assert payload["kpis"]["units"] == 3

    assert client.delete(f"/api/datasets/{meta['id']}").json()["deleted"] is True
    assert client.get(f"/api/datasets/{meta['id']}").status_code == 404


def test_upload_rejects_bad_extension(client):
    resp = client.post(
        "/api/datasets/upload",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert resp.status_code == 400


def test_import_from_sqlite(client, tmp_path):
    db_file = tmp_path / "source.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE sales (sale_date TEXT, item TEXT, amount REAL)")
    conn.executemany(
        "INSERT INTO sales VALUES (?,?,?)",
        [("2025-03-01", "Alpha", 1000.0), ("2025-03-02", "Beta", 2500.0)],
    )
    conn.commit()
    conn.close()

    resp = client.post(
        "/api/datasets/import",
        json={
            "name": "From SQLite",
            "kind": "sqlite",
            "connection": str(db_file),
            "table": "sales",
        },
    )
    assert resp.status_code == 201, resp.text
    meta = resp.json()
    assert meta["row_count"] == 2
    assert meta["source"] == "sqlite"
    client.delete(f"/api/datasets/{meta['id']}")


def test_demo_dataset_is_idempotent(client):
    first = client.post("/api/datasets/demo")
    if first.status_code != 200:
        pytest.skip(f"demo data not generated yet: {first.text}")
    assert first.json()["row_count"] > 1000
    second = client.post("/api/datasets/demo")
    assert second.json()["id"] == first.json()["id"]
