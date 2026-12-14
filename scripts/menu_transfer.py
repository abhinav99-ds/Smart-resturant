"""Export and import menu-only data between local databases."""
import json
import sys
import zipfile
from io import BytesIO
from pathlib import Path, PurePosixPath

import click
from flask import current_app
from flask.cli import with_appcontext
from werkzeug.datastructures import FileStorage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Category, MenuItem, Restaurant  # noqa: E402
from app.utils.uploads import UploadError, delete_image, save_menu_image  # noqa: E402

FORMAT_VERSION = 1
MAX_ARCHIVE_SIZE = 25 * 1024 * 1024
MAX_IMAGE_SIZE = 5 * 1024 * 1024
MAX_CATEGORIES = 500
MAX_ITEMS = 5000


def _restaurant(slug):
    if slug:
        restaurant = db.session.scalar(
            db.select(Restaurant).where(Restaurant.slug == slug)
        )
        if restaurant is None:
            raise click.ClickException(f"No restaurant with slug '{slug}' exists.")
        return restaurant

    restaurants = db.session.scalars(
        db.select(Restaurant).order_by(Restaurant.id)
    ).all()
    if len(restaurants) != 1:
        raise click.ClickException(
            "Specify --restaurant-slug when the database does not contain exactly one restaurant."
        )
    return restaurants[0]


def export_menu_archive(output_path, restaurant_slug=None):
    """Write only categories, menu-item fields, and referenced item photos."""
    restaurant = _restaurant(restaurant_slug)
    categories = db.session.scalars(
        db.select(Category)
        .where(Category.restaurant_id == restaurant.id)
        .order_by(Category.sort_order, Category.id)
    ).all()
    items = db.session.scalars(
        db.select(MenuItem)
        .where(MenuItem.restaurant_id == restaurant.id)
        .order_by(MenuItem.sort_order, MenuItem.id)
    ).all()

    upload_root = Path(current_app.config["UPLOAD_FOLDER"]).resolve()
    image_payloads = {}
    item_records = []
    for index, item in enumerate(items, start=1):
        image_member = None
        if item.image_path:
            image_path = (upload_root / item.image_path).resolve()
            if upload_root not in image_path.parents:
                raise click.ClickException("A menu image path is outside the upload folder.")
            if image_path.is_file():
                image_member = f"images/item-{index:05d}{image_path.suffix.lower()}"
                image_payloads[image_member] = image_path.read_bytes()

        item_records.append({
            "category": item.category.name,
            "name": item.name,
            "description": item.description,
            "price_paisa": item.price_paisa,
            "is_available": item.is_available,
            "is_deleted": item.is_deleted,
            "sort_order": item.sort_order,
            "image_member": image_member,
        })

    manifest = {
        "format_version": FORMAT_VERSION,
        "categories": [
            {
                "name": category.name,
                "sort_order": category.sort_order,
                "is_active": category.is_active,
            }
            for category in categories
        ],
        "items": item_records,
    }

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("menu.json", json.dumps(manifest, ensure_ascii=False))
        for member, payload in image_payloads.items():
            archive.writestr(member, payload)

    return len(categories), len(items), len(image_payloads)


def _read_manifest(archive_path):
    archive_path = Path(archive_path)
    if not archive_path.is_file() or archive_path.stat().st_size > MAX_ARCHIVE_SIZE:
        raise click.ClickException("Menu archive is missing or exceeds the size limit.")
    try:
        archive = zipfile.ZipFile(archive_path)
    except zipfile.BadZipFile as exc:
        raise click.ClickException("The selected file is not a valid menu archive.") from exc

    with archive:
        names = archive.namelist()
        if len(names) > MAX_ITEMS + MAX_CATEGORIES + 1 or "menu.json" not in names:
            raise click.ClickException("The menu archive has an invalid file list.")
        try:
            manifest_data = archive.read("menu.json")
            if len(manifest_data) > 5 * 1024 * 1024:
                raise click.ClickException("Menu manifest exceeds the size limit.")
            manifest = json.loads(manifest_data)
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise click.ClickException("The menu manifest is invalid.") from exc
        return manifest, archive_path


def _require_text(value, label, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise click.ClickException(f"Invalid {label} in menu archive.")
    return value.strip()


def _require_int(value, label, minimum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise click.ClickException(f"Invalid {label} in menu archive.")
    if minimum is not None and value < minimum:
        raise click.ClickException(f"Invalid {label} in menu archive.")
    return value


def import_menu_archive(archive_path, restaurant_slug=None):
    """Import menu-only data into an empty restaurant, sanitizing every image."""
    manifest, archive_path = _read_manifest(archive_path)
    if not isinstance(manifest, dict) or manifest.get("format_version") != FORMAT_VERSION:
        raise click.ClickException("Unsupported menu archive version.")
    categories = manifest.get("categories")
    items = manifest.get("items")
    if not isinstance(categories, list) or not isinstance(items, list):
        raise click.ClickException("Menu archive is missing categories or items.")
    if len(categories) > MAX_CATEGORIES or len(items) > MAX_ITEMS:
        raise click.ClickException("Menu archive contains too many records.")

    restaurant = _restaurant(restaurant_slug)
    has_categories = db.session.scalar(
        db.select(Category.id).where(Category.restaurant_id == restaurant.id).limit(1)
    )
    has_items = db.session.scalar(
        db.select(MenuItem.id).where(MenuItem.restaurant_id == restaurant.id).limit(1)
    )
    if has_categories or has_items:
        raise click.ClickException(
            "Import requires a restaurant with no existing menu categories or items."
        )

    category_names = set()
    for record in categories:
        if not isinstance(record, dict):
            raise click.ClickException("Invalid category in menu archive.")
        name = _require_text(record.get("name"), "category name", 80)
        if name in category_names:
            raise click.ClickException("Duplicate category in menu archive.")
        category_names.add(name)
        if not isinstance(record.get("is_active"), bool):
            raise click.ClickException("Invalid category status in menu archive.")
        _require_int(record.get("sort_order"), "category order")

    for record in items:
        if not isinstance(record, dict):
            raise click.ClickException("Invalid item in menu archive.")
        _require_text(record.get("name"), "item name", 120)
        if record.get("description") is not None and not isinstance(
            record.get("description"), str
        ):
            raise click.ClickException("Invalid item description in menu archive.")
        _require_int(record.get("price_paisa"), "item price", minimum=0)
        _require_int(record.get("sort_order"), "item order")
        if not isinstance(record.get("is_available"), bool) or not isinstance(
            record.get("is_deleted"), bool
        ):
            raise click.ClickException("Invalid item status in menu archive.")
        category_name = _require_text(record.get("category"), "item category", 80)
        if category_name not in category_names:
            raise click.ClickException("An item refers to a missing menu category.")

    saved_images = []
    committed = False
    upload_root = current_app.config["UPLOAD_FOLDER"]
    try:
        category_by_name = {}
        for record in categories:
            category = Category(
                restaurant_id=restaurant.id,
                name=record["name"].strip(),
                sort_order=record["sort_order"],
                is_active=record["is_active"],
            )
            db.session.add(category)
            category_by_name[category.name] = category
        db.session.flush()

        with zipfile.ZipFile(archive_path) as archive:
            archive_names = set(archive.namelist())
            for record in items:
                image_path = None
                member = record.get("image_member")
                if member is not None:
                    if not isinstance(member, str):
                        raise click.ClickException("Invalid item image in menu archive.")
                    safe_member = PurePosixPath(member)
                    if (
                        safe_member.is_absolute()
                        or ".." in safe_member.parts
                        or not member.startswith("images/")
                        or member not in archive_names
                    ):
                        raise click.ClickException("Invalid item image path in menu archive.")
                    image_bytes = archive.read(member)
                    if len(image_bytes) > MAX_IMAGE_SIZE:
                        raise click.ClickException("Menu image exceeds the size limit.")
                    storage = FileStorage(
                        stream=BytesIO(image_bytes),
                        filename=safe_member.name,
                    )
                    image_path = save_menu_image(storage, upload_root)
                    if image_path:
                        saved_images.append(image_path)

                db.session.add(MenuItem(
                    restaurant_id=restaurant.id,
                    category_id=category_by_name[record["category"].strip()].id,
                    name=record["name"].strip(),
                    description=record.get("description"),
                    price_paisa=record["price_paisa"],
                    image_path=image_path,
                    is_available=record["is_available"],
                    is_deleted=record["is_deleted"],
                    sort_order=record["sort_order"],
                ))
        db.session.commit()
        committed = True
    finally:
        if not committed:
            db.session.rollback()
            for saved_image in saved_images:
                delete_image(saved_image, upload_root)

    return len(categories), len(items), len(saved_images)


@click.group()
def cli():
    """Transfer menu-only data between databases."""


@cli.command("export")
@click.option("--output", required=True, type=click.Path(path_type=Path))
@click.option("--restaurant-slug")
def export_command(output, restaurant_slug):
    """Export categories, menu items, and referenced item photos."""
    app = create_app()
    with app.app_context():
        category_count, item_count, image_count = export_menu_archive(output, restaurant_slug)
    click.echo(
        f"Exported {category_count} categories, {item_count} items, "
        f"and {image_count} photos to {output}."
    )


@cli.command("import")
@click.option("--input", "archive_path", required=True, type=click.Path(path_type=Path))
@click.option("--restaurant-slug")
def import_command(archive_path, restaurant_slug):
    """Import menu-only data into an empty restaurant."""
    app = create_app()
    with app.app_context():
        category_count, item_count, image_count = import_menu_archive(
            archive_path, restaurant_slug
        )
    click.echo(
        f"Imported {category_count} categories, {item_count} items, "
        f"and {image_count} photos."
    )


if __name__ == "__main__":
    cli()
