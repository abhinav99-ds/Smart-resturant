"""Location and ordering settings form."""
from flask_wtf import FlaskForm
from wtforms import BooleanField, FloatField, IntegerField, TextAreaField
from wtforms.validators import InputRequired, NumberRange, Optional


class LocationSettingsForm(FlaskForm):
    latitude = FloatField(
        "Latitude",
        validators=[Optional(), NumberRange(-90, 90, "Latitude must be between -90 and 90.")],
    )
    longitude = FloatField(
        "Longitude",
        validators=[Optional(), NumberRange(-180, 180, "Longitude must be between -180 and 180.")],
    )
    gps_radius_m = IntegerField(
        "Allowed distance (metres)",
        validators=[InputRequired("Enter a distance."),
                    NumberRange(20, 2000, "Choose between 20 and 2000 metres.")],
    )
    max_gps_accuracy_m = IntegerField(
        "Worst GPS accuracy accepted (metres)",
        validators=[InputRequired("Enter a number."),
                    NumberRange(10, 500, "Choose between 10 and 500 metres.")],
    )
    registered_ips = TextAreaField("Cafe Wi-Fi public addresses")
    order_grant_minutes = IntegerField(
        "Keep a verified phone approved for (minutes)",
        validators=[InputRequired("Enter a number."),
                    NumberRange(5, 240, "Choose between 5 and 240 minutes.")],
    )
    ordering_enabled = BooleanField("Ordering is switched on")
    daily_pin_enabled = BooleanField("Require the daily PIN before a table's first order")
    pin_valid_hours = IntegerField(
        "PIN changes every (hours)",
        validators=[InputRequired("Enter a number."),
                    NumberRange(1, 48, "Choose between 1 and 48 hours.")],
    )