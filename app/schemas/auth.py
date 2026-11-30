from pydantic import BaseModel, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    email: EmailStr
    # max_length stops someone sending a huge password to slow the server down
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def lowercase_email(cls, value: str) -> str:
        return value.lower()


class LoginRequest(BaseModel):
    email: EmailStr
    # No min_length here: login shouldn't hint at the password rules
    password: str = Field(max_length=128)

    @field_validator("email")
    @classmethod
    def lowercase_email(cls, value: str) -> str:
        return value.lower()


class GuestChatStatus(BaseModel):
    # Whether visitors can chat without an account (GUEST_CHAT_ENABLED)
    enabled: bool


class ClaimGuestRequest(BaseModel):
    # The guest's own token: the only proof that the guest's chats are yours.
    # A guest token is about 150 characters; the cap stops a huge body.
    guest_token: str = Field(min_length=1, max_length=2048)


class ClaimGuestResponse(BaseModel):
    # How many conversations moved to the account: 0 when that guest was
    # already claimed (or deleted)
    moved: int


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
