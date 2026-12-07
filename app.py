import json
import re
import sqlite3
import threading
import os

from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "app", "templates"),
    static_folder=os.path.join(BASE_DIR, "app", "static"),
    static_url_path="/static"
)
app.config["SECRET_KEY"] = "change-this-secret-key"

socketio = SocketIO(
    app,
    cors_allowed_origins=[],
    async_mode="threading"
)

DATABASE = "whiteboard.db"
db_lock = threading.Lock()

MAX_STROKES = 100000


def get_db():
    conn = sqlite3.connect(DATABASE, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS strokes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                x1 REAL NOT NULL,
                y1 REAL NOT NULL,
                x2 REAL NOT NULL,
                y2 REAL NOT NULL,
                color TEXT NOT NULL,
                width REAL NOT NULL,
                tool TEXT NOT NULL
            )
        """)
        conn.commit()


initialize_database()


@app.route("/")
def index():
    return render_template("index.html")


def valid_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value == value
        and abs(value) != float("inf")
    )


def validate_segment(data):
    if not isinstance(data, dict):
        return False

    for key in ("x1", "y1", "x2", "y2", "width"):
        if not valid_number(data.get(key)):
            return False

    for key in ("x1", "y1", "x2", "y2"):
        if not 0 <= data[key] <= 1:
            return False

    if not 1 <= data["width"] <= 50:
        return False

    if data.get("tool") not in ("pen", "eraser", "rectangle", "circle", "line", "fill"):
        return False

    color = data.get("color", "#000000")

    if not isinstance(color, str):
        return False

    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        return False

    return True


@socketio.on("connect")
def handle_connect():
    with db_lock:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT * FROM strokes ORDER BY id"
            ).fetchall()

    history = [dict(row) for row in rows]
    emit("board_history", history)


@socketio.on("draw_segment")
def handle_draw_segment(data):
    if not validate_segment(data):
        return

    segment = {
        "x1": float(data["x1"]),
        "y1": float(data["y1"]),
        "x2": float(data["x2"]),
        "y2": float(data["y2"]),
        "color": data.get("color", "#000000"),
        "width": float(data["width"]),
        "tool": data["tool"]
    }

    with db_lock:
        with get_db() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM strokes"
            ).fetchone()[0]

            if count >= MAX_STROKES:
                emit("board_error", {
                    "message": "The board has reached its storage limit."
                })
                return

            cursor = conn.execute("""
                INSERT INTO strokes
                (x1, y1, x2, y2, color, width, tool)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                segment["x1"],
                segment["y1"],
                segment["x2"],
                segment["y2"],
                segment["color"],
                segment["width"],
                segment["tool"]
            ))

            conn.commit()
            segment["id"] = cursor.lastrowid

    socketio.emit("draw_segment", segment)


@socketio.on("clear_board")
def handle_clear_board():
    with db_lock:
        with get_db() as conn:
            conn.execute("DELETE FROM strokes")
            conn.commit()

    socketio.emit("board_cleared")


if __name__ == "__main__":
    socketio.run(
        app,
        host="0.0.0.0",
        port=5000,
        debug=False,
        allow_unsafe_werkzeug=True
    )
