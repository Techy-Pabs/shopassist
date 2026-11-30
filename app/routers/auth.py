import logging
from datetime import timedelta

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import ApiError
from app.core.security import (
    DUMMY_HASH,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.dependencies import get_current_user, get_db
from app.models import Conversation, User
from app.schemas.auth import (
    ClaimGuestRequest,
    ClaimGuestResponse,
    GuestChatStatus,
    LoginRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.user import MeResponse, UserResponse
from app.services import guests
from app.services.client_ip import client_ip
from app.services.rate_limit import SlidingWindowLimit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

INVALID_CREDENTIALS = "Incorrect email or password"

# Guests each client IP may start per hour, so nobody can create endless
# guests to get around the per-guest limit (the daily cap still applies)
guest_creation_limit = SlidingWindowLimit(lambda: settings.guest_create_per_hour, window_seconds=3600)

# Claims each client IP may make per minute, so nobody can try token after
# token quickly (counted in memory, like guest creation)
claim_guest_limit = SlidingWindowLimit(lambda: settings.claim_guest_per_minute, window_seconds=60)

# Login attempts each client IP may make per minute, counting every attempt
login_ip_limit = SlidingWindowLimit(lambda: settings.login_per_minute_per_ip, window_seconds=60)

# Failed logins per email. Each attempt is counted before the password is
# checked, in one locked step, so attempts sent at the same moment can't all
# slip under the limit; a successful login then clears the email's count.
# Every email typed is counted, whether or not it has an account, so the
# limit can't reveal which emails are registered. The account itself is never
# locked. The emails are only held in memory, briefly, and never logged.
login_email_limit = SlidingWindowLimit(
    lambda: settings.login_failures_per_email,
    window_seconds=lambda: settings.login_failure_window_minutes * 60,
)

# One message for both login limits, whoever's email it is
LOGIN_LIMITED_MESSAGE = "Too many sign-in attempts. Please wait a while and try again."

# Accounts each client IP may try to create per hour, counting every attempt
# (an email that's already registered counts too, which also slows anyone
# using register to test which emails have accounts)
register_limit = SlidingWindowLimit(lambda: settings.register_per_hour_per_ip, window_seconds=3600)


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    responses={429: {"description": "register_rate_limited: too many accounts tried from this address, with Retry-After"}},
)
def register(body: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    retry_after = register_limit.hit(client_ip(request))
    if retry_after is not None:
        raise ApiError(
            429, "register_rate_limited", "Too many sign-ups were tried from your connection. Please try again later.",
            retry_after=retry_after,
        )

    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Email already registered")

    user = User(email=body.email, hashed_password=hash_password(body.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # Two sign-ups with the same email at the same moment: the unique
        # index in the database catches the second one.
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Email already registered")
    db.refresh(user)
    return user


@router.post(
    "/login",
    response_model=TokenResponse,
    responses={429: {"description": "login_rate_limited: too many attempts from this address, or failures for this "
                                    "email, with Retry-After"}},
)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    # Both limits are checked before the database is read, so the answer is
    # the same whether or not the email has an account. body.email is
    # already trimmed and lowercased (LoginRequest), so "Ada@Example.com "
    # and "ada@example.com" share one count.
    retry_after = login_ip_limit.hit(client_ip(request))
    if retry_after is None:
        retry_after = login_email_limit.hit(body.email)
    if retry_after is not None:
        raise ApiError(429, "login_rate_limited", LOGIN_LIMITED_MESSAGE, retry_after=retry_after)

    user = db.scalar(select(User).where(User.email == body.email))

    if user is None:
        verify_password(body.password, DUMMY_HASH)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, INVALID_CREDENTIALS)
    if not verify_password(body.password, user.hashed_password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, INVALID_CREDENTIALS)

    login_email_limit.clear(body.email)
    return TokenResponse(access_token=create_access_token(user.id))


@router.get("/guest", response_model=GuestChatStatus)
def guest_chat_status():
    """Whether guest chat is on, so the chat button only promises a greeting
    ("1 new message") when one will really be waiting. Creates nothing."""
    return GuestChatStatus(enabled=settings.guest_chat_enabled)


@router.post(
    "/guest",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    responses={403: {"description": "Guest chat is turned off"}, 429: {"description": "Too many guests from this address"}},
)
def create_guest(request: Request, db: Session = Depends(get_db)):
    """Start chatting without an account: creates a guest and returns its token.

    The token lasts GUEST_TOKEN_HOURS and is the only key to the guest's chat.
    """
    guests.ensure_guest_chat_on()
    # The IP is only held in memory, briefly, never saved
    retry_after = guest_creation_limit.hit(client_ip(request))
    if retry_after is not None:
        raise ApiError(
            429, "guest_create_limit_reached",
            "Too many guest chats were started from your connection. Please try again later, or sign in.",
            retry_after=retry_after,
        )
    guest = User(is_guest=True)
    db.add(guest)
    db.commit()
    return TokenResponse(access_token=create_access_token(guest.id, timedelta(hours=settings.guest_token_hours)))


@router.post(
    "/claim-guest",
    response_model=ClaimGuestResponse,
    responses={
        401: {"description": "No valid account token, or guest_token_invalid: the guest token's signature is wrong, "
                             "it has expired, or it isn't a guest's"},
        403: {"description": "The caller is a guest: only an account can keep a guest's chats"},
        429: {"description": "claim_guest_limit_reached: too many claims from this address, with Retry-After"},
    },
)
def claim_guest(
    body: ClaimGuestRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Move a guest's conversations into the signed-in account, after signing
    in or creating an account, so the customer carries on where they were.

    The guest token in the body is the proof that the chats are the caller's:
    only the browser that chatted as that guest has it. No guest id or
    conversation id is ever taken from the client. All the guest's
    conversations move, with their messages exactly as they are, and the
    guest is deleted, so its token stops working. A guest that's already
    gone (claimed before, or deleted) moves nothing: {"moved": 0}.
    """
    # Never log the guest token or the body: the token is a key to the chats
    retry_after = claim_guest_limit.hit(client_ip(request))
    if retry_after is not None:
        raise ApiError(
            429, "claim_guest_limit_reached", "Too many attempts. Please try again in a minute.",
            retry_after=retry_after,
        )
    if current_user.is_guest:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sign in to an account to keep a guest's chats")

    invalid = ApiError(401, "guest_token_invalid", "That guest chat can't be moved to your account.")
    try:
        guest_id = decode_access_token(body.guest_token)
    except jwt.InvalidTokenError:
        raise invalid

    # One transaction: lock the guest, move its conversations, delete it.
    # The lock makes everything else that needs this guest wait until the
    # move is finished: another claim, and the guest starting a conversation
    # (which then fails, since the guest is gone).
    guest = db.scalar(select(User).where(User.id == guest_id).with_for_update())
    if guest is None:
        # Claimed already (by this request's twin, or earlier), or deleted
        db.rollback()
        return ClaimGuestResponse(moved=0)
    if not guest.is_guest:
        # A real token, but an account's: accounts are never claimed
        db.rollback()
        raise invalid

    moved = db.execute(
        update(Conversation).where(Conversation.user_id == guest.id).values(user_id=current_user.id)
        .execution_options(synchronize_session=False)
    ).rowcount
    db.execute(delete(User).where(User.id == guest.id).execution_options(synchronize_session=False))
    db.commit()
    # Ids only
    logger.info("Guest claimed: guest_id=%s account_id=%s conversations=%s", guest_id, current_user.id, moved)
    return ClaimGuestResponse(moved=moved)


@router.get("/me", response_model=MeResponse)
def me(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    response = MeResponse.model_validate(current_user)
    if current_user.is_guest:
        response.questions_left = guests.questions_left(db, current_user)
        response.question_limit = settings.guest_message_limit
    return response
