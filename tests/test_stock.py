from app.extensions import db
from app.models import StockItem
from sqlalchemy import func


def add_stock(client, name="Mutton", unit="kg", quantity="10", low_level="4"):
    return client.post("/stock/", data={
        "name": name,
        "unit": unit,
        "quantity": quantity,
        "low_level": low_level,
    })


def test_duplicate_stock_name_is_refused_ignoring_case(client, login, app):
    login("admin")
    assert add_stock(client).status_code == 302

    response = add_stock(client, name="mutton")

    assert response.status_code == 200
    assert b"already exists" in response.data
    with app.app_context():
        assert db.session.scalar(db.select(func.count()).select_from(StockItem)) == 1
