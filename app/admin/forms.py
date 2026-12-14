"""Admin forms."""
from flask_wtf import FlaskForm
from wtforms import StringField
from wtforms.validators import DataRequired, Length


class CategoryForm(FlaskForm):
    name = StringField(
        "Category name",
        validators=[
            DataRequired(message="Enter a category name."),
            Length(max=80, message="Keep the name under 80 characters."),
        ],
    )