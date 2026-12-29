from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ui.services.pipeline_runner import (
    pipeline_runner,
    state_to_dict,
)


router = APIRouter(
    prefix="/api/analysis",
    tags=["analysis"],
)

OLLAMA_TAGS_URL = "http://127.0.0.1:11434/api/tags"


class AnalysisStartRequest(BaseModel):
    case_id: str = Field(min_length=1)
    evidence: str = Field(min_length=1)
    raw: str = Field(min_length=1)

    model: str = "qwen2.5:7b"
    model_interpret: str | None = None
    os_hint: str | None = None

    mode: Literal["assemble", "model"] = "assemble"
    loop: bool = False
    limit: int | None = Field(default=None, ge=1, le=500)
    num_ctx: int | None = Field(default=None, ge=2048, le=131072)
    max_chunks: int | None = Field(default=None, ge=1, le=32)
    artifacts: list[str] | None = None

    volume: int | None = None
    force: bool = False


@router.get("/models")
def list_ollama_models():
    """로컬 Ollama 서버에 설치된 모델 목록을 반환한다."""

    try:
        with urllib.request.urlopen(OLLAMA_TAGS_URL, timeout=2.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
        models = [
            {
                "name": str(entry["name"]),
                "size": entry.get("size"),
            }
            for entry in payload.get("models", [])
            if isinstance(entry, dict) and entry.get("name")
        ]
        return {
            "available": True,
            "models": models,
            "error": None,
        }
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {
            "available": False,
            "models": [],
            "error": str(exc),
        }


@router.get("/active")
async def active_analyses():
    """현재 실행 중인 케이스 목록을 반환한다."""

    return {
        "cases": pipeline_runner.active_cases(),
    }


@router.post("/start")
async def start_analysis(
    request: AnalysisStartRequest,
):
    case_id = request.case_id.strip()
    evidence = request.evidence.strip()
    raw = request.raw.strip()
    model = request.model.strip()

    if not case_id or "/" in case_id or "\\" in case_id or case_id in {".", ".."}:
        raise HTTPException(
            status_code=400,
            detail="올바르지 않은 Case ID입니다.",
        )

    evidence_path = Path(evidence)

    if not evidence_path.exists():
        raise HTTPException(
            status_code=400,
            detail="Evidence Path가 존재하지 않습니다.",
        )

    try:
        state = pipeline_runner.start(
            case_id=case_id,
            evidence=evidence,
            raw=raw,
            model=model,
            model_interpret=request.model_interpret.strip() if request.model_interpret else None,
            os_hint=request.os_hint.strip() if request.os_hint else None,
            mode=request.mode,
            loop=request.loop,
            limit=request.limit,
            num_ctx=request.num_ctx,
            max_chunks=request.max_chunks,
            artifacts=request.artifacts,
            volume=request.volume,
            force=request.force,
        )

    except RuntimeError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=str(exc),
        ) from exc

    return state_to_dict(state)


@router.post("/{case_id}/stop")
async def stop_analysis(
    case_id: str,
):
    try:
        state = pipeline_runner.stop(case_id.strip())
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    return state_to_dict(state)


@router.get("/{case_id}/status")
async def analysis_status(
    case_id: str,
):
    state = pipeline_runner.get_state(case_id)

    if state is None:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown case: {case_id}",
        )

    return state_to_dict(state)
