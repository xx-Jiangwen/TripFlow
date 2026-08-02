"""TripFlow FastAPI 后端 — 暴露 Orchestrator 为 HTTP API"""

import logging
import time
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from src.orchestrator import Orchestrator

logger = logging.getLogger("tripflow")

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
    logger.info(f"━━━ 收到请求: {req.raw_query}")
    t0 = time.time()
    orch = Orchestrator()
    result = await orch.run(req.raw_query)
    elapsed = time.time() - t0
    if result.itinerary and result.itinerary.status != "error":
        logger.info(f"━━━ 请求完成: {len(result.itinerary.days)}天, ¥{result.itinerary.total_cost_estimate:.0f}, 总耗时={elapsed:.1f}s")
        return result.itinerary.model_dump()
    logger.error(f"━━━ 请求失败: 耗时={elapsed:.1f}s, 错误={result.errors}")
    return {"error": "生成失败", "errors": result.errors}


@app.get("/api/health")
async def health():
    return {"status": "ok"}