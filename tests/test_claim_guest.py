"""Keeping a guest's conversations when they sign in: POST /auth/claim-guest,
where a question and a conversation came from (asked_as_guest,
started_as_guest), and why moving them must not change the day's guest counts."""
import logging
import threading
import time
from datetime import timedelta

import jwt
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.security import JWT_ALGORITHM, create_access_token
from app.main import app
from app.models import Conversation, Message, MessageSource, User
from app.models.message import STATUS_FAILED, STATUS_SENDING
from app.services import guests
from tests.test_admin_api import admin  # noqa: F401 (fixture)
from tests.test_failed_messages import migration_db  # noqa: F401 (fixture)
from tests.test_guests import client_from

BEFORE = "090bb5d6384b"  # the migration before guest origin


@pytest.fixture
def setting(monkeypatch):
    return lambda name, value: monkeypatch.setattr(settings, name, value)


def new_guest(client):
    response = client.post("/auth/guest")
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def token_of(headers) -> str:
    return headers["Authorization"].removeprefix("Bearer ")


def start(client, headers) -> int:
    return client.post("/conversations", headers=headers).json()["id"]


def ask(client, headers, cid, content="Is delivery free in Lagos?"):
    return client.post(f"/conversations/{cid}/messages", headers=headers, json={"content": content})


def user_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["id"]


def claim(client, account, guest_token, **headers):
    """POST /auth/claim-guest as account, with guest_token (a token, or a guest's headers)."""
    if isinstance(guest_token, dict):
        guest_token = token_of(guest_token)
    return client.post("/auth/claim-guest", headers={**account, **headers}, json={"guest_token": guest_token})


def owners(db) -> dict[int, int]:
    """conversation id -> owner id"""
    db.expire_all()
    return dict(db.execute(select(Conversation.id, Conversation.user_id)).all())


def guest_exists(db, guest_id) -> bool:
    db.expire_all()
    return db.get(User, guest_id) is not None


def snapshot(db) -> list[tuple]:
    """Every message exactly as saved, with its sources."""
    db.expire_all()
    rows = db.execute(
        select(Message.id, Message.conversation_id, Message.role, Message.content, Message.status,
               Message.sending_since, Message.outcome, Message.asked_as_guest, Message.created_at)
        .order_by(Message.id)
    ).all()
    sources = db.execute(
        select(MessageSource.message_id, MessageSource.document_name, MessageSource.similarity).order_by(MessageSource.id)
    ).all()
    return [tuple(r) for r in rows] + [tuple(s) for s in sources]


@pytest.fixture
def chatted(client, db):
    """A guest with two conversations, one reply with a source: (headers, guest_id, [cid, cid])."""
    headers = new_guest(client)
    first, second = start(client, headers), start(client, headers)
    assert ask(client, headers, first).status_code == 201
    assert ask(client, headers, second, "Can I return shoes?").status_code == 201
    reply = db.scalar(select(Message.id).where(Message.conversation_id == first, Message.role == "assistant"))
    db.add(MessageSource(message_id=reply, document_name="shipping.md", similarity=0.61))
    db.commit()
    return headers, user_id(client, headers), [first, second]


# A successful claim ----------------------------------------------------------


def test_the_guests_conversations_move_to_the_account_and_the_guest_is_deleted(client, db, auth_headers, chatted):
    guest, guest_id, cids = chatted
    account = auth_headers()
    account_id = user_id(client, account)
    before = snapshot(db)

    response = claim(client, account, guest)

    assert response.status_code == 200
    assert response.json() == {"moved": 2}
    assert owners(db) == {cids[0]: account_id, cids[1]: account_id}
    assert not guest_exists(db, guest_id)
    # Moved, not copied: the same messages and sources, with the same ids,
    # statuses and timestamps
    assert snapshot(db) == before
    # The account sees them as its own
    listed = client.get("/conversations", headers=account).json()
    assert sorted(c["id"] for c in listed) == sorted(cids)
    history = client.get(f"/conversations/{cids[0]}/messages", headers=account).json()
    assert [m["role"] for m in history] == ["user", "assistant"]


def test_failed_and_sending_questions_keep_their_status_and_can_still_be_retried(client, db, auth_headers, fake_ai):
    guest = new_guest(client)
    failed_cid, sending_cid = start(client, guest), start(client, guest)
    fake_ai.fail = True
    assert ask(client, guest, failed_cid).status_code == 502
    fake_ai.fail = False
    # A reply still on its way when the guest signs in
    db.add(Message(conversation_id=sending_cid, role="user", content="Still asking", status=STATUS_SENDING,
                   sending_since=func.now(), asked_as_guest=True))
    db.commit()
    before = snapshot(db)
    account = auth_headers()

    assert claim(client, account, guest).json() == {"moved": 2}

    assert snapshot(db) == before
    statuses = dict(db.execute(select(Message.conversation_id, Message.status).where(Message.role == "user")).all())
    assert statuses == {failed_cid: STATUS_FAILED, sending_cid: STATUS_SENDING}
    # The account can retry the question the guest couldn't send
    question = db.scalar(select(Message.id).where(Message.conversation_id == failed_cid))
    assert client.post(f"/conversations/{failed_cid}/messages/{question}/retry", headers=account).status_code == 201


def test_the_old_guest_token_stops_working(client, auth_headers, chatted):
    guest, _, cids = chatted
    assert claim(client, auth_headers(), guest).status_code == 200

    assert client.get("/auth/me", headers=guest).status_code == 401
    assert client.get("/conversations", headers=guest).status_code == 401
    assert client.post("/conversations", headers=guest).status_code == 401
    assert client.get(f"/conversations/{cids[0]}/messages", headers=guest).status_code == 401
    assert ask(client, guest, cids[0]).status_code == 401


def test_the_accounts_own_conversations_stay_and_others_are_untouched(client, db, auth_headers, chatted):
    guest, _, cids = chatted
    account, other = auth_headers(), auth_headers("bola@example.com")
    own, others = start(client, account), start(client, other)
    other_guest = new_guest(client)
    other_guests = start(client, other_guest)

    assert claim(client, account, guest).json() == {"moved": 2}

    account_id, other_id = user_id(client, account), user_id(client, other)
    assert owners(db) == {
        cids[0]: account_id, cids[1]: account_id, own: account_id,
        others: other_id, other_guests: user_id(client, other_guest),
    }


def test_a_guest_with_no_conversations_moves_nothing_and_is_deleted(client, db, auth_headers):
    guest = new_guest(client)
    guest_id = user_id(client, guest)

    assert claim(client, auth_headers(), guest).json() == {"moved": 0}
    assert not guest_exists(db, guest_id)


# Who may claim, and with what ---------------------------------------------------


def test_a_guest_cant_claim(client, db, chatted):
    guest, guest_id, cids = chatted
    other_guest = new_guest(client)

    for caller in (other_guest, guest):  # another guest, or the guest itself
        response = claim(client, caller, guest)
        assert response.status_code == 403
    assert set(owners(db).values()) == {guest_id}
    assert guest_exists(db, guest_id)


def test_an_account_token_is_needed(client, chatted):
    guest = chatted[0]

    assert client.post("/auth/claim-guest", json={"guest_token": token_of(guest)}).status_code == 401
    assert claim(client, {"Authorization": "Bearer not-a-token"}, guest).status_code == 401


def forged(guest_id) -> str:
    # Signed with the wrong key
    return jwt.encode({"sub": str(guest_id), "exp": 9_999_999_999}, "not-the-real-secret-" * 3, algorithm=JWT_ALGORITHM)


@pytest.mark.parametrize("make_token", [
    pytest.param(lambda guest_id, account_id: create_access_token(guest_id, timedelta(seconds=-1)), id="expired"),
    pytest.param(lambda guest_id, account_id: forged(guest_id), id="forged"),
    pytest.param(lambda guest_id, account_id: create_access_token(account_id), id="an account's token"),
    pytest.param(lambda guest_id, account_id: "not-a-token", id="not a token"),
])
def test_a_token_that_isnt_a_valid_guests_is_refused(client, db, auth_headers, chatted, make_token):
    guest, guest_id, cids = chatted
    account = auth_headers()
    other = auth_headers("bola@example.com")
    other_cid = start(client, other)
    before = owners(db)

    response = claim(client, account, make_token(guest_id, user_id(client, other)))

    assert response.status_code == 401
    assert response.json()["code"] == "guest_token_invalid"
    # Nothing moved: not the guest's, nor the other account's
    assert owners(db) == before
    assert before[other_cid] == user_id(client, other)
    assert guest_exists(db, guest_id)
    # And the guest carries on as before
    assert client.get("/auth/me", headers=guest).status_code == 200


def test_the_body_must_have_a_guest_token(client, auth_headers):
    account = auth_headers()

    assert client.post("/auth/claim-guest", headers=account, json={}).status_code == 422
    assert client.post("/auth/claim-guest", headers=account, json={"guest_token": ""}).status_code == 422
    assert client.post("/auth/claim-guest", headers=account, json={"guest_token": "x" * 2049}).status_code == 422


# Claiming twice, and at once ------------------------------------------------------


def test_claiming_the_same_guest_twice_moves_nothing_the_second_time(client, db, auth_headers, chatted):
    guest, _, cids = chatted
    account, other = auth_headers(), auth_headers("bola@example.com")

    assert claim(client, account, guest).json() == {"moved": 2}
    # Again, by the same account or another one
    assert claim(client, account, guest).json() == {"moved": 0}
    assert claim(client, other, guest).json() == {"moved": 0}

    assert set(owners(db).values()) == {user_id(client, account)}


@pytest.fixture
def on_sql(engine):
    """on_sql(starts_with, before=fn, after=fn): run fn when a statement starting so is sent."""
    listeners = []

    def _on(starts_with, before=None, after=None):
        for name, fn in (("before_cursor_execute", before), ("after_cursor_execute", after)):
            if fn:
                def listener(conn, cursor, statement, *args, fn=fn):
                    if statement.startswith(starts_with):
                        fn()
                event.listen(engine, name, listener)
                listeners.append((name, listener))

    yield _on
    for name, listener in listeners:
        event.remove(engine, name, listener)


def run_together(*jobs) -> list:
    """Run each job in its own thread with its own client; their results, in order."""
    results = [None] * len(jobs)

    def run(i, job):
        with TestClient(app, raise_server_exceptions=False) as own:
            results[i] = job(own)

    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    return results


def test_two_claims_at_once_move_the_conversations_exactly_once(client, db, auth_headers, chatted, on_sql):
    guest, guest_id, cids = chatted
    accounts = [auth_headers(), auth_headers("bola@example.com")]
    # Hold the first claim inside its transaction for a moment, so the
    # second one arrives while it's still moving
    on_sql("UPDATE conversations SET user_id", after=lambda: time.sleep(0.3))
    barrier = threading.Barrier(2)

    def claiming(account):
        def job(own):
            barrier.wait()
            return claim(own, account, guest)
        return job

    responses = run_together(*(claiming(a) for a in accounts))

    assert [r.status_code for r in responses] == [200, 200]
    assert sorted(r.json()["moved"] for r in responses) == [0, 2]
    winner = accounts[[r.json()["moved"] for r in responses].index(2)]
    assert set(owners(db).values()) == {user_id(client, winner)}
    assert not guest_exists(db, guest_id)


def test_the_guest_starting_a_conversation_during_its_claim_waits_then_is_signed_out(client, db, auth_headers, chatted,
                                                                                     on_sql):
    guest, guest_id, cids = chatted
    account = auth_headers()
    moved = threading.Event()
    # The guest's request comes in after the conversations have moved but
    # before the guest is deleted: the gap the row lock closes
    on_sql("UPDATE conversations SET user_id", after=moved.set)
    on_sql("DELETE FROM users", before=lambda: time.sleep(0.5))

    def guest_starts(own):
        assert moved.wait(5)
        return own.post("/conversations", headers=guest)

    claimed, started = run_together(lambda own: claim(own, account, guest), guest_starts)

    assert claimed.status_code == 200
    assert claimed.json() == {"moved": 2}
    # It waited for the move, then found its guest gone
    assert started.status_code == 401
    assert set(owners(db).values()) == {user_id(client, account)}
    assert not guest_exists(db, guest_id)


def test_the_move_and_the_delete_happen_together_or_not_at_all(client, db, auth_headers, chatted, on_sql):
    guest, guest_id, cids = chatted
    before = owners(db)

    def fail():
        raise RuntimeError("the database went away")

    on_sql("DELETE FROM users", before=fail)
    with pytest.raises(RuntimeError):
        claim(client, auth_headers(), guest)

    # The conversations didn't move without the guest being deleted
    assert owners(db) == before
    assert guest_exists(db, guest_id)
    assert client.get("/auth/me", headers=guest).status_code == 200


# The per-IP limit ------------------------------------------------------------


def test_10_claims_a_minute_from_one_address(client, auth_headers):
    account = auth_headers()
    assert [claim(client, account, "not-a-token").status_code for _ in range(10)] == [401] * 10

    response = claim(client, account, "not-a-token")

    assert response.status_code == 429
    assert response.json()["code"] == "claim_guest_limit_reached"
    assert 1 <= int(response.headers["retry-after"]) <= 60


def test_behind_renders_proxy_two_visitors_are_counted_separately(client, auth_headers):
    account = auth_headers()
    render_proxy = client_from("10.21.157.68")
    for _ in range(10):
        claim(render_proxy, account, "not-a-token", **{"CF-Connecting-IP": "198.51.100.7"})

    assert claim(render_proxy, account, "not-a-token", **{"CF-Connecting-IP": "198.51.100.7"}).status_code == 429
    # Another visitor through the same proxy has their own count
    assert claim(render_proxy, account, "not-a-token", **{"CF-Connecting-IP": "198.51.100.8"}).status_code == 401
    # X-Forwarded-For, which a client can write, isn't used
    assert claim(render_proxy, account, "not-a-token",
                 **{"CF-Connecting-IP": "198.51.100.7", "X-Forwarded-For": "192.0.2.50"}).status_code == 429


def test_cf_connecting_ip_is_ignored_unless_the_connection_is_renders_proxy(client, auth_headers):
    account = auth_headers()
    direct = client_from("203.0.113.9")
    for i in range(10):
        claim(direct, account, "not-a-token", **{"CF-Connecting-IP": f"198.51.100.{i}"})

    # Writing a new address in the header doesn't get a new count
    assert claim(direct, account, "not-a-token", **{"CF-Connecting-IP": "198.51.100.200"}).status_code == 429


# What's logged ---------------------------------------------------------------


def test_the_guest_token_is_never_logged(client, auth_headers, chatted, caplog):
    guest, guest_id, _ = chatted
    account = auth_headers()
    caplog.set_level(logging.DEBUG)

    claim(client, account, forged(guest_id))
    claim(client, account, guest)

    for token in (token_of(guest), forged(guest_id)):
        assert token not in caplog.text
    # Only ids
    assert f"Guest claimed: guest_id={guest_id} account_id={user_id(client, account)} conversations=2" in caplog.text


def test_the_endpoint_is_documented(client):
    operation = client.get("/openapi.json").json()["paths"]["/auth/claim-guest"]["post"]

    assert {"200", "401", "403", "429"} <= set(operation["responses"])


# Moving doesn't change the day's guest counts --------------------------------


def test_a_guests_conversation_and_questions_are_marked_as_a_guests(client, db):
    headers = new_guest(client)
    cid = start(client, headers)
    assert ask(client, headers, cid).status_code == 201

    assert db.get(Conversation, cid).started_as_guest is True
    rows = db.execute(select(Message.role, Message.asked_as_guest).where(Message.conversation_id == cid)).all()
    # The question is a guest's; the reply is nobody's question
    assert [tuple(r) for r in rows] == [("user", True), ("assistant", False)]


def test_an_accounts_conversation_and_questions_are_not(client, db, auth_headers):
    headers = auth_headers()
    cid = start(client, headers)
    assert ask(client, headers, cid).status_code == 201

    assert db.get(Conversation, cid).started_as_guest is False
    assert db.scalars(select(Message.asked_as_guest).where(Message.conversation_id == cid)).all() == [False, False]


def test_only_a_question_can_be_marked_as_a_guests(client, db):
    headers = new_guest(client)
    cid = start(client, headers)
    db.add(Message(conversation_id=cid, role="assistant", content="A reply", asked_as_guest=True))
    with pytest.raises(IntegrityError, match="ck_messages_asked_as_guest_only_for_questions"):
        db.commit()


def today_guest_questions(db) -> int:
    today = guests.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return guests.guest_questions_since(db, today)


def test_claiming_doesnt_free_up_the_daily_guest_budget(client, db, auth_headers, setting):
    setting("guest_daily_limit", 2)
    account = auth_headers()
    first = new_guest(client)
    cid = start(client, first)
    assert ask(client, first, cid).status_code == 201
    assert ask(client, first, cid, "And to Abuja?").status_code == 201
    assert today_guest_questions(db) == 2

    assert claim(client, account, first).json() == {"moved": 1}

    # Still 2: they were asked as a guest, whoever owns them now
    assert today_guest_questions(db) == 2
    second = new_guest(client)
    refused = ask(client, second, start(client, second))
    assert refused.status_code == 429
    assert refused.json()["code"] == "guest_daily_limit_reached"


def test_the_account_asking_in_a_moved_conversation_doesnt_use_the_guest_budget(client, db, auth_headers, setting):
    setting("guest_daily_limit", 1)
    account = auth_headers()
    guest = new_guest(client)
    cid = start(client, guest)
    assert claim(client, account, guest).json() == {"moved": 1}

    # The account carries on in the conversation the guest started
    assert ask(client, account, cid).status_code == 201

    assert today_guest_questions(db) == 0
    other = new_guest(client)
    assert ask(client, other, start(client, other)).status_code == 201


def test_the_dashboard_still_counts_a_moved_conversation_as_a_guests(client, db, auth_headers, admin):  # noqa: F811
    account = auth_headers()
    guest = new_guest(client)
    assert ask(client, guest, start(client, guest)).status_code == 201
    start(client, account)

    assert claim(client, account, guest).json() == {"moved": 1}

    stats = client.get("/admin/stats?range=7d", headers=admin).json()
    assert stats["conversations"] == 2
    assert stats["guest_conversations"] == 1


# The migration ---------------------------------------------------------------


def test_the_migration_marks_earlier_guest_conversations_and_questions(migration_db):  # noqa: F811
    config, engine = migration_db
    command.upgrade(config, BEFORE)
    with engine.connect() as conn:
        tables_before = columns(conn), checks(conn), indexes(conn)
    with engine.begin() as conn:
        account = conn.execute(text(
            "INSERT INTO users (email, hashed_password) VALUES ('ada@example.com', 'h') RETURNING id"
        )).scalar()
        guest = conn.execute(text("INSERT INTO users (is_guest) VALUES (true) RETURNING id")).scalar()
        for owner, question in ((account, "Ada asks"), (guest, "A guest asks")):
            cid = conn.execute(text("INSERT INTO conversations (user_id) VALUES (:u) RETURNING id"), {"u": owner}).scalar()
            conn.execute(text(
                "INSERT INTO messages (conversation_id, role, content) VALUES (:c, 'user', :q), (:c, 'assistant', 'A reply')"
            ), {"c": cid, "q": question})

    command.upgrade(config, "head")

    with engine.connect() as conn:
        started = conn.execute(text(
            "SELECT u.is_guest, c.started_as_guest FROM conversations c JOIN users u ON u.id = c.user_id ORDER BY c.id"
        )).all()
        asked = conn.execute(text("SELECT content, asked_as_guest FROM messages ORDER BY id")).all()
        assert "ix_messages_guest_questions_created_at" in indexes(conn)
    assert [tuple(r) for r in started] == [(False, False), (True, True)]
    # Only the guest's question; replies are never anyone's question
    assert [tuple(r) for r in asked] == [
        ("Ada asks", False), ("A reply", False), ("A guest asks", True), ("A reply", False),
    ]

    # And it can be undone cleanly, then done again
    command.downgrade(config, BEFORE)
    with engine.connect() as conn:
        assert (columns(conn), checks(conn), indexes(conn)) == tables_before
    command.upgrade(config, "head")


def columns(conn) -> list[tuple[str, str]]:
    return [tuple(r) for r in conn.execute(text(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_name IN ('messages', 'conversations') ORDER BY 1, 2"
    ))]


def checks(conn) -> list[str]:
    return conn.execute(text(
        "SELECT conname FROM pg_constraint WHERE conrelid IN ('messages'::regclass, 'conversations'::regclass) "
        "AND contype = 'c' ORDER BY conname"
    )).scalars().all()


def indexes(conn) -> list[str]:
    return conn.execute(text(
        "SELECT indexname FROM pg_indexes WHERE tablename IN ('messages', 'conversations') ORDER BY indexname"
    )).scalars().all()
