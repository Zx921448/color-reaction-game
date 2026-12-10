from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit, join_room
import random
import string
import threading

app = Flask(__name__)
app.config["SECRET_KEY"] = "change-this-secret-key"
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

# 教學版先將房間資料存在記憶體；伺服器重啟後房間會消失。
rooms = {}
rooms_lock = threading.RLock()

COLORS = ["紅色", "藍色", "綠色", "黃色", "紫色", "橘色"]
WIN_SCORE = 10


def make_room_code():
    while True:
        code = "".join(random.choices(string.ascii_uppercase + string.digits, k=5))
        if code not in rooms:
            return code


def make_scrambled_labels():
    """每個底色配上一個隨機文字，至少有四個文字與底色不相同。"""
    labels = COLORS[:]
    while True:
        random.shuffle(labels)
        if sum(color != label for color, label in zip(COLORS, labels)) >= 4:
            return dict(zip(COLORS, labels))


def public_players(room):
    return [
        {
            "name": p["name"],
            "score": p["score"],
            "is_host": p["is_host"],
            "ready": p["ready"],
        }
        for p in room["players"].values()
    ]


def broadcast_room(room_code):
    room = rooms.get(room_code)
    if room:
        socketio.emit(
            "room_update",
            {
                "room_code": room_code,
                "players": public_players(room),
                "status": room["status"],
            },
            to=room_code,
        )


def start_round(room_code):
    with rooms_lock:
        room = rooms.get(room_code)
        if not room or room["status"] != "playing" or len(room["players"]) != 2:
            return

        room["round"] += 1
        room["target"] = random.choice(COLORS)
        room["labels"] = make_scrambled_labels()
        room["round_active"] = True
        room["ready_sids"] = set()
        room["round_winner"] = None
        for player in room["players"].values():
            player["ready"] = False

        socketio.emit(
            "new_round",
            {
                "round": room["round"],
                "target": room["target"],
                "labels": room["labels"],
                "players": public_players(room),
            },
            to=room_code,
        )


@app.route("/")
def index():
    return render_template("index.html")


@socketio.on("create_room")
def handle_create(data):
    name = (data.get("name") or "").strip()[:12]
    if not name:
        emit("error_message", {"message": "請先輸入暱稱。"})
        return

    with rooms_lock:
        code = make_room_code()
        rooms[code] = {
            "players": {
                request.sid: {
                    "name": name,
                    "score": 0,
                    "is_host": True,
                    "ready": False,
                }
            },
            "status": "waiting",
            "round": 0,
            "target": None,
            "labels": {},
            "round_active": False,
            "ready_sids": set(),
            "round_winner": None,
        }
        join_room(code)
        emit("room_joined", {
            "room_code": code,
            "you_are_host": True,
            "your_name": name,
            "players": public_players(rooms[code]),
            "status": "waiting",
        })


@socketio.on("join_room")
def handle_join(data):
    name = (data.get("name") or "").strip()[:12]
    code = (data.get("room_code") or "").strip().upper()

    if not name or not code:
        emit("error_message", {"message": "請輸入暱稱和房間代碼。"})
        return

    with rooms_lock:
        room = rooms.get(code)
        if not room:
            emit("error_message", {"message": "找不到這個房間，請確認代碼。"})
            return
        if room["status"] != "waiting" or len(room["players"]) >= 2:
            emit("error_message", {"message": "這個房間已經開始或額滿了。"})
            return

        room["players"][request.sid] = {
            "name": name,
            "score": 0,
            "is_host": False,
            "ready": False,
        }
        join_room(code)
        emit("room_joined", {
            "room_code": code,
            "you_are_host": False,
            "your_name": name,
            "players": public_players(room),
            "status": room["status"],
        })
        broadcast_room(code)


@socketio.on("start_game")
def handle_start():
    with rooms_lock:
        found = next(
            ((code, room) for code, room in rooms.items() if request.sid in room["players"]),
            None
        )
        if not found:
            emit("error_message", {"message": "你尚未加入房間。"})
            return

        code, room = found
        if not room["players"][request.sid]["is_host"]:
            emit("error_message", {"message": "只有房主可以開始遊戲。"})
            return
        if len(room["players"]) != 2:
            emit("error_message", {"message": "請等候第二位玩家加入。"})
            return

        room["status"] = "playing"
        room["round"] = 0
        for player in room["players"].values():
            player["score"] = 0
            player["ready"] = False

        socketio.emit("game_started", {"message": "遊戲開始！"}, to=code)

    socketio.sleep(1)
    start_round(code)


@socketio.on("color_click")
def handle_color_click(data):
    chosen = data.get("color")
    with rooms_lock:
        found = next(
            ((code, room) for code, room in rooms.items() if request.sid in room["players"]),
            None
        )
        if not found:
            emit("error_message", {"message": "你尚未加入房間。"})
            return

        code, room = found
        if room["status"] != "playing" or not room["round_active"]:
            return
        if chosen not in COLORS:
            return

        if chosen != room["target"]:
            emit("wrong_answer", {"message": "答錯了，再試一次！"})
            return

        # 伺服器只接受本回合第一個正確答案，避免雙方同時得分。
        room["round_active"] = False
        room["round_winner"] = request.sid
        room["players"][request.sid]["score"] += 1
        winner_name = room["players"][request.sid]["name"]
        scores = public_players(room)
        game_over = room["players"][request.sid]["score"] >= WIN_SCORE

        if game_over:
            room["status"] = "finished"

        socketio.emit(
            "round_result",
            {
                "winner_sid": request.sid,
                "winner_name": winner_name,
                "players": scores,
                "game_over": game_over,
                "message": f"{winner_name} 搶先答對，獲得 1 分！",
            },
            to=code,
        )

        if game_over:
            socketio.emit(
                "game_over",
                {"winner_name": winner_name, "players": scores},
                to=code,
            )


@socketio.on("ready_next")
def handle_ready_next():
    with rooms_lock:
        found = next(
            ((code, room) for code, room in rooms.items() if request.sid in room["players"]),
            None
        )
        if not found:
            return

        code, room = found
        if room["status"] != "playing" or room["round_active"]:
            return

        room["ready_sids"].add(request.sid)
        room["players"][request.sid]["ready"] = True
        broadcast_room(code)

        if len(room["ready_sids"]) == 2:
            socketio.emit("both_ready", {}, to=code)
            socketio.start_background_task(start_round, code)


@socketio.on("return_to_lobby")
def handle_return_to_lobby():
    """任一玩家選擇不繼續，雙方一起回首頁並結束目前房間。"""
    with rooms_lock:
        found = next(
            ((code, room) for code, room in rooms.items() if request.sid in room["players"]),
            None
        )
        if not found:
            return

        code, room = found
        socketio.emit(
            "back_to_lobby",
            {"message": "有玩家選擇結束對戰，已返回首頁。"},
            to=code,
        )
        rooms.pop(code, None)


@socketio.on("disconnect")
def handle_disconnect():
    with rooms_lock:
        for code, room in list(rooms.items()):
            if request.sid in room["players"]:
                del rooms[code]
                socketio.emit(
                    "opponent_left",
                    {"message": "對手已離開，房間已結束。請重新建立房間。"},
                    to=code,
                )
                break


if __name__ == "__main__":
    print("顏色反應挑戰伺服器啟動：http://127.0.0.1:5000")
    socketio.run(app, host="0.0.0.0", port=5000, debug=True, allow_unsafe_werkzeug=True)
