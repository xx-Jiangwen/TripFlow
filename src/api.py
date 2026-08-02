"""TripFlow FastAPI 后端 — 暴露 Orchestrator 为 HTTP API"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from src.orchestrator import Orchestrator

app = FastAPI(title="TripFlow API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class PlanRequest(BaseModel):
    raw_query: str


@app.post("/api/plan")
async def plan(req: PlanRequest):
    orch = Orchestrator()
    result = await orch.run(req.raw_query)
    if result.itinerary:
        return result.itinerary.model_dump()
    return {"error": "生成失败", "errors": result.errors}


@app.get("/api/health")
async def health():
    return {"status": "ok"}