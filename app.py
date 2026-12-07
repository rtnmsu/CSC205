import hashlib
import os
import re
import secrets
import sqlite3
import threading

from contextlib import contextmanager
from dataclasses import dataclass

from flask import (
    Flask,
    abort,
    jsonify,
    make_response,
    render_template,
    request,
    url_for,
)

from flask_socketio import SocketIO, emit, join_room


# =========================================================
# CONFIGURATION
# =========================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "app", "templates"),
    static_folder=os.path.join(BASE_DIR, "app", "static"),
)

socketio = SocketIO(
    app,
    async_mode="threading",
    async_handlers=False,
)

DATABASE = os.environ.get(
    "WHITEBOARD_DATABASE",
    os.path.join(BASE_DIR, "whiteboard.db"),
)

GUEST_COOKIE = "whiteboard_guest"

MAX_SEGMENTS = 100_000

SEGMENT_FIELDS = (
    "id, x1, y1, x2, y2, color, width, tool, stroke_group"
)

board_lock = threading.Lock()

artists = {}


# =========================================================
# ARTIST MODEL
# =========================================================

@dataclass(frozen=True)
class Artist:
    board_id: str
    guest_key: str
    public_id: str
    name: str


# =========================================================
# DATABASE
# =========================================================

@contextmanager
def get_db():
    conn = sqlite3.connect(DATABASE, timeout=10)
    conn.row_factory = sqlite3.Row

    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize_database():

    with get_db() as conn:

        conn.executescript("""

            CREATE TABLE IF NOT EXISTS boards (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                owner_key TEXT
            );

            INSERT OR IGNORE INTO boards (id, title)
            VALUES ('public', 'Public Board');

            CREATE TABLE IF NOT EXISTS strokes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                x1 REAL NOT NULL,
                y1 REAL NOT NULL,

                x2 REAL NOT NULL,
                y2 REAL NOT NULL,

                color TEXT NOT NULL,
                width REAL NOT NULL,

                tool TEXT NOT NULL,

                board_id TEXT NOT NULL DEFAULT 'public',

                author_key TEXT,

                stroke_group TEXT
            );

        """)

        # Database migration for older installations.

        columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(strokes)"
            )
        }

        migrations = (
            ("board_id", "TEXT NOT NULL DEFAULT 'public'"),
            ("author_key", "TEXT"),
            ("stroke_group", "TEXT"),
        )

        for column, definition in migrations:

            if column not in columns:

                conn.execute(
                    f"ALTER TABLE strokes ADD COLUMN {column} {definition}"
                )

        conn.execute("""
            CREATE INDEX IF NOT EXISTS strokes_board
            ON strokes(board_id, id)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS strokes_author
            ON strokes(board_id, author_key, id)
        """)


initialize_database()


# =========================================================
# GUEST AUTHENTICATION
# =========================================================

def guest_cookie():

    token = request.cookies.get(GUEST_COOKIE, "")

    if re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return token

    return None


def guest_key(token):

    return hashlib.sha256(
        token.encode()
    ).hexdigest()


# =========================================================
# VALIDATION HELPERS
# =========================================================

def label(value, limit):

    if not isinstance(value, str):
        return None

    cleaned = " ".join(value.split())

    if (
        1 <= len(cleaned) <= limit
        and cleaned.isprintable()
    ):
        return cleaned

    return None


def get_board(conn, board_id):

    return conn.execute(
        "SELECT * FROM boards WHERE id = ?",
        (board_id,),
    ).fetchone()


def valid_number(value):

    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value == value
        and abs(value) != float("inf")
    )


def valid_coordinate(value):

    return (
        valid_number(value)
        and 0 <= value <= 1
    )


# =========================================================
# DRAWING TOOLS
# =========================================================

ALLOWED_TOOLS = (
    "pen",
    "eraser",
    "rectangle",
    "circle",
    "line",
    "fill",
)


def validate_segment(data):

    if not isinstance(data, dict):
        return False

    # Validate coordinates.

    for key in ("x1", "y1", "x2", "y2"):

        if not valid_coordinate(data.get(key)):
            return False

    # Validate brush width.

    width = data.get("width")

    if not valid_number(width):
        return False

    if not 1 <= width <= 50:
        return False

    # Validate drawing tool.

    if data.get("tool") not in ALLOWED_TOOLS:
        return False

    # Validate color.

    color = data.get("color", "#000000")

    if not isinstance(color, str):
        return False

    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        return False

    # Stroke identifier is optional for compatibility
    # with the newer drawing tools.

    stroke = data.get("stroke")

    if stroke is not None:

        if not isinstance(stroke, str):
            return False

        if not re.fullmatch(r"[0-9a-f]{32}", stroke):
            return False

    return True


# =========================================================
# WEB ROUTES
# =========================================================

@app.get("/")
@app.get("/boards/<board_id>")
def index(board_id="public"):

    with get_db() as conn:
        board = get_board(conn, board_id)

    if board is None:
        abort(404)

    token = guest_cookie()

    can_clear = (
        token is not None
        and board["owner_key"] == guest_key(token)
    )

    response = make_response(
        render_template(
            "index.html",
            board=board,
            can_clear=can_clear,
        )
    )

    response.cache_control.no_store = True

    if token is None:

        response.set_cookie(
            GUEST_COOKIE,
            secrets.token_urlsafe(32),
            max_age=180 * 24 * 60 * 60,
            httponly=True,
            samesite="Lax",
            secure=(
                request.is_secure
                or os.environ.get(
                    "WHITEBOARD_SECURE_COOKIE"
                ) == "1"
            ),
        )

    return response


# =========================================================
# CREATE BOARD
# =========================================================

@app.post("/api/boards")
def create_board():

    data = request.get_json(silent=True)

    title = (
        label(data.get("title"), 48)
        if isinstance(data, dict)
        else None
    )

    token = guest_cookie()

    if token is None:

        return jsonify(
            error="Reload the page to start a guest session."
        ), 401

    if title is None:

        return jsonify(
            error="Enter a board name between 1 and 48 characters."
        ), 400

    board_id = secrets.token_urlsafe(12)

    with get_db() as conn:

        conn.execute(
            """
            INSERT INTO boards (id, title, owner_key)
            VALUES (?, ?, ?)
            """,
            (
                board_id,
                title,
                guest_key(token),
            ),
        )

    return jsonify(
        url=url_for("index", board_id=board_id)
    ), 201


# =========================================================
# PRESENCE MANAGEMENT
# =========================================================

def publish_presence(board_id):

    roster = [
        {
            "id": artist.public_id,
            "name": artist.name,
        }
        for artist in artists.values()
        if artist.board_id == board_id
    ]

    socketio.emit(
        "presence",
        roster,
        to=board_id,
    )


def hide_cursor(artist):

    socketio.emit(
        "cursor_hidden",
        artist.public_id,
        to=artist.board_id,
        skip_sid=request.sid,
    )


# =========================================================
# SOCKET CONNECTION
# =========================================================

@socketio.on("connect")
def handle_connect(auth=None):

    if not isinstance(auth, dict):
        return False

    token = guest_cookie()

    name = label(
        auth.get("name"),
        24,
    )

    board_id = auth.get("board")

    if (
        token is None
        or name is None
        or not isinstance(board_id, str)
    ):
        return False

    with board_lock:

        with get_db() as conn:

            if get_board(conn, board_id) is None:
                return False

            rows = conn.execute(
                f"""
                SELECT {SEGMENT_FIELDS}
                FROM strokes
                WHERE board_id = ?
                ORDER BY id
                """,
                (board_id,),
            ).fetchall()

        artist = Artist(
            board_id=board_id,
            guest_key=guest_key(token),
            public_id=secrets.token_hex(8),
            name=name,
        )

        artists[request.sid] = artist

        join_room(board_id)

        emit(
            "board_history",
            [dict(row) for row in rows],
        )

        publish_presence(board_id)


# =========================================================
# SOCKET DISCONNECTION
# =========================================================

@socketio.on("disconnect")
def handle_disconnect(reason=None):

    with board_lock:

        artist = artists.pop(
            request.sid,
            None,
        )

        if artist is not None:

            hide_cursor(artist)

            publish_presence(
                artist.board_id
            )


# =========================================================
# LIVE CURSOR
# =========================================================

@socketio.on("cursor_move")
def handle_cursor_move(point):

    if not isinstance(point, dict):
        return

    x = point.get("x")
    y = point.get("y")

    if (
        not valid_coordinate(x)
        or not valid_coordinate(y)
    ):
        return

    with board_lock:

        artist = artists.get(request.sid)

        if artist is not None:

            socketio.emit(
                "cursor_move",
                {
                    "artist": artist.public_id,
                    "name": artist.name,
                    "x": x,
                    "y": y,
                },
                to=artist.board_id,
                skip_sid=request.sid,
            )


@socketio.on("cursor_hidden")
def handle_cursor_hidden():

    with board_lock:

        artist = artists.get(request.sid)

        if artist is not None:
            hide_cursor(artist)


# =========================================================
# DRAW SEGMENT
# Supports:
# PEN, ERASER, RECTANGLE, CIRCLE, LINE, FILL
# =========================================================

@socketio.on("draw_segment")
def handle_draw_segment(data):

    if not validate_segment(data):
        return

    with board_lock:

        artist = artists.get(request.sid)

        if artist is None:
            return

        # Use the provided stroke ID when available.
        # Otherwise generate an independent stroke group.

        stroke_id = data.get("stroke")

        if stroke_id is None:
            stroke_id = secrets.token_hex(16)

        stroke_group = guest_key(
            f"{artist.guest_key}:{stroke_id}"
        )

        segment = {

            "x1": float(data["x1"]),
            "y1": float(data["y1"]),

            "x2": float(data["x2"]),
            "y2": float(data["y2"]),

            "color": data.get(
                "color",
                "#000000",
            ),

            "width": float(data["width"]),

            "tool": data["tool"],

            "stroke_group": stroke_group,
        }

        with get_db() as conn:

            count = conn.execute(
                """
                SELECT COUNT(*)
                FROM strokes
                WHERE board_id = ?
                """,
                (artist.board_id,),
            ).fetchone()[0]

            if count >= MAX_SEGMENTS:

                emit(
                    "board_error",
                    {
                        "message": (
                            "This board has reached its drawing limit."
                        )
                    },
                )

                return

            cursor = conn.execute(
                """
                INSERT INTO strokes (
                    x1,
                    y1,
                    x2,
                    y2,
                    color,
                    width,
                    tool,
                    stroke_group,
                    board_id,
                    author_key
                )
                VALUES (
                    :x1,
                    :y1,
                    :x2,
                    :y2,
                    :color,
                    :width,
                    :tool,
                    :stroke_group,
                    :board_id,
                    :author_key
                )
                """,
                {
                    **segment,
                    "board_id": artist.board_id,
                    "author_key": artist.guest_key,
                },
            )

            segment["id"] = cursor.lastrowid

        socketio.emit(
            "draw_segment",
            segment,
            to=artist.board_id,
        )


# =========================================================
# UNDO LAST STROKE
# =========================================================

@socketio.on("undo_stroke")
def handle_undo_stroke():

    with board_lock:

        artist = artists.get(request.sid)

        if artist is None:
            return

        with get_db() as conn:

            stroke = conn.execute(
                """
                SELECT stroke_group
                FROM strokes
                WHERE board_id = ?
                AND author_key = ?
                AND stroke_group IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
                """,
                (
                    artist.board_id,
                    artist.guest_key,
                ),
            ).fetchone()

            if stroke is None:

                return {
                    "ok": False,
                    "message": (
                        "You have no strokes to undo on this board."
                    ),
                }

            group = stroke["stroke_group"]

            conn.execute(
                """
                DELETE FROM strokes
                WHERE board_id = ?
                AND author_key = ?
                AND stroke_group = ?
                """,
                (
                    artist.board_id,
                    artist.guest_key,
                    group,
                ),
            )

        socketio.emit(
            "stroke_undone",
            group,
            to=artist.board_id,
        )

        return {
            "ok": True,
        }


# =========================================================
# CLEAR BOARD
# ONLY BOARD OWNER CAN CLEAR
# =========================================================

@socketio.on("clear_board")
def handle_clear_board():

    with board_lock:

        artist = artists.get(request.sid)

        if artist is None:
            return

        with get_db() as conn:

            board = get_board(
                conn,
                artist.board_id,
            )

            if (
                board is None
                or board["owner_key"] != artist.guest_key
            ):

                return {
                    "ok": False,
                    "message": (
                        "Only the board owner can clear this board."
                    ),
                }

            conn.execute(
                """
                DELETE FROM strokes
                WHERE board_id = ?
                """,
                (artist.board_id,),
            )

        socketio.emit(
            "board_cleared",
            to=artist.board_id,
        )

        return {
            "ok": True,
        }


# =========================================================
# START SERVER
# =========================================================

if __name__ == "__main__":

    socketio.run(
        app,

        host=os.environ.get(
            "WHITEBOARD_HOST",
            "127.0.0.1",
        ),

        port=int(
            os.environ.get(
                "PORT",
                "5000",
            )
        ),

        debug=False,

        allow_unsafe_werkzeug=True,
    )