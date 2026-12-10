import os
import random
import string
import threading
from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit, join_room, leave_room

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "color-reaction-secret")
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

COLORS = [
    {"name": "紅色", "hex": "#ef4444"},
    {"name": "藍色", "hex": "#3b82f6"},
    {"name": "黃色", "hex": "#facc15"},
    {"name": "綠色", "hex": "#22c55e"},
    {"name": "紫色", "hex": "#a855f7"},
    {"name": "橘色", "hex": "#f97316"},
]
rooms = {}
rooms_lock = threading.RLock()


def make_code():
    while True:
        code = "".join(random.choices(string.ascii_uppercase + string.digits, k=5))
        if code not in rooms:
            return code


def make_question():
    # 每個文字標籤各出現一次；背景色獨立隨機排列。
    labels = [c["name"] for c in COLORS]
    backgrounds = [c["hex"] for c in COLORS]
    random.shuffle(labels)
    random.shuffle(backgrounds)
    target = random.choice([c["name"] for c in COLORS])
    options = [
        {"label": labels[i], "background": backgrounds[i]}
        for i in range(len(COLORS))
    ]
    return {"target": target, "options": options}


def room_snapshot(code):
    room = rooms.get(code)
    if not room:
        return None
    players = []
    for sid, p in room["players"].items():
        players.append({
            "sid": sid,
            "name": p["name"],
            "score": p["score"],
            "is_me": False,
            "connected": True,
        })
    return {
        "code": code,
        "players": players,
        "phase": room["phase"],
        "question": room.get("question"),
        "winner": room.get("winner"),
        "ready_count": len(room["ready"]),
        "player_count": len(room["players"]),
    }


def send_room_state(code):
    snapshot = room_snapshot(code)
    if snapshot:
        socketio.emit("room_state", snapshot, room=code)


def start_match(code):
    room = rooms.get(code)
    if not room or len(room["players"]) != 2:
        return
    for player in room["players"].values():
        player["score"] = 0
    room["phase"] = "playing"
    room["winner"] = None
    room["ready"] = set()
    room["question"] = make_question()
    send_room_state(code)


@app.route("/")
def index():
    return render_template("index.html")


@socketio.on("create_room")
def handle_create(data):
    name = (data.get("name") or "").strip()[:16]
    if not name:
        emit("notice", {"message": "請先輸入暱稱"})
        return
    with rooms_lock:
        code = make_code()
        rooms[code] = {
            "players": {request.sid: {"name": name, "score": 0}},
            "phase": "waiting",
            "question": None,
            "winner": None,
            "ready": set(),
        }
        join_room(code)
        emit("joined_room", {"code": code, "name": name, "host": True})
        send_room_state(code)


@socketio.on("join_room")
def handle_join(data):
    name = (data.get("name") or "").strip()[:16]
    code = (data.get("code") or "").strip().upper()
    if not name or not code:
        emit("notice", {"message": "請輸入暱稱和房間代碼"})
        return
    with rooms_lock:
        room = rooms.get(code)
        if not room:
            emit("notice", {"message": "找不到這個房間，請確認代碼"})
            return
        if len(room["players"]) >= 2:
            emit("notice", {"message": "房間已滿，請建立新的房間"})
            return
        if request.sid in room["players"]:
            return
        room["players"][request.sid] = {"name": name, "score": 0}
        join_room(code)
        emit("joined_room", {"code": code, "name": name, "host": False})
        start_match(code)


@socketio.on("answer")
def handle_answer(data):
    code = (data.get("code") or "").strip().upper()
    try:
        index = int(data.get("index"))
    except (TypeError, ValueError):
        return
    with rooms_lock:
        room = rooms.get(code)
        if not room or room["phase"] != "playing":
            return
        if request.sid not in room["players"]:
            return
        options = room["question"]["options"]
        if index < 0 or index >= len(options):
            return
        # 判斷標準是方塊上的文字，不是背景顏色。
        if options[index]["label"] != room["question"]["target"]:
            emit("answer_feedback", {"correct": False, "message": "再試一次！"})
            return
        player = room["players"][request.sid]
        player["score"] += 1
        if player["score"] >= 10:
            room["phase"] = "game_over"
            room["winner"] = player["name"]
            room["question"] = None
        else:
            room["question"] = make_question()
        send_room_state(code)
        emit("answer_feedback", {"correct": True, "message": "答對了！+1 分"}, room=code)


@socketio.on("continue_match")
def handle_continue(data):
    code = (data.get("code") or "").strip().upper()
    with rooms_lock:
        room = rooms.get(code)
        if not room or room["phase"] != "game_over":
            return
        if request.sid not in room["players"]:
            return
        room["ready"].add(request.sid)
        if len(room["ready"]) == 2:
            start_match(code)
        else:
            send_room_state(code)


@socketio.on("return_home")
def handle_return_home(data):
    code = (data.get("code") or "").strip().upper()
    with rooms_lock:
        room = rooms.pop(code, None)
        if room:
            socketio.emit("back_to_home", {"message": "對戰已結束"}, room=code)
            for sid in list(room["players"].keys()):
                leave_room(code, sid=sid)


@socketio.on("disconnect")
def handle_disconnect():
    with rooms_lock:
        for code, room in list(rooms.items()):
            if request.sid in room["players"]:
                del room["players"][request.sid]
                if room["players"]:
                    socketio.emit("opponent_left", {"message": "對手已離開，房間已結束"}, room=code)
                rooms.pop(code, None)
                break


if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), allow_unsafe_werkzeug=True)
