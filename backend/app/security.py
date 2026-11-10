import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings

_bearer = HTTPBearer(auto_error=False)


def require_admin(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings: Settings = Depends(get_settings),
) -> None:
    if creds is None or not secrets.compare_digest(
        creds.credentials.encode(), settings.admin_token.encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid admin token")
