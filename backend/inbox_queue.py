#!/usr/bin/env python3
"""Inklur inbox queue engine for background email polling and notifications."""

import os
import sqlite3
from contextlib import closing

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("INKLUR_DB_PATH", os.path.join(BASE_DIR, "inklur.db"))


def ensure_inbox_schema():
    """Create or safely migrate inbox tracking tables."""
    try:
        with closing(sqlite3.connect(DB_PATH, timeout=10)) as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS inbox_queue_items (
                    user_email TEXT NOT NULL,
                    email_id TEXT NOT NULL,
                    sender_name TEXT,
                    sender_email TEXT,
                    subject TEXT,
                    snippet TEXT,
                    proposed_reply TEXT,
                    thread_id TEXT,
                    is_automated INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    classification TEXT NOT NULL DEFAULT 'personal_or_work',
                    notification_text TEXT,
                    reply_required INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (user_email, email_id)
                )"""
            )

            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(inbox_queue_items)"
                ).fetchall()
            }

            migrations = {
                "proposed_reply": "ALTER TABLE inbox_queue_items ADD COLUMN proposed_reply TEXT",
                "thread_id": "ALTER TABLE inbox_queue_items ADD COLUMN thread_id TEXT",
                "classification": (
                    "ALTER TABLE inbox_queue_items ADD COLUMN "
                    "classification TEXT NOT NULL DEFAULT 'personal_or_work'"
                ),
                "notification_text": (
                    "ALTER TABLE inbox_queue_items ADD COLUMN notification_text TEXT"
                ),
                "reply_required": (
                    "ALTER TABLE inbox_queue_items ADD COLUMN "
                    "reply_required INTEGER NOT NULL DEFAULT 1"
                ),
            }

            for column, statement in migrations.items():
                if column not in columns:
                    connection.execute(statement)

            connection.commit()
    except sqlite3.Error:
        raise


def poll_new_emails(user_email):
    """Fetch pending inbox notifications for the user."""
    ensure_inbox_schema()
    try:
        with closing(sqlite3.connect(DB_PATH, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """SELECT email_id, sender_name, sender_email, subject,
                          snippet, proposed_reply, thread_id, is_automated,
                          status, classification, notification_text,
                          reply_required
                   FROM inbox_queue_items
                   WHERE lower(user_email) = lower(?) AND status = 'pending'
                   ORDER BY created_at DESC LIMIT 50""",
                (user_email,),
            ).fetchall()
            return [dict(row) for row in rows]
    except sqlite3.Error:
        raise


def get_pending_item(user_email, email_id):
    """Get one pending email for review."""
    ensure_inbox_schema()
    try:
        with closing(sqlite3.connect(DB_PATH, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                """SELECT email_id, sender_name, sender_email, subject,
                          snippet, proposed_reply, thread_id, is_automated,
                          status, classification, notification_text,
                          reply_required
                   FROM inbox_queue_items
                   WHERE lower(user_email) = lower(?)
                     AND email_id = ? AND status = 'pending'""",
                (user_email, email_id),
            ).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        raise


def save_proposed_reply(user_email, email_id, reply):
    """Persist a draft without changing the email's pending status."""
    ensure_inbox_schema()
    try:
        with closing(sqlite3.connect(DB_PATH, timeout=10)) as connection:
            cursor = connection.execute(
                """UPDATE inbox_queue_items
                   SET proposed_reply = ?
                   WHERE lower(user_email) = lower(?)
                     AND email_id = ? AND status = 'pending'""",
                (
                    str(reply or "")[:10000],
                    str(user_email or "").strip(),
                    str(email_id or "").strip(),
                ),
            )
            connection.commit()

            if cursor.rowcount == 1:
                return True

            row = connection.execute(
                """SELECT status FROM inbox_queue_items
                   WHERE lower(user_email) = lower(?) AND email_id = ?""",
                (user_email, email_id),
            ).fetchone()
            return bool(row and row[0] == "sent")
    except sqlite3.Error:
        return False


def ignore_item(user_email, email_id):
    """Dismiss a pending notification and confirm the stored result."""
    ensure_inbox_schema()

    with closing(sqlite3.connect(DB_PATH, timeout=10)) as connection:
        cursor = connection.execute(
            """UPDATE inbox_queue_items
               SET status = 'ignored'
               WHERE lower(user_email) = lower(?)
                 AND email_id = ?
                 AND status = 'pending'""",
            (user_email, email_id),
        )
        connection.commit()

        if cursor.rowcount == 1:
            return True

        row = connection.execute(
            """SELECT status FROM inbox_queue_items
               WHERE lower(user_email) = lower(?)
                 AND email_id = ?""",
            (user_email, email_id),
        ).fetchone()

        return bool(row and row[0] == "ignored")


def mark_sent(user_email, email_id):
    """Mark an inbox notification as sent and report whether it was updated."""
    try:
        ensure_inbox_schema()
        with closing(sqlite3.connect(DB_PATH, timeout=10)) as connection:
            cursor = connection.execute(
                """UPDATE inbox_queue_items SET status = 'sent'
                   WHERE lower(user_email) = lower(?) AND email_id = ?
                     AND status = 'pending'""",
                (user_email, email_id),
            )
            connection.commit()
            return cursor.rowcount == 1
    except sqlite3.Error:
        return False


def enqueue_email(user_email, record):
    """Store a discovered Gmail message once and verify duplicate records."""
    ensure_inbox_schema()
    record = record or {}

    email_id = str(record.get("email_id") or "").strip()
    if not email_id:
        raise ValueError("Gmail message ID is missing.")

    classification = str(
        record.get("classification") or "personal_or_work"
    )[:80]
    notification_text = str(
        record.get("notification_text")
        or "New email notification. Select View to review."
    )[:1000]
    reply_required = 1 if record.get("reply_required", True) else 0
    is_automated = 1 if record.get("is_automated", False) else 0
    normalized_user = str(user_email or "").strip().lower()

    if not normalized_user:
        raise ValueError("User email is missing.")

    with closing(sqlite3.connect(DB_PATH, timeout=10)) as connection:
        cursor = connection.execute(
            """INSERT OR IGNORE INTO inbox_queue_items
               (user_email, email_id, sender_name, sender_email, subject,
                snippet, proposed_reply, thread_id, is_automated, status,
                classification, notification_text, reply_required)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)""",
            (
                normalized_user,
                email_id,
                str(record.get("sender") or "")[:250],
                str(record.get("email") or "")[:320],
                str(record.get("subject") or "")[:500],
                str(record.get("snippet") or "")[:2000],
                str(record.get("proposed_reply") or "")[:10000],
                str(record.get("thread_id") or "")[:250],
                is_automated,
                classification,
                notification_text,
                reply_required,
            ),
        )
        connection.commit()

        if cursor.rowcount == 1:
            return True

        existing = connection.execute(
            """SELECT 1 FROM inbox_queue_items
               WHERE lower(user_email) = lower(?)
                 AND email_id = ?""",
            (normalized_user, email_id),
        ).fetchone()

        if existing:
            return True

        raise sqlite3.IntegrityError(
            "Email could not be confirmed in the inbox queue."
        )
