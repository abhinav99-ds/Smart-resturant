"""Menu item form."""
from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField
from wtforms import BooleanField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional


class MenuItemForm(FlaskForm):
    name = StringField(
        "Item name",
        validators=[
            DataRequired(message="Enter an item name."),
            Length(max=120, message="Keep the name under 120 characters."),
        ],
    )
    # The choices are filled in by the route, from THIS restaurant's categories only.
    category_id = SelectField("Category", coerce=int, validators=[DataRequired(message="Choose a category.")])
    price = StringField("Price (NPR)", validators=[DataRequired(message="Enter a price.")])
    description = TextAreaField(
        "Description",
        validators=[Optional(), Length(max=500, message="Keep the description under 500 characters.")],
    )
    image = FileField(
        "Photo",
        validators=[FileAllowed(["jpg", "jpeg", "png", "webp"], "Upload a JPG, PNG or WebP image.")],
    )
    remove_image = BooleanField("Remove the current photo")
    is_available = BooleanField("Available to order", default=True)