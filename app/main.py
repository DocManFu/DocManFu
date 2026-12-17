import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.formparsers import MultiPartParser

# Allow large file uploads (ENEX files can be multiple GB)
MultiPartParser.max_part_size = 1024 * 1024 * 1024 * 5  # 5 GB

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.bills import router as bills_router
from app.api.documents import router as documents_router
from app.api.events import router as events_router
from app.api.health import router as health_router
from app.api.imports import router as imports_router
from app.api.jobs import router as jobs_router
from app.api.passkeys import router as passkeys_router
from app.api.saved_searches import router as saved_searches_router
from app.api.settings import router as settings_router
from app.api.tags import router as tags_router
from app.core.config import settings

logging.basicConfig(
    level=settings.LOG_LEVEL,
    format="%(asctime)s | %(levelname)-8s | %(name)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error(
        "Unhandled exception on %s %s: %s", request.method, request.url.path, exc
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(passkeys_router)
app.include_router(admin_router)
app.include_router(imports_router)
app.include_router(events_router)
app.include_router(documents_router)
app.include_router(jobs_router)
app.include_router(tags_router)
app.include_router(bills_router)
app.include_router(saved_searches_router)
app.include_router(settings_router)

logger.info("DocManFu %s starting up", settings.APP_VERSION)
