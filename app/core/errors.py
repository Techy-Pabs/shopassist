class ApiError(Exception):
    """An error the client can act on: sent as {"detail": message, "code": code},
    with Retry-After when waiting would help (see app/main.py).

    Used for the rate limits (guest creation, claims, login, register) and
    for guest chat's refusals.
    """

    def __init__(self, status_code: int, code: str, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retry_after = retry_after
