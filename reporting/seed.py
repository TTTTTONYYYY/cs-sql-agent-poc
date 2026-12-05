"""Build a synthetic reporting snapshot aligned with import_snapshot.py contract."""
import os
import random
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from .service import CATALOG, SAMPLE


def populate(db):
    rng = random.Random(732)
    counters = {table: 0 for table in CATALOG}
    for table, board in CATALOG.items():
        fields = board["fields"]
        db.execute(
            f"CREATE TABLE {table} (record_key TEXT PRIMARY KEY NOT NULL, "
            + ", ".join(f"{k} {v}" for k, v in fields.items())
            + ")"
        )

    def insert(table, *row):
        counters[table] += 1
        record_key = f"{table}_{counters[table]}"
        values = (record_key, *row)
        db.execute(f"INSERT INTO {table} VALUES (" + ",".join("?" for _ in values) + ")", values)

    for i in range(360):
        for _ in range(rng.randint(4, 12)):
            start = datetime(2026, 1, 1) + timedelta(days=i, hours=rng.randrange(24))

            def stamp(hours=0):
                return (start + timedelta(hours=hours)).isoformat(sep=" ", timespec="seconds")

            market = rng.choice(["domestic", "overseas"])
            channel = rng.choice(["app", "web", "partner"])
            topic = rng.choice(["general", "technical"])
            messages = rng.randrange(6)
            insert(
                "chat_visit",
                stamp(),
                market,
                channel,
                messages,
                int(messages > 0 and rng.random() < 0.3),
                rng.choice([1, 0, None]) if messages else None,
                int(messages > 0 and rng.random() < 0.3),
            )
            flow = rng.choice(["eligible", "handoff", "solved", "none"])
            stars = rng.choice([None, 2, 4, 5])
            closed = rng.randrange(2)
            insert(
                "support_case",
                stamp(),
                stamp(48) if stars else None,
                market,
                topic,
                rng.choice(["customer", "customer", "staff"]),
                rng.choice(["standard", "standard", "review"]),
                flow,
                rng.choice(["active", "unable", "other"]) if flow == "handoff" else None,
                stars,
                closed,
                "human" if flow == "none" else "ai",
                stamp(2),
            )
            finished = rng.randrange(2)
            task = rng.randrange(100, 90000)
            insert(
                "service_request",
                stamp(),
                market,
                "exchange" if market == "overseas" else "shipping",
                rng.choice([None, 3600, 50000, 99000]),
                task + rng.randrange(800000) if finished else None,
                task,
                finished,
            )
            stage = rng.randrange(1, 10)
            insert(
                "return_case",
                stamp(),
                stamp(4) if stage != 1 else None,
                stamp(72) if stage == 8 else None,
                market,
                stage,
                rng.randint(1, 300) if stage == 8 else None,
                int(stage == 6 and rng.random() < 0.1),
            )
            insert(
                "repair_job",
                stamp(),
                stamp(24),
                stamp(24 + rng.randrange(250)) if finished else None,
                market,
                channel,
            )
            insert(
                "analysis_case",
                stamp(),
                market,
                rng.choice(["A", "B"]),
                rng.randrange(2),
                1,
                rng.choice([None, "useful", "unhelpful"]),
            )
            insert(
                "followup_event",
                stamp(),
                stamp(rng.randrange(1, 32)) if finished else None,
                market,
                topic,
            )
            insert(
                "public_reply",
                stamp(),
                market,
                topic,
                rng.choice(["ai", "staff"]),
                closed,
            )
            inbound = rng.randrange(2)
            queued = int(inbound and rng.random() < 0.9)
            connected = rng.randrange(2)
            insert(
                "call_contact",
                stamp(),
                "domestic",
                "inbound" if inbound else "outbound",
                queued,
                connected,
                rng.randrange(90) if queued else None,
                "completed" if connected else "hangup",
            )

    # Explicit boundary rows for edge-case testing
    insert("return_case", "2026-11-10 09:00:00", None, None, "domestic", 1, None, 0)
    insert("return_case", "2026-11-11 09:00:00", "2026-11-11 12:00:00", "2026-11-15 09:00:00", "overseas", 6, 120.0, 1)
    insert("followup_event", "2026-11-12 10:00:00", None, "domestic", "general")

    for table, board in CATALOG.items():
        for day in {m["date"] for m in board["metrics"].values()}:
            db.execute(f"CREATE INDEX ix_{table}_{day} ON {table}({day})")


def main():
    SAMPLE.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=SAMPLE.parent, suffix=".tmp")
    os.close(fd)
    try:
        db = sqlite3.connect(name)
        try:
            populate(db)
            db.commit()
        finally:
            db.close()
        os.replace(name, SAMPLE)
    finally:
        Path(name).unlink(missing_ok=True)
    print(SAMPLE)


if __name__ == "__main__":
    main()
