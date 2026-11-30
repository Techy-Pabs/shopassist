"""Rate limits on signing in and creating accounts.

Login: per client IP, every attempt; per email, failures (any email typed,
registered or not), cleared by a success. Register: per client IP. The
account itself is never locked: the wait ends on its own.
"""
import logging
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import User
from app.routers import auth
from tests.test_guests import Clock, client_from

PASSWORD = "correct-horse"
RENDER_PROXY = "10.21.157.68"  # in TRUSTED_PROXY_NETWORKS


@pytest.fixture
def clock(monkeypatch):
    """One fake clock for the login and register limits, so a test can wait 15 minutes at once."""
    fake = Clock()
    for limit in (auth.login_ip_limit, auth.login_email_limit, auth.register_limit):
        monkeypatch.setattr(limit, "_clock", fake)
    return fake


@pytest.fixture
def ada(register):
    """A real account: ada@example.com."""
    assert register("ada@example.com", PASSWORD).status_code == 201
    auth.register_limit.reset()  # creating it doesn't count against the tests' sign-ups
    return "ada@example.com"


def login(on, email, password="wrong-password", **headers):
    return on.post("/auth/login", json={"email": email, "password": password}, headers=headers)


def statuses(on, email, times, password="wrong-password", **headers) -> list[int]:
    return [login(on, email, password, **headers).status_code for _ in range(times)]


def assert_login_limited(response):
    assert response.status_code == 429
    assert response.json() == {
        "detail": "Too many sign-in attempts. Please wait a while and try again.", "code": "login_rate_limited",
    }
    assert int(response.headers["retry-after"]) >= 1


# Per IP: every attempt -------------------------------------------------------


def test_10_login_attempts_a_minute_from_one_address(client, ada, clock):
    # Different emails, so only the per-IP limit can be reached
    assert [login(client, f"someone{i}@example.com").status_code for i in range(10)] == [401] * 10

    response = login(client, "someone-new@example.com")

    assert_login_limited(response)
    assert response.headers["retry-after"] == "60"
    clock.now += 60
    assert login(client, "someone-new@example.com").status_code == 401


def test_successful_logins_count_towards_the_address_limit_too(client, ada, clock):
    assert statuses(client, ada, 10, PASSWORD) == [200] * 10

    assert_login_limited(login(client, ada, PASSWORD))


def test_behind_renders_proxy_two_visitors_are_counted_separately(client, ada, clock):
    proxy = client_from(RENDER_PROXY)
    for i in range(10):
        login(proxy, f"someone{i}@example.com", **{"CF-Connecting-IP": "198.51.100.7"})

    assert_login_limited(login(proxy, "x@example.com", **{"CF-Connecting-IP": "198.51.100.7"}))
    # Another visitor through the same proxy has their own count
    assert login(proxy, "x@example.com", **{"CF-Connecting-IP": "198.51.100.8"}).status_code == 401
    # X-Forwarded-For, which a client can write, isn't used
    assert_login_limited(
        login(proxy, "x@example.com", **{"CF-Connecting-IP": "198.51.100.7", "X-Forwarded-For": "192.0.2.50"})
    )


def test_spoofed_cf_connecting_ip_from_an_untrusted_address_is_ignored(client, ada, clock):
    direct = client_from("203.0.113.9")
    for i in range(10):
        login(direct, f"someone{i}@example.com", **{"CF-Connecting-IP": f"198.51.100.{i}"})

    # Writing a new address in the header doesn't get a new count
    assert_login_limited(login(direct, "x@example.com", **{"CF-Connecting-IP": "198.51.100.200"}))


def test_spoofed_x_forwarded_for_from_an_untrusted_address_is_ignored(client, ada, clock):
    direct = client_from("203.0.113.9")
    for i in range(10):
        login(direct, f"someone{i}@example.com", **{"X-Forwarded-For": f"198.51.100.{i}"})

    assert_login_limited(login(direct, "x@example.com", **{"X-Forwarded-For": "198.51.100.200"}))


def test_an_attempt_refused_by_the_address_limit_isnt_counted_against_the_email(client, ada, clock):
    for i in range(10):
        login(client, f"someone{i}@example.com")
    for _ in range(5):
        assert_login_limited(login(client, ada))

    # From another address, ada has all 5 tries
    elsewhere = client_from("203.0.113.9")
    assert statuses(elsewhere, ada, 4) == [401] * 4
    assert login(elsewhere, ada, PASSWORD).status_code == 200


def test_an_invalid_body_isnt_counted(client, ada, clock):
    for _ in range(15):
        assert client.post("/auth/login", json={"email": "not-an-email", "password": "x"}).status_code == 422

    assert login(client, ada, PASSWORD).status_code == 200


# Per email: failures ---------------------------------------------------------


def test_5_failures_for_an_email_then_even_the_right_password_waits(client, ada, clock):
    assert statuses(client, ada, 5) == [401] * 5

    response = login(client, ada, PASSWORD)

    assert_login_limited(response)
    assert response.headers["retry-after"] == "900"


def test_the_wait_is_until_the_oldest_failure_leaves_the_15_minutes(client, ada, clock):
    login(client, ada)
    clock.now += 100
    statuses(client, ada, 4)

    assert login(client, ada, PASSWORD).headers["retry-after"] == "800"


def test_unknown_emails_are_counted_the_same(client, clock):
    assert statuses(client, "nobody@example.com", 5) == [401] * 5

    assert_login_limited(login(client, "nobody@example.com"))


def test_a_wrong_password_and_an_unknown_email_get_the_identical_429(client, ada, clock):
    real, unknown = client_from("203.0.113.1"), client_from("203.0.113.2")
    statuses(real, ada, 5)
    statuses(unknown, "nobody@example.com", 5)

    from_real = login(real, ada)
    from_real_right_password = login(real, ada, PASSWORD)
    from_unknown = login(unknown, "nobody@example.com")

    for response in (from_real, from_real_right_password, from_unknown):
        assert_login_limited(response)
    assert from_real.status_code == from_unknown.status_code == from_real_right_password.status_code
    assert from_real.content == from_unknown.content == from_real_right_password.content
    assert dict(from_real.headers) == dict(from_unknown.headers) == dict(from_real_right_password.headers)


def test_the_email_is_counted_whatever_its_case_and_spaces(client, ada, clock):
    for typed in ("Ada@example.com", "ADA@example.com", " ada@Example.COM ", "aDa@EXAMPLE.com", "ada@example.com"):
        assert login(client, typed).status_code == 401

    assert_login_limited(login(client, "AdA@example.com", PASSWORD))


def test_a_success_clears_the_emails_failures(client, ada, clock):
    assert statuses(client, ada, 4) == [401] * 4
    assert login(client, ada, PASSWORD).status_code == 200
    clock.now += 60  # only so the address limit (10 a minute) doesn't get in the way

    # 5 more tries, as if none had failed
    assert statuses(client, ada, 5) == [401] * 5
    assert_login_limited(login(client, ada))


def test_one_emails_failures_dont_affect_another(client, ada, register, clock):
    assert register("bola@example.com", PASSWORD).status_code == 201
    statuses(client, ada, 5)

    assert login(client, "bola@example.com", PASSWORD).status_code == 200


def test_the_account_is_never_locked_the_right_password_works_after_the_wait(client, db, ada, clock):
    before = db.execute(select(User.__table__)).all()
    statuses(client, ada, 5)
    assert_login_limited(login(client, ada, PASSWORD))

    clock.now += 900

    assert login(client, ada, PASSWORD).status_code == 200
    db.expire_all()
    assert db.execute(select(User.__table__)).all() == before  # nothing about the account changed


def test_failures_at_the_same_moment_cant_get_past_5(client, ada, clock, monkeypatch):
    # Slow the password check, so all ten are in flight at once
    real_verify = auth.verify_password
    started = threading.Barrier(5, timeout=5)

    def slow_verify(password, hashed):
        try:
            started.wait()
        except threading.BrokenBarrierError:
            pass
        return real_verify(password, hashed)

    monkeypatch.setattr(auth, "verify_password", slow_verify)
    results = [None] * 10

    def attempt(i):
        with TestClient(app, client=(f"203.0.113.{i}", 50000), raise_server_exceptions=False) as own:
            results[i] = login(own, ada).status_code

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)

    assert sorted(results) == [401] * 5 + [429] * 5


def test_the_email_is_never_logged(client, ada, clock, caplog):
    caplog.set_level(logging.DEBUG)
    statuses(client, ada, 6)
    statuses(client, "nobody@example.com", 6)

    assert "ada@example.com" not in caplog.text
    assert "nobody@example.com" not in caplog.text


# Register --------------------------------------------------------------------


def sign_up(on, email, **headers):
    return on.post("/auth/register", json={"email": email, "password": PASSWORD}, headers=headers)


def test_5_sign_ups_an_hour_from_one_address(client, clock):
    assert [sign_up(client, f"new{i}@example.com").status_code for i in range(5)] == [201] * 5

    response = sign_up(client, "one-more@example.com")

    assert response.status_code == 429
    assert response.json() == {
        "detail": "Too many sign-ups were tried from your connection. Please try again later.",
        "code": "register_rate_limited",
    }
    assert response.headers["retry-after"] == "3600"
    clock.now += 3600
    assert sign_up(client, "one-more@example.com").status_code == 201


def test_sign_ups_with_an_email_already_registered_count_too(client, ada, clock):
    assert [sign_up(client, ada).status_code for _ in range(5)] == [400] * 5

    assert sign_up(client, "new@example.com").status_code == 429


def test_an_invalid_sign_up_isnt_counted(client, clock):
    for _ in range(10):
        assert client.post("/auth/register", json={"email": "new@example.com", "password": "short"}).status_code == 422

    assert sign_up(client, "new@example.com").status_code == 201


def test_sign_ups_behind_renders_proxy_are_counted_per_visitor(client, clock):
    proxy = client_from(RENDER_PROXY)
    for i in range(5):
        sign_up(proxy, f"new{i}@example.com", **{"CF-Connecting-IP": "198.51.100.7"})

    assert sign_up(proxy, "a@example.com", **{"CF-Connecting-IP": "198.51.100.7"}).status_code == 429
    assert sign_up(proxy, "b@example.com", **{"CF-Connecting-IP": "198.51.100.8"}).status_code == 201
    # Spoofed headers from an untrusted address don't get a new count
    direct = client_from("203.0.113.9")
    for i in range(5):
        sign_up(direct, f"d{i}@example.com", **{"CF-Connecting-IP": f"198.51.100.{i}", "X-Forwarded-For": f"192.0.2.{i}"})
    assert sign_up(direct, "c@example.com", **{"CF-Connecting-IP": "198.51.100.99"}).status_code == 429


def test_the_limits_are_documented(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "login_rate_limited" in paths["/auth/login"]["post"]["responses"]["429"]["description"]
    assert "register_rate_limited" in paths["/auth/register"]["post"]["responses"]["429"]["description"]
