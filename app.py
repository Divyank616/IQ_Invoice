"""AP Workbench — Flask entrypoint."""
from __future__ import annotations

import os
import warnings

warnings.filterwarnings("ignore")

from flask import Flask, Response, send_from_directory

from core import store
from core.api import api

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")

app = Flask(__name__, static_folder=None)
app.register_blueprint(api, url_prefix="/api")
store.init(reset=False)


@app.get("/static/<path:path>")
def static_files(path):
    return send_from_directory(os.path.join(WEB, "static"), path)


@app.get("/favicon.ico")
def favicon():
    import base64
    gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
    return Response(gif, mimetype="image/gif")


@app.get("/")
def board():
    return send_from_directory(WEB, "board.html")


@app.get("/workbench")
def workbench():
    return send_from_directory(WEB, "workbench.html")


@app.get("/policy")
def policy():
    return send_from_directory(WEB, "policy.html")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"\nAP Workbench running on http://127.0.0.1:{port}\n")
    app.run(host="127.0.0.1", port=port, threaded=True)
