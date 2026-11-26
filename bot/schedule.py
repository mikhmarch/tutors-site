"""Recurring Moscow hours and persistent lesson reservations."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MOSCOW = timezone(timedelta(hours=3), "МСК")
LESSON_MINUTES = 60
BOOKING_DAYS = 14


def hours(day: date) -> range:
    return range(10, 18) if day.weekday() < 5 else range(11, 17)


def slot_start(day: date, hour: int) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=MOSCOW).timestamp())


def scheduled_hour(starts_at: int) -> bool:
    local = datetime.fromtimestamp(starts_at, MOSCOW)
    return local.hour in hours(local.date()) and starts_at == slot_start(local.date(), local.hour)


@dataclass(frozen=True)
class Reservation:
    id: int
    tutor: str
    starts_at: int
    user_id: int | None
    subject: str | None


class Schedule:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS reservations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tutor TEXT NOT NULL,
                    starts_at INTEGER NOT NULL,
                    user_id INTEGER,
                    subject TEXT,
                    UNIQUE (tutor, starts_at),
                    CHECK ((user_id IS NULL) = (subject IS NULL))
                )
            """)

    def available(self, tutors: list[str], first: date, days: int) -> dict[date, list[tuple[str, int]]]:
        now = datetime.now(MOSCOW)
        with closing(self._connect()) as connection:
            occupied = {
                (row["tutor"], row["starts_at"])
                for row in connection.execute(
                    "SELECT tutor, starts_at FROM reservations WHERE starts_at >= ? AND starts_at < ?",
                    (slot_start(first, 0), slot_start(first + timedelta(days=days), 0)),
                )
            }

        available = {}
        for offset in range(days):
            day = first + timedelta(days=offset)
            if not now.date() <= day < now.date() + timedelta(days=BOOKING_DAYS):
                continue
            openings = []
            for hour in hours(day):
                start = slot_start(day, hour)
                if start > now.timestamp():
                    openings.extend((tutor, start) for tutor in tutors if (tutor, start) not in occupied)
            if openings:
                available[day] = openings
        return available

    def book(self, tutor: str, starts_at: int, user_id: int, subject: str) -> Reservation | None:
        now = datetime.now(MOSCOW)
        if not now.timestamp() < starts_at < slot_start(now.date() + timedelta(days=BOOKING_DAYS), 0):
            return None
        if not scheduled_hour(starts_at):
            return None
        with closing(self._connect()) as connection, connection:
            result = connection.execute(
                """INSERT INTO reservations (tutor, starts_at, user_id, subject) VALUES (?, ?, ?, ?)
                   ON CONFLICT (tutor, starts_at) DO NOTHING""",
                (tutor, starts_at, user_id, subject),
            )
        return Reservation(result.lastrowid, tutor, starts_at, user_id, subject) if result.rowcount else None

    def upcoming(self, user_id: int) -> list[Reservation]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM reservations WHERE user_id = ? AND starts_at > ? ORDER BY starts_at",
                (user_id, datetime.now(MOSCOW).timestamp()),
            ).fetchall()
        return [Reservation(**row) for row in rows]

    def cancel(self, reservation_id: int, user_id: int) -> Reservation | None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM reservations WHERE id = ? AND user_id = ? AND starts_at > ?",
                (reservation_id, user_id, datetime.now(MOSCOW).timestamp()),
            ).fetchone()
            if row:
                connection.execute("DELETE FROM reservations WHERE id = ?", (reservation_id,))
        return Reservation(**row) if row else None

    def close(self, tutor: str, starts_at: int) -> bool:
        with closing(self._connect()) as connection, connection:
            result = connection.execute(
                "INSERT INTO reservations (tutor, starts_at) VALUES (?, ?) ON CONFLICT (tutor, starts_at) DO NOTHING",
                (tutor, starts_at),
            )
        return result.rowcount == 1

    def reopen(self, tutor: str, starts_at: int) -> bool:
        with closing(self._connect()) as connection, connection:
            result = connection.execute(
                "DELETE FROM reservations WHERE tutor = ? AND starts_at = ? AND user_id IS NULL",
                (tutor, starts_at),
            )
        return result.rowcount == 1
