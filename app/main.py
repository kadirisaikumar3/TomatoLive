from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.models  # Register cross-module foreign keys before the first request.
from app.core.db import engine, get_session
from app.core.errors import error_response, install_errors
from app.modules.dispatch.router import router as offers
from app.modules.evaluation.router import router
from app.modules.orders.router import router as orders
from app.modules.payments.router import router as payments
from app.modules.riders.router import router as riders
from app.modules.support.router import Support, router as support
from app.modules.tracking.router import router as tracking
from app.modules.tracking.service import TrackingHub


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with TrackingHub() as hub:
        app.state.tracking = hub
        app.state.support = Support()
        try:
            yield
        finally:
            app.state.support.observations.close()
            del app.state.support
            del app.state.tracking
    engine.dispose()


app = FastAPI(title="TomatoLive", version="0.2.0", lifespan=lifespan)
install_errors(app)
app.include_router(router)
app.include_router(orders)
app.include_router(payments)
app.include_router(riders)
app.include_router(offers)
app.include_router(tracking)
app.include_router(support)


@app.get("/")
def root():
    return {"service": "TomatoLive", "docs": "/docs"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready", responses={503: error_response("Database unavailable")})
def ready(session: Annotated[Session, Depends(get_session)]):
    session.execute(text("SELECT 1"))
    return {"status": "ready"}
