from fastapi.testclient import TestClient

from kopiboard.web import create_app


def test_search_api_and_local_protections(make_engine):
    e = make_engine("mac")
    e.ingest_local_text("terraform plan -out tfplan")
    c = TestClient(create_app(e))
    res = c.get("/api/search", params={"q": "terraform"}).json()
    assert res["results"][0]["content"].startswith("terraform")

    # DNS-rebinding style request with a foreign Host header
    assert c.get("/api/search", headers={"host": "evil.example:8765"}).status_code == 403
    # writes without the custom header (what a cross-site form post would look like)
    item_id = res["results"][0]["id"]
    assert c.post(f"/api/items/{item_id}/pin").status_code == 403
    assert c.post(f"/api/items/{item_id}/pin", headers={"x-kopiboard": "1"}).status_code == 200


def test_masked_items_cannot_be_copied_back(make_engine):
    e = make_engine("mac")
    e.settings.store_secrets = True
    r = e.ingest_local_text("password=Sup3rS3cretValue!")
    c = TestClient(create_app(e))
    assert c.post(f"/api/items/{r.item.id}/copy", headers={"x-kopiboard": "1"}).status_code == 400


def test_index_served(make_engine):
    c = TestClient(create_app(make_engine("mac")))
    assert "kopiboard" in c.get("/").text
