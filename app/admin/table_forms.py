"""Table form."""
from flask_wtf import FlaskForm
from wtforms import StringField
from wtforms.validators import DataRequired, Length


class TableForm(FlaskForm):
    table_number = StringField(
        "Table number",
        validators=[
            DataRequired(message="Enter a table number."),
            Length(max=20, message="Keep it to 20 characters or fewer."),
        ],
    )