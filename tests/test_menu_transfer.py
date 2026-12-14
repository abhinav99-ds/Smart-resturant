import json
import zipfile

from app.extensions import db
from app.models import Category, MenuItem, Restaurant, RestaurantSettings
from scripts.menu_transfer import export_menu_archive, import_menu_archive


def test_menu_transfer_exports_only_menu_data_and_imports_it(app, tmp_path):
    archive_path = tmp_path / "menu-transfer.zip"
    with app.app_context():
        restaurant = db.session.scalar(db.select(Restaurant))
        category = Category(
            restaurant_id=restaurant.id,
            name="Lunch",
            sort_order=2,
            is_active=True,
        )
        db.session.add(category)
        db.session.flush()
        db.session.add(MenuItem(
            restaurant_id=restaurant.id,
            category_id=category.id,
            name="Veg Momo",
            description="Steamed dumplings",
            price_paisa=15000,
            is_available=True,
            is_deleted=False,
            sort_order=3,
        ))
        db.session.commit()

        counts = export_menu_archive(archive_path, restaurant.slug)
        assert counts == (1, 1, 0)

    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("menu.json"))
    assert manifest["categories"] == [
        {"name": "Lunch", "sort_order": 2, "is_active": True}
    ]
    assert manifest["items"][0]["name"] == "Veg Momo"
    assert set(manifest) == {"format_version", "categories", "items"}

    with app.app_context():
        db.drop_all()
        db.create_all()
        destination = Restaurant(name="Destination Cafe", slug="destination")
        destination.settings = RestaurantSettings()
        db.session.add(destination)
        db.session.commit()

        counts = import_menu_archive(archive_path, destination.slug)
        assert counts == (1, 1, 0)
        imported_category = db.session.scalar(db.select(Category))
        imported_item = db.session.scalar(db.select(MenuItem))
        assert imported_category.name == "Lunch"
        assert imported_item.name == "Veg Momo"
        assert imported_item.price_paisa == 15000
        assert imported_item.restaurant_id == destination.id
