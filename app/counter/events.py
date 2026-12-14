"""Live connection for staff screens."""
from flask_login import current_user
from flask_socketio import join_room

from ..models import ROLE_KITCHEN
from ..services import realtime


def register_events(socketio):
    """Called by create_app after the Socket.IO server exists."""

    @socketio.on("connect")
    def handle_connect(auth=None):
        # Only signed-in staff may listen. Returning False refuses the connection.
        if not current_user.is_authenticated or current_user.must_change_password:
            return False
        restaurant_id = current_user.restaurant_id
        if current_user.role.name == ROLE_KITCHEN:
            join_room(realtime.room_kitchen(restaurant_id))
        else:
            join_room(realtime.room_staff(restaurant_id))