"""
Indihomes Lead Routing Service (Phase 3).

Single job: both chatbot backends (Indihomes-chatbot-V1 and
Indiihomes-chatbot-phase2) call POST /api/v1/leads/save-and-route after
their own /save-lead-equivalent step finishes, and this service
resolves each recommended project code against Cosmos and notifies
that project's salesperson on WhatsApp via WATI.

Run:
  uvicorn app.main:app --host 0.0.0.0 --port 8080
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.routes import health, leads
from app.repositories import routing_log
from app.services import cosmos_projects
from app.utils.logger import get_logger

logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("indihomes-lead-routing-service starting up")
    yield
    await cosmos_projects.close()
    await routing_log.close()
    logger.info("indihomes-lead-routing-service shut down cleanly")


app = FastAPI(title="Indihomes Lead Routing Service", lifespan=lifespan)

app.include_router(leads.router)
app.include_router(health.router)
