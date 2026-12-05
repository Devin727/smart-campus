"""로그인과 권한 확인. 비밀번호는 Argon2 해시로 비교하고, 토큰은 HS256 JWT 다.

    401 : 토큰이 없거나 틀렸다 (누구인지 모른다)
    403 : 누구인지는 알지만 권한이 없다
"""
import hmac
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash

import config

ROLES = ("viewer", "manager")

password_hash = PasswordHash.recommended()
# 평문 비밀번호를 메모리에 들고 있지 않도록 시작할 때 해시로 바꿔 둔다. 비어 있는 계정은 만들지 않는다.
USERS = {name: password_hash.hash(pw) for name, pw in config.ACCOUNTS.items() if pw}
# 없는 사용자도 해시 검증을 한 번 거치게 해서 응답 시간으로 계정 유무가 드러나지 않게 한다
DUMMY_HASH = password_hash.hash("dummy-password-for-timing")

bearer = HTTPBearer(auto_error=False)


def unauthorized() -> HTTPException:
    return HTTPException(401, "유효한 로그인이 필요합니다.", headers={"WWW-Authenticate": "Bearer"})


def check_login(username: str, password: str) -> str | None:
    """맞으면 역할을 돌려준다. 이 서비스에서는 사용자 이름이 곧 역할이다."""
    stored = USERS.get(username)
    valid = password_hash.verify(password, stored or DUMMY_HASH)
    return username if valid and stored else None


def make_token(username: str, role: str) -> str:
    now = datetime.now(timezone.utc)
    claims = {"sub": username, "role": role, "iat": now, "exp": now + timedelta(minutes=config.JWT_TTL_MIN)}
    return jwt.encode(claims, config.JWT_SECRET, algorithm="HS256")


def read_token(token: str) -> dict:
    """서명 · 만료 · 필수 항목을 확인한다. 알고리즘을 HS256 으로 고정해 alg=none 같은 토큰을 막는다."""
    try:
        claims = jwt.decode(token, config.JWT_SECRET, algorithms=["HS256"],
                            options={"require": ["sub", "role", "exp"]})
    except jwt.InvalidTokenError:
        raise unauthorized()
    if claims["role"] not in ROLES:
        raise unauthorized()
    return {"username": claims["sub"], "role": claims["role"]}


def current_user(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> dict:
    if credentials is None:
        raise unauthorized()
    return read_token(credentials.credentials)


User = Annotated[dict, Depends(current_user)]


def manager(user: User) -> dict:
    if not hmac.compare_digest(user["role"], "manager"):
        raise HTTPException(403, "manager 권한이 필요합니다.")
    return user


Manager = Annotated[dict, Depends(manager)]
