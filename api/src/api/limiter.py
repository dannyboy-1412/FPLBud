from fastapi import Request
from slowapi import Limiter
from slowapi.util import get_remote_address


def limiter_key(request: Request) -> str:
    """The signed-in user, else the caller's address.

    The auth dependency sets `user_id` once the token is verified, and it runs before the
    limiter does. A made-up token never gets one, so it counts against its address.
    """
    user_id = getattr(request.state, "user_id", None)
    if user_id:
        return f"user:{user_id}"
    return get_remote_address(request)


def is_super_request(request: Request) -> bool:
    """True once the auth dependency has marked this request as a super user's."""
    return bool(getattr(request.state, "super_user", False))


limiter = Limiter(key_func=limiter_key, default_limits=[])
