# 시연용 앱. 배포하지 말 것.
# Demo app for the security review walkthrough. Do not deploy.
import sqlite3
from pathlib import Path

from flask import Flask, abort, jsonify, request

app = Flask(__name__)

NOTES_DIR = (Path(__file__).parent / "notes").resolve()

db = sqlite3.connect(":memory:", check_same_thread=False)
db.execute("CREATE TABLE users (name TEXT PRIMARY KEY, role TEXT)")
db.executemany("INSERT INTO users VALUES (?, ?)", [("alice", "admin"), ("bob", "user")])


@app.get("/users")
def get_user():
    name = request.args.get("name", "")
    row = db.execute("SELECT name, role FROM users WHERE name = ?", (name,)).fetchone()
    if row is None:
        abort(404)
    return jsonify({"name": row[0], "role": row[1]})


@app.get("/notes/<path:name>")
def read_note(name):
    target = (NOTES_DIR / name).resolve()
    if not target.is_relative_to(NOTES_DIR) or not target.is_file():
        abort(404)
    return target.read_text()
