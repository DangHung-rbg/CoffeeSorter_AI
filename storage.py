"""SQLite lưu từng hạt, từng phiên và phản hồi ESP32; không cần Internet."""

import csv, json, sqlite3
from datetime import datetime
from pathlib import Path

import config


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY,name TEXT NOT NULL,started TEXT NOT NULL,ended TEXT,mode TEXT NOT NULL,status TEXT NOT NULL,settings TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS items(session_id INTEGER NOT NULL REFERENCES sessions(id),seq INTEGER NOT NULL,captured TEXT NOT NULL,track_id INTEGER NOT NULL,lane INTEGER NOT NULL,color TEXT NOT NULL,route TEXT NOT NULL,confidence REAL NOT NULL,probabilities TEXT NOT NULL,delivery TEXT NOT NULL DEFAULT 'preview',UNIQUE(session_id,seq),UNIQUE(session_id,track_id));
        CREATE TABLE IF NOT EXISTS hardware_events(id INTEGER PRIMARY KEY,session_id INTEGER REFERENCES sessions(id),recorded TEXT NOT NULL,message TEXT NOT NULL);
        """)
        with self.db:
            self.db.execute(
                "UPDATE sessions SET status='INTERRUPTED',ended=? WHERE ended IS NULL",
                (now(),),
            )

    def start_session(self, name, mode, settings):
        with self.db:
            cur = self.db.execute(
                "INSERT INTO sessions(name,started,mode,status,settings) VALUES(?,?,?,'RUNNING',?)",
                (
                    name or "Phiên phân loại",
                    now(),
                    mode,
                    json.dumps(settings, ensure_ascii=False),
                ),
            )
        return cur.lastrowid

    def add_item(self, session, event, hardware=False):
        with self.db:
            c = self.db.execute(
                """INSERT OR IGNORE INTO items(session_id,seq,captured,track_id,lane,color,route,confidence,probabilities,delivery) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    session,
                    event["seq"],
                    event["captured"],
                    event["track_id"],
                    event["lane"],
                    event["color"],
                    event["route"],
                    event["confidence"],
                    json.dumps(event["probabilities"]),
                    "pending" if hardware else "preview",
                ),
            )
        return bool(c.rowcount)

    def hardware_event(self, session, message):
        with self.db:
            self.db.execute(
                "INSERT INTO hardware_events(session_id,recorded,message) VALUES(?,?,?)",
                (session, now(), message),
            )

    def delivered(self, session, seq, status):
        with self.db:
            if status == "accepted":
                self.db.execute(
                    "UPDATE items SET delivery=? WHERE session_id=? AND seq=? AND delivery='pending'",
                    (status, session, seq),
                )
            else:
                self.db.execute(
                    "UPDATE items SET delivery=? WHERE session_id=? AND seq=?",
                    (status, session, seq),
                )

    def end_session(self, session, status):
        with self.db:
            self.db.execute(
                "UPDATE sessions SET ended=?,status=? WHERE id=? AND ended IS NULL",
                (now(), status, session),
            )
            self.db.execute(
                "UPDATE items SET delivery='unconfirmed' WHERE session_id=? AND delivery NOT IN ('preview','block1_ACT','block2_ACT','block2_PASS')",
                (session,),
            )

    def stats(self, session):
        # Số hạt theo làn và nhóm (config.ROUTES: U, R, D, V, X; phiên cũ chưa có nhóm V thì V = 0). Các làn của máy,
        # cộng thêm làn 4 nếu phiên cũ (máy 4 làn, trước 09/10/2026) có hạt ở đó.
        result = {i: dict.fromkeys(config.ROUTES, 0) for i in range(1, config.NUM_LANES + 1)}
        for row in self.db.execute(
            "SELECT lane,route,COUNT(*) n FROM items WHERE session_id=? GROUP BY lane,route",
            (session,),
        ):
            result.setdefault(row["lane"], dict.fromkeys(config.ROUTES, 0))[row["route"]] = row["n"]
        return dict(sorted(result.items()))

    def sessions(self, query=""):
        # unripe = U (chưa chín), rejected = D (khô), other = V (vật khác), ripe = R (chín), uncertain = X (lỗi).
        return self.db.execute(
            """SELECT s.*,COUNT(i.seq) total,SUM(CASE WHEN i.route='U' THEN 1 ELSE 0 END) unripe,SUM(CASE WHEN i.route='D' THEN 1 ELSE 0 END) rejected,SUM(CASE WHEN i.route='V' THEN 1 ELSE 0 END) other,SUM(CASE WHEN i.route='R' THEN 1 ELSE 0 END) ripe,SUM(CASE WHEN i.route='X' THEN 1 ELSE 0 END) uncertain FROM sessions s LEFT JOIN items i ON s.id=i.session_id WHERE s.name LIKE ? OR s.started LIKE ? GROUP BY s.id ORDER BY s.id DESC LIMIT 500""",
            (f"%{query}%", f"%{query}%"),
        ).fetchall()

    def export_csv(self, session, path):
        rows = self.db.execute(
            """SELECT s.name,s.started,i.* FROM items i JOIN sessions s ON s.id=i.session_id WHERE i.session_id=? ORDER BY i.seq""",
            (session,),
        ).fetchall()
        fields = [
            "name",
            "started",
            "session_id",
            "seq",
            "captured",
            "track_id",
            "lane",
            "color",
            "route",
            "confidence",
            "delivery",
            "probabilities",
            # Tên nhóm bằng chữ (config.GROUP_LABELS) cạnh mã nhóm ở cột route: U Chưa chín, R Chín, D Không đạt,
            # V Vật khác, X Chưa chắc. Cột thêm ở cuối, các cột cũ giữ nguyên chỗ.
            "route_label",
        ]
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fields)
            writer.writeheader()
            for row in rows:
                values = dict(row)
                values["route_label"] = config.GROUP_LABELS.get(values["route"], values["route"])
                for k, v in values.items():
                    if isinstance(v, str) and v.startswith(("=", "+", "-", "@")):
                        values[k] = "'" + v
                writer.writerow(values)
        return len(rows)

    def close(self):
        self.db.close()
