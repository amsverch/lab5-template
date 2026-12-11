
import os

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientError
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


AUTH0_DOMAIN = os.getenv(
    "AUTH0_DOMAIN",
    "dev-o3favcl7wxkn3ark.us.auth0.com"
)

AUTH0_AUDIENCE = os.getenv(
    "AUTH0_AUDIENCE",
    "https://flight-booking-api"
)

AUTH0_ISSUER = f"https://{AUTH0_DOMAIN}/"
JWKS_URL = f"{AUTH0_ISSUER}.well-known/jwks.json"

bearer_scheme = HTTPBearer(auto_error=False)

# Ключи JWK кэшируются, поэтому Auth0 не вызывается при каждом запросе.
jwks_client = PyJWKClient(JWKS_URL, cache_jwk_set=True)


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)
):
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authorization token is missing"
        )

    if credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization scheme"
        )

    token = credentials.credentials

    try:
        signing_key = jwks_client.get_signing_key_from_jwt(token)

        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=AUTH0_AUDIENCE,
            issuer=AUTH0_ISSUER
        )

        return payload

    except (jwt.PyJWTError, PyJWKClientError):
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token"
        )


def get_username(
    payload: dict = Depends(get_current_user)
):
    username = (
        payload.get("email")
        or payload.get("preferred_username")
        or payload.get("nickname")
        or payload.get("sub")
    )

    if not username:
        raise HTTPException(
            status_code=401,
            detail="Username not found in token"
        )

    return username
