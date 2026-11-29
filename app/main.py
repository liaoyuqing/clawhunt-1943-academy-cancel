"""ASGI entry point.

Run locally with:  uvicorn app.main:app
The address printed by uvicorn in the terminal is the demo endpoint; the port
is chosen by the operator and is deliberately not hard-coded here.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.mini_academy import router as mini_academy_router
from app.db import create_all


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Table creation is handled by Alembic in the customer environment; the
    # local demo runs against a throwaway database and needs the schema.
    create_all()
    yield


app = FastAPI(
    title="Academy Enrollment Service",
    version="1.0.0",
    description="Member mini-program academy module: course enrollment cancellation.",
    lifespan=lifespan,
)
app.include_router(mini_academy_router)


@app.get("/healthz", tags=["ops"])
def healthz() -> dict:
    return {"status": "ok"}
