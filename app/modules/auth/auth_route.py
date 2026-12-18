from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.helper.database import get_db
from app.helper.dependencies import get_current_customer
from app.middleware.rate_limit import limiter
from app.modules.auth import auth_service as service
from app.modules.auth.auth_schema import (
    RegisterRequest, LoginRequest, RefreshRequest,
    TokenResponse, MessageResponse, MeResponse,
)

router = APIRouter()


@router.post("/register", response_model=TokenResponse, status_code=201)
@limiter.limit("10/minute")
def register(request: Request, body: RegisterRequest, db: Session = Depends(get_db)):
    return service.register(
        db, body.email, body.password, body.company_name,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/login", response_model=TokenResponse)
@limiter.limit("10/minute")
def login(request: Request, body: LoginRequest, db: Session = Depends(get_db)):
    return service.login(db, body.email, body.password,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"))


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("10/minute")
def refresh(request: Request, body: RefreshRequest, db: Session = Depends(get_db)):
    return service.refresh(db, body.refresh_token,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"))


@router.post("/logout", response_model=MessageResponse)
def logout(request: Request, body: RefreshRequest, db: Session = Depends(get_db)):
    service.logout(db, body.refresh_token)
    return {"status": "ok"}


@router.get("/me", response_model=MeResponse)
def me(customer=Depends(get_current_customer)):
    return service.get_me(customer)
