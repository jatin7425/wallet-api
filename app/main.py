from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import get_settings
from app.database.connection import engine
from app.models.account import Base
from app.routers.accounts import router as accounts_router
from app.routers.transfers import router as transfers_router


def create_app(database_engine: AsyncEngine = engine) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with database_engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield
        await database_engine.dispose()

    application = FastAPI(title=get_settings().app_name, lifespan=lifespan)

    @application.get("/health", tags=["health"])
    async def health_check() -> dict[str, str]:
        return {"status": "ok"}

    application.include_router(accounts_router)
    application.include_router(transfers_router)
    return application


app = create_app()
