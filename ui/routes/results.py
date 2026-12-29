from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from ui.evidence_refs import EVIDENCE_FILES


router = APIRouter(
    prefix="/api/results",
    tags=["results"],
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CASES_DIR = PROJECT_ROOT / "cases"


def _case_dir(case_id: str) -> Path:
    """Case ID에 해당하는 케이스 디렉터리를 반환한다."""

    safe_case_id = case_id.strip()

    if not safe_case_id:
        raise HTTPException(
            status_code=400,
            detail="Case ID가 비어 있습니다.",
        )

    if safe_case_id in {".", ".."}:
        raise HTTPException(
            status_code=400,
            detail="잘못된 Case ID입니다.",
        )

    if "/" in safe_case_id or "\\" in safe_case_id:
        raise HTTPException(
            status_code=400,
            detail="Case ID에는 경로 구분자를 사용할 수 없습니다.",
        )

    return CASES_DIR / safe_case_id


def _read_json_optional(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    """JSONL 파일을 안전하게 읽는다."""

    events: list[dict[str, Any]] = []

    if not path.exists():
        return events

    try:
        with path.open(
            "r",
            encoding="utf-8",
        ) as file:
            for line_number, line in enumerate(
                file,
                start=1,
            ):
                line = line.strip()

                if not line:
                    continue

                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    events.append(
                        {
                            "stage": "ui",
                            "type": "parse_error",
                            "action": "skip",
                            "detail": {
                                "message": (
                                    f"errors.jsonl {line_number}번째 줄을 "
                                    f"JSON으로 읽을 수 없습니다: {exc}"
                                )
                            },
                        }
                    )
                    continue

                if isinstance(event, dict):
                    events.append(event)

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"errors.jsonl을 읽을 수 없습니다: {exc}",
        ) from exc

    return events


def _summarize_errors(
    events: list[dict[str, Any]],
) -> dict[str, int]:
    """Errors 패널에서 사용할 action별 집계를 만든다."""

    retry = 0
    skip = 0
    abort = 0

    for event in events:
        action = event.get("action")

        if action == "retry":
            retry += 1
        elif action == "skip":
            skip += 1
        elif action == "abort":
            abort += 1

    return {
        "total": len(events),
        "retry": retry,
        "skip": skip,
        "abort": abort,
    }


def _evidence_prefix(ref: str) -> str:
    """Evidence Ref에서 prefix를 추출한다."""

    if "#" not in ref:
        raise HTTPException(
            status_code=400,
            detail="올바르지 않은 Evidence Ref입니다.",
        )

    prefix, identifier = ref.split("#", maxsplit=1)
    prefix = prefix.strip().upper()
    identifier = identifier.strip()

    if not prefix or not identifier:
        raise HTTPException(
            status_code=400,
            detail="올바르지 않은 Evidence Ref입니다.",
        )

    return prefix


def _find_evidence_record(
    jsonl_path: Path,
    ref: str,
) -> tuple[dict[str, Any] | None, int | None]:
    """Stage 04 JSONL 파일을 한 줄씩 읽으면서 ref가 일치하는 원본 레코드를 찾는다."""

    if not jsonl_path.exists():
        return None, None

    try:
        with jsonl_path.open("r", encoding="utf-8") as file:
            for line_number, line in enumerate(file, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("ref") == ref:
                    return record, line_number
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Evidence JSONL을 읽을 수 없습니다: {exc}",
        ) from exc

    return None, None


def _record_timestamp(record: dict[str, Any]) -> str | None:
    """레코드에서 대표 타임스탬프 문자열을 추출한다."""

    for key in ("timestamp", "si_ctime", "si_mtime", "fn_ctime", "last_write"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    fields = record.get("fields")
    if isinstance(fields, dict):
        for key in ("UtcTime", "TimeCreated", "timestamp"):
            value = fields.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _record_preview(record: dict[str, Any]) -> str:
    """테이블 목록에 표시할 짧은 요약 문자열을 만든다."""

    parts: list[str] = []
    for key in ("path", "name", "key_path"):
        value = record.get(key)
        if value:
            parts.append(str(value))
            break
    if record.get("event_id") is not None:
        parts.append(f"EID {record['event_id']}")
    fields = record.get("fields")
    if isinstance(fields, dict):
        for key in ("CommandLine", "Image", "TargetFilename", "TargetUserName", "DestinationIp"):
            value = fields.get(key)
            if value:
                text = str(value)
                parts.append(text if len(text) <= 120 else text[:117] + "...")
                break
    return " · ".join(parts) if parts else ""


@router.get("/cases")
async def list_cases() -> dict[str, Any]:
    """``cases/`` 아래 존재하는 케이스 목록과 산출물 상태를 반환한다."""

    if not CASES_DIR.exists():
        return {"cases": []}

    entries: list[tuple[float, dict[str, Any]]] = []

    for child in CASES_DIR.iterdir():
        if not child.is_dir() or child.name.startswith("."):
            continue

        try:
            mtime = child.stat().st_mtime
        except OSError:
            continue

        verified = _read_json_optional(child / "06_verified.json")
        stats = verified.get("stats") if verified else None

        entries.append(
            (
                mtime,
                {
                    "case_id": child.name,
                    "modified_at": datetime.fromtimestamp(
                        mtime, tz=timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "has_report": (child / "07_report.md").is_file(),
                    "has_verified": (child / "06_verified.json").is_file(),
                    "has_findings": (child / "05_findings.json").is_file(),
                    "has_parsed": (child / "04_parsed").is_dir(),
                    "has_errors": (child / "errors.jsonl").is_file(),
                    "stats": stats,
                },
            )
        )

    entries.sort(key=lambda item: item[0], reverse=True)
    return {"cases": [item[1] for item in entries]}


@router.get("/{case_id}/summary")
async def get_summary(case_id: str) -> dict[str, Any]:
    """케이스의 신호등 판정 집계·시나리오·소견 요약을 반환한다."""

    case_dir = _case_dir(case_id)
    if not case_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Case를 찾을 수 없습니다: {case_id}",
        )

    input_doc = _read_json_optional(case_dir / "01_input.json")
    scenario_doc = _read_json_optional(case_dir / "02_scenario.json")
    findings_doc = _read_json_optional(case_dir / "05_findings.json")
    verified_doc = _read_json_optional(case_dir / "06_verified.json")
    manifest_doc = _read_json_optional(case_dir / "04_parsed" / "_manifest.json")

    verdict_map: dict[str, dict[str, Any]] = {}
    if verified_doc:
        for item in verified_doc.get("passed", []) or []:
            if isinstance(item, dict) and item.get("id"):
                verdict_map[item["id"]] = {
                    "verdict": "passed",
                    "detail": item,
                }
        for item in verified_doc.get("rejected", []) or []:
            if isinstance(item, dict) and item.get("id"):
                verdict_map[item["id"]] = {
                    "verdict": "rejected",
                    "detail": item,
                }
        for item in verified_doc.get("unverifiable", []) or []:
            if isinstance(item, dict) and item.get("id"):
                verdict_map[item["id"]] = {
                    "verdict": "warning",
                    "detail": item,
                }

    findings: list[dict[str, Any]] = []
    if findings_doc:
        for finding in findings_doc.get("findings", []) or []:
            if not isinstance(finding, dict):
                continue
            fid = finding.get("id")
            v_info = verdict_map.get(fid, {"verdict": "unknown", "detail": None})
            findings.append(
                {
                    **finding,
                    "verdict": v_info["verdict"],
                    "verdict_detail": v_info["detail"],
                }
            )

    return {
        "case_id": case_id,
        "has_findings": findings_doc is not None,
        "has_verified": verified_doc is not None,
        "raw": input_doc.get("raw") if input_doc else None,
        "techniques": scenario_doc.get("techniques", []) if scenario_doc else [],
        "time_range": scenario_doc.get("time_range") if scenario_doc else None,
        "entities": scenario_doc.get("entities") if scenario_doc else None,
        "stats": verified_doc.get("stats") if verified_doc else None,
        "incident_story": findings_doc.get("incident_story") if findings_doc else None,
        "findings_generator": findings_doc.get("generator") if findings_doc else None,
        "manifest": {
            "total_records": manifest_doc.get("total_records"),
            "flagged_records": manifest_doc.get("flagged_records"),
            "file_count": len(manifest_doc.get("files", []) or []),
        }
        if manifest_doc
        else None,
        "findings": findings,
    }


@router.get("/{case_id}/timeline")
async def get_timeline(case_id: str) -> dict[str, Any]:
    """``05_findings.json`` 의 시간순 타임라인을 반환한다."""

    case_dir = _case_dir(case_id)
    if not case_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Case를 찾을 수 없습니다: {case_id}",
        )

    findings_doc = _read_json_optional(case_dir / "05_findings.json")
    if findings_doc is None:
        return {
            "case_id": case_id,
            "exists": False,
            "items": [],
        }

    raw_items = findings_doc.get("timeline", []) or []
    items = [item for item in raw_items if isinstance(item, dict)]
    items.sort(key=lambda item: str(item.get("ts") or ""))

    return {
        "case_id": case_id,
        "exists": True,
        "items": items,
    }


@router.get("/{case_id}/evidence")
async def list_evidence(
    case_id: str,
    artifact: str | None = Query(default=None),
    flag: str | None = Query(default=None),
    q: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """``04_parsed/`` 레코드를 아티팩트·플래그·키워드로 스트리밍 검색한다."""

    case_dir = _case_dir(case_id)
    if not case_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Case를 찾을 수 없습니다: {case_id}",
        )

    parsed_dir = case_dir / "04_parsed"
    if not parsed_dir.is_dir():
        return {
            "case_id": case_id,
            "exists": False,
            "manifest": None,
            "artifacts": [],
            "flags": [],
            "total_matched": 0,
            "offset": offset,
            "limit": limit,
            "items": [],
        }

    manifest_doc = _read_json_optional(parsed_dir / "_manifest.json")
    artifact_files: list[tuple[str, Path]] = []

    if manifest_doc and isinstance(manifest_doc.get("files"), list):
        for entry in manifest_doc["files"]:
            if not isinstance(entry, dict):
                continue
            rel = entry.get("path")
            art_name = str(entry.get("artifact") or rel or "")
            if not isinstance(rel, str):
                continue
            candidate = (parsed_dir / rel).resolve()
            if parsed_dir.resolve() not in candidate.parents:
                continue
            if candidate.is_file():
                artifact_files.append((art_name, candidate))
    else:
        for path in sorted(parsed_dir.glob("*.jsonl")):
            artifact_files.append((path.stem, path))

    available_artifacts = [name for name, _ in artifact_files]
    needle = q.strip().lower() if q else ""
    flag_filter = flag.strip().lower() if flag else ""
    artifact_filter = artifact.strip() if artifact else ""

    items: list[dict[str, Any]] = []
    seen_flags: set[str] = set()
    matched = 0

    for art_name, jsonl_path in artifact_files:
        if artifact_filter and art_name != artifact_filter:
            continue

        try:
            with jsonl_path.open("r", encoding="utf-8") as file:
                for line in file:
                    raw_line = line.strip()
                    if not raw_line:
                        continue
                    try:
                        record = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(record, dict):
                        continue

                    rec_flags = [str(f) for f in (record.get("flags") or [])]
                    seen_flags.update(rec_flags)

                    if flag_filter and not any(
                        f.lower() == flag_filter for f in rec_flags
                    ):
                        continue

                    if needle and needle not in raw_line.lower():
                        continue

                    if offset <= matched < offset + limit:
                        items.append(
                            {
                                "ref": record.get("ref"),
                                "artifact": record.get("artifact") or art_name,
                                "timestamp": _record_timestamp(record),
                                "flags": rec_flags,
                                "preview": _record_preview(record),
                                "offset": record.get("offset"),
                            }
                        )
                    matched += 1
        except OSError:
            continue

    return {
        "case_id": case_id,
        "exists": True,
        "manifest": manifest_doc,
        "artifacts": available_artifacts,
        "flags": sorted(seen_flags),
        "total_matched": matched,
        "offset": offset,
        "limit": limit,
        "items": items,
    }


@router.get("/{case_id}/errors")
async def get_errors(
    case_id: str,
) -> dict[str, Any]:
    """한 케이스의 errors.jsonl 내용을 반환한다."""

    case_dir = _case_dir(case_id)

    if not case_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Case를 찾을 수 없습니다: {case_id}",
        )

    errors_path = case_dir / "errors.jsonl"
    events = _read_jsonl(errors_path)
    summary = _summarize_errors(events)

    return {
        "case_id": case_id,
        "exists": errors_path.exists(),
        "summary": summary,
        "events": events,
    }


@router.get("/{case_id}/report")
async def get_report(
    case_id: str,
) -> dict[str, Any]:
    """한 케이스의 07_report.md 내용을 반환한다."""

    case_dir = _case_dir(case_id)

    if not case_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Case를 찾을 수 없습니다: {case_id}",
        )

    report_path = case_dir / "07_report.md"

    if not report_path.exists():
        return {
            "case_id": case_id,
            "exists": False,
            "filename": "07_report.md",
            "content": "",
        }

    try:
        content = report_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"07_report.md를 읽을 수 없습니다: {exc}",
        ) from exc

    return {
        "case_id": case_id,
        "exists": True,
        "filename": report_path.name,
        "content": content,
    }


@router.get("/{case_id}/report/download")
async def download_report(
    case_id: str,
) -> Response:
    """``07_report.md`` 를 파일 다운로드 응답으로 내보낸다."""

    case_dir = _case_dir(case_id)
    if not case_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Case를 찾을 수 없습니다: {case_id}",
        )

    report_path = case_dir / "07_report.md"
    if not report_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="07_report.md 파일이 존재하지 않습니다.",
        )

    content = report_path.read_text(encoding="utf-8")
    filename = f"{case_dir.name}_07_report.md"
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.get("/{case_id}/evidence/{ref}")
async def get_evidence(
    case_id: str,
    ref: str,
) -> dict[str, Any]:
    """Evidence Ref를 이용하여 Stage 04 원본 레코드를 조회한다."""

    case_dir = _case_dir(case_id)

    if not case_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Case를 찾을 수 없습니다: {case_id}",
        )

    safe_ref = ref.strip()

    if not safe_ref:
        raise HTTPException(
            status_code=400,
            detail="Evidence Ref가 비어 있습니다.",
        )

    prefix = _evidence_prefix(safe_ref)
    filename = EVIDENCE_FILES.get(prefix)

    if filename is None:
        raise HTTPException(
            status_code=400,
            detail=f"지원하지 않는 Evidence Ref입니다: {safe_ref}",
        )

    parsed_dir = case_dir / "04_parsed"
    if not parsed_dir.exists():
        raise HTTPException(
            status_code=404,
            detail="Stage 04 분석 결과를 찾을 수 없습니다.",
        )

    jsonl_path = parsed_dir / filename
    if not jsonl_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"{safe_ref}에 필요한 {filename} 파일이 존재하지 않습니다.",
        )

    record, line_number = _find_evidence_record(jsonl_path, safe_ref)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Evidence Ref를 찾을 수 없습니다: {safe_ref}",
        )

    return {
        "case_id": case_id,
        "ref": safe_ref,
        "artifact": record.get("artifact"),
        "source_file": filename,
        "line_number": line_number,
        "record": record,
    }
