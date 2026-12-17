from fastapi import APIRouter
from app.api.v1.routes import admin, claims, extraction, images, reports, jobs, health, signoff

api_router = APIRouter()

api_router.include_router(health.router, prefix="/health", tags=["Health"])
api_router.include_router(claims.router, prefix="/verify", tags=["Claim Verification"])
api_router.include_router(images.router, prefix="/analyze/image", tags=["Image Analysis"])
api_router.include_router(reports.router, prefix="/analyze/report", tags=["Report Analysis"])
api_router.include_router(jobs.router, prefix="/jobs", tags=["Job Status"])
api_router.include_router(signoff.router, prefix="/jobs", tags=["Clinician Sign-off"])
# P2 review API (plans/P2.md section 4): extraction, page images, row edits, confirm, reopen.
api_router.include_router(extraction.router, prefix="/jobs", tags=["Report Review"])
api_router.include_router(admin.router, prefix="/admin", tags=["Admin"])
