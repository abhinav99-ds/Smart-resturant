"""Entry point for DEVELOPMENT only. Production uses a real server (see deployment)."""
import os
import sys

from app import create_app
from app.extensions import socketio

app = create_app()

if __name__ == "__main__":
    if os.environ.get("APP_ENV", "development") == "production":
        sys.exit("run.py is for development only. Use the production server instead.")

    # 127.0.0.1 = this computer only. For phone testing put RUN_HOST=0.0.0.0 in .env,
    # and remove it again before using the system in a real cafe.
    host = os.environ.get("RUN_HOST", "127.0.0.1")
    port = int(os.environ.get("RUN_PORT", "5000"))
    if host == "0.0.0.0" and app.config["DEBUG"]:
        print("WARNING: debug mode is reachable from your network. "
              "Use this only on a network you trust.")
    socketio.run(app, host=host, port=port, debug=app.config["DEBUG"],
                 allow_unsafe_werkzeug=True)