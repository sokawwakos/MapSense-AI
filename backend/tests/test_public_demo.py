from fastapi.testclient import TestClient
from app.main import app
from app.spatial import maps_store
from app.spatial.accessible import PROFILES, transform_map


def test_public_library():
    with TestClient(app) as client:
        for url in ("/api/health", "/api/maps", "/api/maps/DEMO01"):
            assert client.get(url).status_code == 200
    doc = maps_store.get_map("DEMO01")
    assert not doc.is_real_place
    assert len(doc.connectors) == 3
    for profile in PROFILES:
        assert transform_map(doc, profile).counts["spaces"] == 4
