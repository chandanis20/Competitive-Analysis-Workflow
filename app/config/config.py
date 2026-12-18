from __future__ import annotations

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: SecretStr

    AUTH_JWT_SECRET: SecretStr
    AUTH_JWT_ALGORITHM: str = Field(default="HS256")

    AUTH_ACCESS_TOKEN_TTL: int = Field(default=900, ge=60, le=86400)
    AUTH_REFRESH_TOKEN_TTL: int = Field(default=2_592_000, ge=3600, le=7_776_000)

    AUTH_RATE_LIMIT: str = Field(default="10/minute")

    CORS_ORIGINS: str = Field(default="")

    LOG_LEVEL: str = Field(default="INFO")

    TOKEN_ISSUER: str = Field(default="competitive-analysis-api")
    TOKEN_AUDIENCE: str = Field(default="competitive-analysis-client")

    AUTH_MAX_FAILED_LOGINS: int = Field(default=5, ge=1, le=100)
    AUTH_LOCKOUT_MINUTES: int = Field(default=15, ge=1, le=1440)

    N8N_WEBHOOK_URL: str = Field(default="")
    N8N_CALLBACK_SECRET: SecretStr | None = Field(default=None)
    N8N_CALLBACK_TOKEN: SecretStr | None = Field(default=None)
    N8N_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=120)
    PUBLIC_API_BASE_URL: str = Field(default="http://127.0.0.1:8080")
    ANALYSIS_RUN_TIMEOUT_MINUTES: int = Field(default=15, ge=1, le=1440)
    GOOGLE_CLIENT_ID: str = Field(default="")
    GOOGLE_CLIENT_SECRET: SecretStr | None = Field(default=None)
    GOOGLE_REDIRECT_URI: str = Field(default="http://127.0.0.1:8082/api/email/callback")
    EMAIL_ENCRYPTION_KEY: SecretStr | None = Field(default=None)
    EMAIL_OAUTH_STATE_TTL: int = Field(default=600, ge=60, le=3600)
    EMAIL_TIMEOUT_SECONDS: int = Field(default=20, ge=1, le=120)

    def email_enabled(self) -> bool:
        return bool(
            self.GOOGLE_CLIENT_ID.strip()
            and self.GOOGLE_CLIENT_SECRET
            and self.GOOGLE_CLIENT_SECRET.get_secret_value().strip()
            and self.EMAIL_ENCRYPTION_KEY
            and self.EMAIL_ENCRYPTION_KEY.get_secret_value().strip()
        )

    def n8n_enabled(self) -> bool:
        return bool(
            self.N8N_WEBHOOK_URL.strip()
            and self.N8N_CALLBACK_SECRET
            and self.N8N_CALLBACK_SECRET.get_secret_value().strip()
        )

    @field_validator("AUTH_JWT_SECRET", mode="after")
    @classmethod
    def _validate_jwt_secret(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value()
        _REJECT = {"changeme", "secret", "test", "placeholder", "xxx", ""}
        if raw.strip().lower() in _REJECT:
            raise ValueError("AUTH_JWT_SECRET must not be a placeholder value")
        if len(raw) < 32:
            raise ValueError("AUTH_JWT_SECRET must be at least 32 characters")
        return v

    @field_validator("DATABASE_URL", mode="after")
    @classmethod
    def _validate_database_url(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value()
        _REJECT = {"changeme", "secret", "test", "placeholder", "xxx", ""}
        if raw.strip().lower() in _REJECT:
            raise ValueError("DATABASE_URL must not be a placeholder value")
        if not raw.startswith("postgresql"):
            raise ValueError(
                "DATABASE_URL must start with 'postgresql'. SQLite is no longer "
                "supported; start the database with `docker compose up -d postgres`"
            )
        return v

    @field_validator("EMAIL_ENCRYPTION_KEY", mode="after")
    @classmethod
    def _validate_email_key(cls, v: SecretStr | None) -> SecretStr | None:
        if v is None or not v.get_secret_value().strip():
            return v
        raw = v.get_secret_value().strip()
        _REJECT = {"changeme", "secret", "test", "placeholder", "xxx"}
        if raw.lower() in _REJECT:
            raise ValueError("EMAIL_ENCRYPTION_KEY must not be a placeholder value")
        try:
            from cryptography.fernet import Fernet

            Fernet(raw.encode())
        except Exception as exc:
            raise ValueError(
                "EMAIL_ENCRYPTION_KEY must be a valid Fernet key — generate one with "
                '`python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"`'
            ) from exc
        return v

    def get_cors_origins(self) -> list[str]:
        if not self.CORS_ORIGINS.strip():
            return []
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


settings: Settings | None = None


def get_settings() -> Settings:
    global settings
    if settings is None:
        settings = Settings()  
    return settings


def validate_settings_or_exit() -> Settings:
    import sys
    try:
        return get_settings()
    except Exception as e:
        print(f"FATAL: configuration error — {e}", file=sys.stderr)
        sys.exit(1)
