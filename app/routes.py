from fastapi import APIRouter

from app.modules.auth.auth_route import router as auth_router
from app.modules.analysis.analysis_route import router as analysis_router
from app.modules.analysis.analysis_webhook_route import router as webhook_router
from app.modules.email.email_route import router as email_router

api_router = APIRouter(prefix="/api")
api_router.include_router(auth_router, prefix="/auth", tags=["auth"])
api_router.include_router(analysis_router, prefix="/analyses", tags=["analyses"])
api_router.include_router(email_router, prefix="/email", tags=["email"])
api_router.include_router(webhook_router, prefix="/webhook", tags=["webhook"])
