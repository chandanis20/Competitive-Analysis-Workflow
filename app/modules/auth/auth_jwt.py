from __future__ import annotations

import time
import uuid

from joserfc import jwt
from joserfc.jwk import OctKey

from app.config.config import get_settings
from app.helper.compression import gzip_compress, gzip_decompress

MAX_BEARER_BYTES = 4096
CLOCK_LEEWAY = 60


def encode_token(claims: dict) -> str:
    settings = get_settings()
    key = OctKey.import_key(settings.AUTH_JWT_SECRET.get_secret_value().encode())
    header = {"alg": settings.AUTH_JWT_ALGORITHM, "typ": "JWT"}
    raw_jwt = jwt.encode(header, claims, key, algorithms=[settings.AUTH_JWT_ALGORITHM])
    return gzip_compress(raw_jwt)


def decode_token(token_str: str) -> dict:
    if len(token_str.encode()) > MAX_BEARER_BYTES:
        raise ValueError("Bearer token exceeds maximum size")
    raw_jwt = gzip_decompress(token_str)
    settings = get_settings()
    key = OctKey.import_key(settings.AUTH_JWT_SECRET.get_secret_value().encode())
    token = jwt.decode(raw_jwt, key, algorithms=[settings.AUTH_JWT_ALGORITHM])
    return token.claims


def build_access_claims(customer_id: str, token_version: int, family_id: str) -> dict:
    settings = get_settings()
    now = int(time.time())
    return {
        "iss": settings.TOKEN_ISSUER,
        "aud": settings.TOKEN_AUDIENCE,
        "sub": customer_id,
        "iat": now,
        "nbf": now,
        "exp": now + settings.AUTH_ACCESS_TOKEN_TTL,
        "jti": uuid.uuid4().hex,
        "typ": "access",
        "tv": token_version,
        "sid": family_id,
    }


def validate_access_claims(claims: dict) -> dict:
    settings = get_settings()
    now = int(time.time())

    required = ("iss", "aud", "sub", "iat", "nbf", "exp", "jti", "typ", "tv", "sid")
    for field in required:
        if field not in claims:
            raise ValueError(f"Missing claim: {field}")

    if claims["iss"] != settings.TOKEN_ISSUER:
        raise ValueError("Invalid issuer")
    if claims["aud"] != settings.TOKEN_AUDIENCE:
        raise ValueError("Invalid audience")
    if claims["typ"] != "access":
        raise ValueError("Invalid token type")
    if claims["exp"] < now - CLOCK_LEEWAY:
        raise ValueError("Token expired")
    if claims["nbf"] > now + CLOCK_LEEWAY:
        raise ValueError("Token not yet valid")
    if claims["iat"] > now + CLOCK_LEEWAY:
        raise ValueError("Token issued in the future")

    return claims
