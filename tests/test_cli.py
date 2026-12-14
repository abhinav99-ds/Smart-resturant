from app.extensions import db
from app.models import Restaurant, StaffRole, User


def test_create_admin_bootstraps_an_empty_database(app):
    with app.app_context():
        db.drop_all()
        db.create_all()

    runner = app.test_cli_runner()
    password = "Strong-Admin-Pass-2026"
    result = runner.invoke(
        args=[
            "create-admin",
            "--restaurant-name", "Example Cafe",
            "--slug", "example-cafe",
            "--full-name", "Cafe Owner",
            "--username", "owner",
        ],
        input=f"{password}\n{password}\n",
    )

    assert result.exit_code == 0, result.output
    assert password not in result.output
    with app.app_context():
        restaurant = db.session.scalar(db.select(Restaurant))
        administrator = db.session.scalar(db.select(User))
        assert restaurant.name == "Example Cafe"
        assert restaurant.settings is not None
        assert administrator.username == "owner"
        assert administrator.check_password(password)
        assert db.session.scalar(
            db.select(StaffRole).where(StaffRole.name == "admin")
        ) is not None


def test_create_admin_refuses_to_run_after_bootstrap(app):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=[
            "create-admin",
            "--restaurant-name", "Second Cafe",
            "--slug", "second-cafe",
            "--full-name", "Second Owner",
            "--username", "owner2",
        ],
    )

    assert result.exit_code != 0
    assert "only works before any restaurant" in result.output
