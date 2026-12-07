from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.hosted import router


def test_snapshot_collects_book_views_without_requesting_host_header():
    app = FastAPI()
    app.include_router(router)

    @app.get("/api/trading/positions/recent-trades")
    def recent_trades(book: str | None = None, limit: int = 50):
        return {"book": book, "limit": limit}

    client = TestClient(app)
    response = client.get("/api/hosted/snapshot", headers={"Host": "external.invalid"})
    assert response.status_code == 200
    bundle = response.json()
    path = "/api/trading/positions/recent-trades"
    for book in ("main", "crypto", "tradflow"):
        assert bundle["responses"][f"{path}?book={book}&limit=500"] == {"book": book, "limit": 500}
    assert bundle["failed"] == []
    assert "/api/hosted/snapshot" not in bundle["responses"]
