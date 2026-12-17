"""Source management API router for admin endpoints."""

import logging
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from xml.sax.saxutils import escape

import feedparser
import httpx
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from sqlalchemy import desc
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ....models import (
    Job,
    JobStatus,
    JobType,
    JobTrigger,  # 新增
    Settings,
    Source,
    SourceStatus,
    SourceTier,
)
from ....services.connector_factory import CONNECTOR_REGISTRY
from ....services.source_quality_validator import SourceQualityValidator
from ....services.web_connector import WebScraperConnector
from ....tasks.import_tasks import process_import_job
from ....tasks.ingestion_tasks import ingest_source
from ...auth import ApiClient, require_permissions
from ...dependencies import get_db
from ...schemas.job import SourceCleanupResponse
from ...schemas.source import (
    DefaultsResponse,
    DefaultsUpdate,
    ImportResponse,
    ScheduleRequest,
    ScheduleResponse,
    SourceCreate,
    SourceListResponse,
    SourceResponse,
    SourceUpdate,
    TestResult,
    ValidationResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# source_id format: src_{8 hex chars}
SOURCE_ID_PATTERN = re.compile(r"^src_[a-f0-9]{8}$")

# URL 变更检测：按连接器类型取配置中的 URL 键
# （曾只认 feed_url，web 的 base_url / youtube 的 channel_url 变更不触发重采）
URL_CONFIG_KEY_BY_TYPE = {
    "rss": "feed_url",
    "api": "base_url",
    "web": "base_url",
    "youtube": "channel_url",
    "media": "feed_url",
}


def validate_source_id(source_id: str) -> None:
    """Validate source_id format."""
    if not SOURCE_ID_PATTERN.match(source_id):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid source_id format: {source_id}. Expected format: src_xxxxxxxx"
        )


def validate_tier(tier: str) -> SourceTier:
    """Validate and convert tier string to enum."""
    try:
        return SourceTier(tier.upper())
    except ValueError:
        valid_tiers = [t.value for t in SourceTier]
        raise HTTPException(
            status_code=422,
            detail=f"Invalid tier '{tier}'. Must be one of: {valid_tiers}"
        )


def validate_status(status: str) -> SourceStatus:
    """Validate and convert status string to enum."""
    try:
        return SourceStatus(status.upper())
    except ValueError:
        valid_statuses = [s.value for s in SourceStatus]
        raise HTTPException(
            status_code=422,
            detail=f"Invalid status '{status}'. Must be one of: {valid_statuses}"
        )


def validate_connector_type(connector_type: str) -> str:
    """Validate connector_type against the registry (normalized to lowercase)."""
    normalized = connector_type.lower()
    if normalized not in CONNECTOR_REGISTRY:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Invalid connector_type '{connector_type}'. "
                f"Must be one of: {list(CONNECTOR_REGISTRY)}"
            ),
        )
    return normalized


def build_source_response(source: Source, extra_warnings: list[str] | None = None) -> SourceResponse:
    """Build SourceResponse from Source model."""
    warnings = []
    if source.consecutive_failures >= 3:
        warnings.append(f"连续失败 {source.consecutive_failures} 次")
    if source.status == SourceStatus.FROZEN:
        warnings.append("源已冻结")
    if extra_warnings:
        warnings.extend(extra_warnings)

    return SourceResponse(
        source_id=source.source_id,
        name=source.name,
        connector_type=source.connector_type or "rss",
        tier=source.tier.value if source.tier else "T2",
        score=source.score or 50.0,
        status=source.status.value if source.status else "ACTIVE",
        pending_review=source.pending_review or False,
        review_reason=source.review_reason,
        config=source.config or {},
        last_scored_at=source.last_scored_at,
        total_items=source.total_items or 0,
        schedule_interval=source.schedule_interval,
        next_ingest_at=source.next_ingest_at,
        last_ingested_at=source.last_ingested_at,
        last_ingest_result=source.last_ingest_result,
        items_last_7d=source.items_last_7d or 0,
        consecutive_failures=source.consecutive_failures or 0,
        last_error_at=source.last_error_at,
        last_error_message=source.last_error_message,
        last_job_id=source.last_job_id,
        needs_full_fetch=source.needs_full_fetch or False,
        full_fetch_threshold=source.full_fetch_threshold,
        content_type=source.content_type,
        avg_content_length=source.avg_content_length,
        quality_score=source.quality_score,
        full_fetch_success_count=source.full_fetch_success_count or 0,
        full_fetch_failure_count=source.full_fetch_failure_count or 0,
        warnings=warnings,
        created_at=source.created_at,
        updated_at=source.updated_at,
    )


@router.get("/sources", response_model=SourceListResponse)
async def list_sources(
    status: str | None = Query(None, description="Filter by status: ACTIVE, FROZEN, REMOVED"),
    tier: str | None = Query(None, description="Filter by tier: T0, T1, T2, T3"),
    scheduled: bool | None = Query(None, description="Filter by scheduled status"),
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> SourceListResponse:
    """List all sources with optional filtering."""
    logger.debug(f"Listing sources: status={status}, tier={tier}, scheduled={scheduled}")

    query = db.query(Source)

    if status:
        status_enum = validate_status(status)
        query = query.filter(Source.status == status_enum)

    if tier:
        tier_enum = validate_tier(tier)
        query = query.filter(Source.tier == tier_enum)

    if scheduled is not None:
        if scheduled:
            query = query.filter(Source.schedule_interval.isnot(None))
        else:
            query = query.filter(Source.schedule_interval.is_(None))

    sources = query.order_by(desc(Source.created_at)).all()

    return SourceListResponse(
        data=[build_source_response(s) for s in sources],
        count=len(sources),
        offset=0,
        limit=len(sources),
        server_timestamp=datetime.now(UTC),
    )


@router.post("/sources", response_model=SourceResponse, status_code=201)
async def create_source(
    source: SourceCreate,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> SourceResponse:
    """Add a new source."""
    logger.info(f"Creating source: name={source.name}, connector_type={source.connector_type}")

    # Check for duplicate name
    existing = db.query(Source).filter(Source.name == source.name).first()
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Source with name '{source.name}' already exists"
        )

    # Create source
    tier_enum = validate_tier(source.tier) if source.tier else SourceTier.T2
    # Tier-score mapping: T0>=80, T1>=60, T2>=40, T3<40
    score = source.score if source.score is not None else (
        90 if tier_enum == SourceTier.T0 else
        70 if tier_enum == SourceTier.T1 else
        50 if tier_enum == SourceTier.T2 else
        20  # T3: score < 40
    )

    # Run quality validation for RSS sources with feed_url
    pending_review = False
    review_reason = None
    content_type = None
    avg_content_length = None

    if source.connector_type == "rss" and source.config:
        feed_url = source.config.get("feed_url")
        if feed_url:
            try:
                validator = SourceQualityValidator()
                validation_result = await validator.validate_source(source.config)

                content_type = validation_result.content_type
                avg_content_length = validation_result.avg_content_length

                if not validation_result.is_valid:
                    pending_review = True
                    review_reason = validation_result.rejection_reason
                    logger.warning(
                        f"Source quality validation failed for {source.name}: "
                        f"{validation_result.rejection_reason}"
                    )
                else:
                    logger.info(
                        f"Source quality validation passed for {source.name}: "
                        f"content_type={content_type}, avg_length={avg_content_length}"
                    )
            except Exception as e:
                logger.error(f"Quality validation error for {source.name}: {e}", exc_info=True)
                # Don't fail source creation on validation error
                pending_review = True
                review_reason = f"Validation error: {str(e)}"

    elif source.connector_type == "web" and source.config:
        # web 源创建时执行质量验证（容错：失败仅置 pending_review，不阻断创建）
        base_url = source.config.get("base_url")
        if base_url:
            try:
                validator = SourceQualityValidator()
                validation_result = await validator.validate_web_source(source.config)

                content_type = validation_result.content_type
                avg_content_length = validation_result.avg_content_length

                if not validation_result.is_valid:
                    pending_review = True
                    review_reason = validation_result.rejection_reason
                    logger.warning(
                        f"Web source quality validation failed for {source.name}: "
                        f"{validation_result.rejection_reason}"
                    )
                else:
                    logger.info(
                        f"Web source quality validation passed for {source.name}: "
                        f"content_type={content_type}, avg_length={avg_content_length}"
                    )
            except Exception as e:
                logger.error(
                    f"Web quality validation error for {source.name}: {e}",
                    exc_info=True,
                )
                pending_review = True
                review_reason = f"Validation error: {str(e)}"

    new_source = Source(
        source_id=f"src_{secrets.token_hex(4)}",
        name=source.name,
        connector_type=source.connector_type,
        tier=tier_enum,
        score=score,
        status=SourceStatus.ACTIVE,
        config=source.config or {},
        needs_full_fetch=source.needs_full_fetch,
        pending_review=pending_review,
        review_reason=review_reason,
        content_type=content_type,
        avg_content_length=avg_content_length,
    )

    db.add(new_source)
    try:
        db.commit()
        db.refresh(new_source)
    except IntegrityError:
        # Race condition: another request created source with same name
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"Source with name '{source.name}' already exists"
        )

    logger.info(f"Created source: {new_source.source_id}")

    # Trigger initial ingestion with job tracking
    warnings: list[str] = []
    try:
        # Create job record for tracking
        job = Job(
            job_id=f"job_{secrets.token_hex(8)}",
            type=JobType.INGEST,
            status=JobStatus.PENDING,
            source_id=new_source.source_id,
            trigger=JobTrigger.CREATE,
        )
        db.add(job)
        db.commit()

        # Trigger Dramatiq task with job_id
        ingest_source.send(new_source.source_id, job_id=job.job_id)
        logger.info(
            f"Triggered initial ingestion for source: {new_source.source_id}, job: {job.job_id}"
        )
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to trigger initial ingestion: {e}", exc_info=True)
        warnings.append("源已创建，但初始采集任务触发失败，请手动检查")

    # 无 link_pattern 提示走 SourceResponse.warnings（extra_warnings 机制）
    create_warnings = list(warnings or [])
    if (
        source.connector_type == "web"
        and source.config
        and not source.config.get("link_pattern")
    ):
        create_warnings.append("未配置 link_pattern，建议配置文章链接正则")

    return build_source_response(
        new_source, create_warnings if create_warnings else None
    )


# ============ 静态路径端点（必须在动态路径之前）============


@router.get("/sources/defaults", response_model=DefaultsResponse)
async def get_defaults(
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> DefaultsResponse:
    """获取源默认配置。"""
    setting = db.query(Settings).filter(Settings.key == "default_fetch_interval").first()

    return DefaultsResponse(
        default_fetch_interval=int(setting.value) if setting else 3600,
        updated_at=setting.updated_at if setting else None,
    )


@router.patch("/sources/defaults", response_model=DefaultsResponse)
async def update_defaults(
    update: DefaultsUpdate,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> DefaultsResponse:
    """更新源默认配置。"""
    setting = db.query(Settings).filter(Settings.key == "default_fetch_interval").first()

    if setting:
        setting.value = str(update.default_fetch_interval)
    else:
        setting = Settings(
            key="default_fetch_interval",
            value=str(update.default_fetch_interval)
        )
        db.add(setting)

    try:
        db.commit()
        db.refresh(setting)
    except IntegrityError:
        db.rollback()
        # Retry: fetch existing setting and update
        setting = db.query(Settings).filter(Settings.key == "default_fetch_interval").first()
        if setting:
            setting.value = str(update.default_fetch_interval)
            db.commit()
            db.refresh(setting)

    logger.info(f"Updated default_fetch_interval to {update.default_fetch_interval}")

    return DefaultsResponse(
        default_fetch_interval=update.default_fetch_interval,
        updated_at=setting.updated_at,
    )


@router.post("/sources/import", response_model=ImportResponse)
async def import_sources(
    file: UploadFile = File(..., description="OPML 文件"),
    force: bool = Form(False, description="跳过质量验证"),
    skip_invalid: bool = Form(True, description="跳过无效源继续导入"),
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> ImportResponse:
    """批量导入源。从 OPML 文件批量导入 RSS 源。"""
    import defusedxml.ElementTree as ET

    # Read file content
    content = await file.read()

    # Parse OPML
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid OPML file: {str(e)}"
        )

    # Extract feed URLs
    feeds = []
    for outline in root.iter("outline"):
        xml_url = outline.get("xmlUrl")
        if xml_url:
            feeds.append({
                "url": xml_url,
                "title": outline.get("title", xml_url),
            })

    if not feeds:
        raise HTTPException(
            status_code=400,
            detail="No RSS feeds found in OPML file"
        )

    # Create import job
    job = Job(
        job_id=f"job_{secrets.token_hex(8)}",
        type=JobType.IMPORT,
        status=JobStatus.PENDING,
        file_name=file.filename,
        result={
            "total": len(feeds),
            "feeds": feeds,
            "force": force,
            "skip_invalid": skip_invalid,
        },
    )

    db.add(job)
    db.commit()
    db.refresh(job)

    logger.info(f"Created import job {job.job_id} with {len(feeds)} feeds")

    # Trigger Dramatiq task
    try:
        process_import_job.send(job.job_id)
        logger.info(f"Triggered process_import_job for job: {job.job_id}")
    except Exception as e:
        logger.error(f"Failed to trigger import job: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Import job created but failed to trigger processing: {e}"
        )

    return ImportResponse(
        job_id=job.job_id,
        status="pending",
        message=f"Import job created with {len(feeds)} feeds. Check status at /api/v1/admin/jobs/{job.job_id}",
    )


@router.get("/sources/export")
async def export_sources(
    status: str | None = Query(None, description="Filter by status: ACTIVE, FROZEN, REMOVED"),
    tier: str | None = Query(None, description="Filter by tier: T0, T1, T2, T3"),
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> Response:
    """导出源为 OPML 格式。"""
    query = db.query(Source)

    if status:
        status_enum = validate_status(status)
        query = query.filter(Source.status == status_enum)

    if tier:
        tier_enum = validate_tier(tier)
        query = query.filter(Source.tier == tier_enum)

    sources = query.filter(Source.status != SourceStatus.REMOVED).all()

    # Build OPML content with proper XML escaping
    opml_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        '  <head>',
        '    <title>CyberPulse Sources Export</title>',
        f'    <dateCreated>{escape(datetime.now(UTC).isoformat())}</dateCreated>',
        '  </head>',
        '  <body>',
    ]

    for source in sources:
        feed_url = source.config.get("feed_url", "") if source.config else ""
        if feed_url:
            safe_name = escape(source.name)
            safe_url = escape(feed_url)
            html_url = feed_url.rsplit("/", 1)[0] if "/" in feed_url else ""
            safe_html_url = escape(html_url)

            opml_lines.append(
                f'    <outline type="rss" '
                f'title="{safe_name}" '
                f'text="{safe_name}" '
                f'xmlUrl="{safe_url}" '
                f'htmlUrl="{safe_html_url}"/>'
            )

    opml_lines.extend([
        '  </body>',
        '</opml>',
    ])

    opml_content = "\n".join(opml_lines)

    logger.info(f"Exported {len(sources)} sources to OPML")

    return Response(
        content=opml_content,
        media_type="application/xml",
        headers={
            "Content-Disposition": f"attachment; filename=cyberpulse-sources-{datetime.now().strftime('%Y%m%d')}.opml"
        }
    )


@router.post("/sources/cleanup", response_model=SourceCleanupResponse)
async def cleanup_sources(
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> SourceCleanupResponse:
    """Clean up REMOVED sources.

    Permanently deletes all sources with status=REMOVED along with
    their associated items and jobs. This is a physical delete,
    unlike DELETE /sources/{source_id} which is a soft delete.
    """
    from ....services.job_lifecycle_service import JobLifecycleService

    service = JobLifecycleService(db)
    result = service.cleanup_sources()

    return SourceCleanupResponse(
        deleted_sources=result["deleted_sources"],
        deleted_items=result["deleted_items"],
        deleted_jobs=result["deleted_jobs"],
    )


# ============ 动态路径端点（必须在静态路径之后）============


@router.get("/sources/{source_id}", response_model=SourceResponse)
async def get_source(
    source_id: str,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> SourceResponse:
    """Get source details."""
    validate_source_id(source_id)

    source = db.query(Source).filter(Source.source_id == source_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    return build_source_response(source)


@router.put("/sources/{source_id}", response_model=SourceResponse)
async def update_source(
    source_id: str,
    update: SourceUpdate,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> SourceResponse:
    """Update source configuration."""
    validate_source_id(source_id)

    source = db.query(Source).filter(Source.source_id == source_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    # Detect URL change before updating（按连接器类型取 URL 键）
    url_changed = False
    if update.config is not None:
        effective_type = (
            update.connector_type or source.connector_type or "rss"
        ).lower()
        url_key = URL_CONFIG_KEY_BY_TYPE.get(effective_type, "feed_url")
        old_url = (source.config or {}).get(url_key)
        new_url = update.config.get(url_key)
        if old_url != new_url:
            url_changed = True
            logger.info(
                f"URL change detected for source {source_id} ({url_key}): "
                f"{old_url} -> {new_url}"
            )

    previous_status = source.status

    if update.name is not None:
        source.name = update.name
    if update.tier is not None:
        source.tier = validate_tier(update.tier)
    if update.score is not None:
        source.score = update.score
    if update.status is not None:
        source.status = validate_status(update.status)
    if update.connector_type is not None:
        source.connector_type = validate_connector_type(update.connector_type)
    if update.pending_review is not None:
        source.pending_review = update.pending_review
    if update.review_reason is not None:
        source.review_reason = update.review_reason
    if update.schedule_interval is not None:
        source.schedule_interval = update.schedule_interval
    if update.needs_full_fetch is not None:
        source.needs_full_fetch = update.needs_full_fetch
    if update.config is not None:
        source.config = update.config

    # 解冻（FROZEN→ACTIVE）时重置失败计数：残留计数会让源在
    # diagnose 中持续显示 unhealthy（直到首次采集成功）
    if (
        previous_status == SourceStatus.FROZEN
        and source.status == SourceStatus.ACTIVE
    ):
        source.consecutive_failures = 0
        source.last_error_at = None
        source.last_error_message = None

    db.commit()
    db.refresh(source)

    logger.info(f"Updated source: {source_id}")

    # Trigger ingestion if URL changed
    warnings: list[str] = []
    if url_changed:
        try:
            job = Job(
                job_id=f"job_{secrets.token_hex(8)}",
                type=JobType.INGEST,
                status=JobStatus.PENDING,
                source_id=source.source_id,
                trigger=JobTrigger.URL_UPDATE,
            )
            db.add(job)
            db.commit()

            ingest_source.send(source.source_id, job_id=job.job_id)
            logger.info(
                f"Triggered ingestion for source {source_id} due to URL change, "
                f"job: {job.job_id}"
            )
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to trigger ingestion: {e}", exc_info=True)
            warnings.append("源已更新，但采集任务触发失败，请手动检查")

    return build_source_response(source, warnings if warnings else None)


@router.delete("/sources/{source_id}", status_code=200)
async def delete_source(
    source_id: str,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> dict:
    """Delete a source (soft delete by setting status to REMOVED)."""
    validate_source_id(source_id)

    source = db.query(Source).filter(Source.source_id == source_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    source.status = SourceStatus.REMOVED
    db.commit()

    logger.info(f"Deleted source: {source_id}")

    return {"message": f"Source {source_id} deleted"}


@router.post("/sources/{source_id}/test", response_model=TestResult)
async def test_source(
    source_id: str,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> TestResult:
    """测试源连接性。支持 RSS 和 YouTube 源。"""
    validate_source_id(source_id)

    source = db.query(Source).filter(Source.source_id == source_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    config = source.config or {}

    # 根据 connector_type 分发测试
    if source.connector_type == "youtube":
        return await _test_youtube_source(source)
    elif source.connector_type == "media":
        # media 类型也使用 channel_url
        return await _test_youtube_source(source)
    elif source.connector_type == "web":
        return await _test_web_source(source)
    elif source.connector_type == "api":
        return await _test_api_source(source)

    # RSS 等类型使用 feed_url
    feed_url = config.get("feed_url")
    if not feed_url:
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="config",
            error_message="No feed URL configured",
            suggestion="Configure feed_url in source config",
        )

    return await _test_rss_source(source, feed_url)


async def _test_web_source(source: Source) -> TestResult:
    """测试 web 源：抓 base_url，_extract_links 统计链接数（link_pattern 命中率）。"""
    source_id = source.source_id
    config = source.config or {}
    base_url = config.get("base_url")
    if not base_url:
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="config",
            error_message="No base URL configured",
            suggestion="Configure base_url in source config",
        )

    try:
        start_time = time.time()
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(
                base_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; CyberPulse/1.0)"},
            )
            response.raise_for_status()
            html = response.text
        elapsed_ms = int((time.time() - start_time) * 1000)

        connector = WebScraperConnector(config)
        links = connector._extract_links(html, base_url)

        warnings: list[str] = []
        if not config.get("link_pattern"):
            warnings.append(
                "未配置 link_pattern，将抓取页面全部链接，建议配置文章链接正则"
            )

        logger.info(
            f"Web source {source_id} test passed: "
            f"{len(links)} links found, {elapsed_ms}ms"
        )

        return TestResult(
            source_id=source_id,
            test_result="success",
            response_time_ms=elapsed_ms,
            items_found=len(links),
            last_modified=None,
            warnings=warnings,
        )

    except httpx.TimeoutException:
        logger.warning(f"Web source {source_id} test failed: connection timeout")
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="timeout",
            error_message="Connection timeout after 30s",
            suggestion="检查网络连接或增加超时时间",
        )
    except httpx.HTTPStatusError as e:
        logger.warning(
            f"Web source {source_id} test failed: HTTP {e.response.status_code}"
        )
        error_type = f"http_{e.response.status_code}"
        suggestion_map = {
            403: "检查网站反爬策略，可能需要添加 User-Agent 或 IP 白名单",
            404: "页面不存在，检查 base_url 是否有效",
            429: "请求过于频繁，降低采集频率或添加请求间隔",
        }
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type=error_type,
            error_message=f"HTTP {e.response.status_code}: {e.response.reason_phrase}",
            suggestion=suggestion_map.get(e.response.status_code, "检查网站访问权限"),
        )
    except Exception as e:
        logger.error(
            f"Web source {source_id} test failed with unexpected error: {e}",
            exc_info=True,
        )
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="connection",
            error_message=str(e),
            suggestion="检查 URL 是否正确，确认网络连接",
        )


async def _test_api_source(source: Source) -> TestResult:
    """测试 API 源：GET base_url，JSON 数组长度作为命中数。"""
    source_id = source.source_id
    config = source.config or {}
    base_url = config.get("base_url")

    if not base_url:
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="config",
            error_message="No base_url configured for this source",
            suggestion="Configure base_url in source config",
        )

    try:
        start_time = time.time()
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(
                base_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; CyberPulse/1.0)"},
            )
            response.raise_for_status()
        elapsed_ms = int((time.time() - start_time) * 1000)

        items_found = 0
        try:
            data = response.json()
            items_found = len(data) if isinstance(data, list) else 1
        except Exception:
            # 非 JSON 响应：连通性通过，但无法统计条目
            items_found = 0

        logger.info(
            f"API source {source_id} test passed: "
            f"{items_found} items, {elapsed_ms}ms"
        )
        return TestResult(
            source_id=source_id,
            test_result="success",
            response_time_ms=elapsed_ms,
            items_found=items_found,
            last_modified=None,
        )

    except httpx.TimeoutException:
        logger.warning(f"API source {source_id} test failed: connection timeout")
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="timeout",
            error_message="Connection timeout after 30s",
            suggestion="检查网络连接或增加超时时间",
        )
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        logger.warning(f"API source {source_id} test failed: HTTP {status}")
        suggestion_map = {
            403: "检查 API 鉴权配置或反爬策略",
            404: "API 地址已失效，检查 base_url",
            429: "降低采集频率，添加请求间隔",
        }
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type=f"http_{status}",
            error_message=f"HTTP {status}: {e.response.reason_phrase}",
            suggestion=suggestion_map.get(status, "检查 API 地址与网络连接"),
        )
    except httpx.RequestError as e:
        logger.warning(f"API source {source_id} test failed: {type(e).__name__}: {e}")
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="network_error",
            error_message=f"{type(e).__name__}: {e}",
            suggestion="检查网络连接",
        )


async def _test_rss_source(source: Source, feed_url: str) -> TestResult:
    """测试 RSS 源连接。"""
    source_id = source.source_id

    try:
        start_time = time.time()
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(
                feed_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; CyberPulse/1.0)"},
            )
            response.raise_for_status()
            content = response.content

        elapsed_ms = int((time.time() - start_time) * 1000)
        feed = feedparser.parse(content)
        items_found = len(feed.get("entries", []))

        warnings = []
        if feed.get("bozo"):
            warnings.append("RSS feed has format issues")
            logger.warning(f"RSS feed for source {source_id} has bozo format issues")

        logger.info(
            f"RSS source {source_id} test passed: "
            f"{items_found} items found, {elapsed_ms}ms"
        )

        return TestResult(
            source_id=source_id,
            test_result="success",
            response_time_ms=elapsed_ms,
            items_found=items_found,
            last_modified=None,
            warnings=warnings,
        )

    except httpx.TimeoutException:
        logger.warning(f"RSS source {source_id} test failed: connection timeout")
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="timeout",
            error_message="Connection timeout after 30s",
            suggestion="检查网络连接或增加超时时间",
        )
    except httpx.HTTPStatusError as e:
        logger.warning(
            f"RSS source {source_id} test failed: HTTP {e.response.status_code}"
        )
        error_type = f"http_{e.response.status_code}"
        suggestion_map = {
            403: "检查网站反爬策略，可能需要添加 User-Agent 或 IP 白名单",
            404: "RSS 地址已失效，尝试自动发现新地址",
            429: "降低采集频率，添加请求间隔",
        }
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type=error_type,
            error_message=f"HTTP {e.response.status_code}: {e.response.reason_phrase}",
            suggestion=suggestion_map.get(e.response.status_code, "检查网站访问权限"),
        )
    except Exception as e:
        logger.error(
            f"RSS source {source_id} test failed with unexpected error: {e}",
            exc_info=True,
        )
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="connection",
            error_message=str(e),
            suggestion="检查 URL 是否正确，确认网络连接",
        )


async def _test_youtube_source(source: Source) -> TestResult:
    """测试 YouTube 源连接。"""
    source_id = source.source_id
    config = source.config or {}

    # 支持 channel_url 和 feed_url（兼容 api.sh）
    channel_url = config.get("channel_url") or config.get("feed_url")

    if not channel_url:
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="config",
            error_message="No channel URL configured",
            suggestion="Configure channel_url in source config",
        )

    try:
        start_time = time.time()
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(
                channel_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; CyberPulse/1.0)"},
            )
            response.raise_for_status()

        elapsed_ms = int((time.time() - start_time) * 1000)

        logger.info(
            f"YouTube source {source_id} test passed: "
            f"channel accessible, {elapsed_ms}ms"
        )

        # YouTube 频道页面可访问即视为成功
        # 详细验证由 YouTubeConnector 在采集时完成
        return TestResult(
            source_id=source_id,
            test_result="success",
            response_time_ms=elapsed_ms,
            items_found=0,  # YouTube 需要完整采集才能知道条目数
            last_modified=None,
        )

    except httpx.TimeoutException:
        logger.warning(
            f"YouTube source {source_id} test failed: "
            f"timeout after 30s"
        )
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="timeout",
            error_message="Connection timeout after 30s",
            suggestion="检查网络连接",
        )
    except httpx.HTTPStatusError as e:
        error_type = f"http_{e.response.status_code}"
        suggestion_map = {
            404: "频道不存在或已被删除",
            429: "请求过于频繁，请稍后重试",
        }
        logger.warning(
            f"YouTube source {source_id} test failed: "
            f"HTTP {e.response.status_code} - {e.response.reason_phrase}"
        )
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type=error_type,
            error_message=f"HTTP {e.response.status_code}: {e.response.reason_phrase}",
            suggestion=suggestion_map.get(e.response.status_code, "检查频道URL"),
        )
    except Exception as e:
        logger.error(
            f"YouTube source {source_id} test failed with unexpected error: {e}",
            exc_info=True,
        )
        return TestResult(
            source_id=source_id,
            test_result="failed",
            error_type="connection",
            error_message=str(e),
            suggestion="检查 URL 是否正确，确认网络连接",
        )


@router.post("/sources/{source_id}/validate", response_model=ValidationResponse)
async def validate_source_quality(
    source_id: str,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> ValidationResponse:
    """验证源质量。支持 RSS 和 YouTube 源。"""
    validate_source_id(source_id)

    source = db.query(Source).filter(Source.source_id == source_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    config = source.config or {}

    # 根据 connector_type 分发验证
    if source.connector_type == "youtube" or source.connector_type == "media":
        return await _validate_youtube_source(source, db)
    elif source.connector_type == "web":
        return await _validate_web_source(source, db)
    elif source.connector_type == "api":
        return await _validate_api_source(source, db)

    # RSS 源验证
    feed_url = config.get("feed_url")
    if not feed_url:
        return ValidationResponse(
            source_id=source_id,
            is_valid=False,
            content_type="unknown",
            sample_completeness=0.0,
            avg_content_length=0,
            rejection_reason="No feed_url configured for this source",
        )

    return await _validate_rss_source(source, db)


async def _validate_web_source(source: Source, db: Session) -> ValidationResponse:
    """验证 web 源质量：结果写入 content_type/avg_content_length。"""
    source_id = source.source_id
    config = source.config or {}
    base_url = config.get("base_url")
    if not base_url:
        return ValidationResponse(
            source_id=source_id,
            is_valid=False,
            content_type="unknown",
            sample_completeness=0.0,
            avg_content_length=0,
            rejection_reason="No base_url configured for this source",
            samples_analyzed=0,
        )

    try:
        validator = SourceQualityValidator()
        result = await validator.validate_web_source(config)

        # Update source with validation results
        source.content_type = result.content_type
        source.avg_content_length = result.avg_content_length

        if not result.is_valid:
            source.pending_review = True
            source.review_reason = result.rejection_reason
            logger.warning(
                f"Source {source_id} web validation failed: {result.rejection_reason}"
            )
        else:
            source.pending_review = False
            source.review_reason = None
            logger.info(
                f"Source {source_id} web validation passed: "
                f"content_type={result.content_type}, "
                f"avg_length={result.avg_content_length}"
            )

        db.commit()

        warnings: list[str] = []
        if not config.get("link_pattern"):
            warnings.append("未配置 link_pattern，candidates 会混入导航链接，建议配置")

        return ValidationResponse(
            source_id=source_id,
            is_valid=result.is_valid,
            content_type=result.content_type,
            sample_completeness=result.sample_completeness,
            avg_content_length=result.avg_content_length,
            rejection_reason=result.rejection_reason,
            samples_analyzed=result.samples_analyzed,
            warnings=warnings,
        )

    except Exception as e:
        logger.error(f"Web source {source_id} validation error: {e}", exc_info=True)
        return ValidationResponse(
            source_id=source_id,
            is_valid=False,
            content_type="unknown",
            sample_completeness=0.0,
            avg_content_length=0,
            rejection_reason=f"Validation error: {str(e)}",
            samples_analyzed=0,
        )


async def _validate_api_source(source: Source, db: Session) -> ValidationResponse:
    """验证 API 源：连通性 + JSON 可解析性。"""
    source_id = source.source_id
    config = source.config or {}
    base_url = config.get("base_url")

    if not base_url:
        return ValidationResponse(
            source_id=source_id,
            is_valid=False,
            content_type="unknown",
            sample_completeness=0.0,
            avg_content_length=0,
            rejection_reason="No base_url configured for this source",
        )

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(
                base_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; CyberPulse/1.0)"},
            )
            response.raise_for_status()

        data = response.json()  # 非 JSON 抛异常 → 走 invalid 分支
        samples = len(data) if isinstance(data, list) else 1
        avg_len = len(response.text)

        source.content_type = "api"
        source.avg_content_length = avg_len
        source.pending_review = False
        source.review_reason = None
        db.commit()
        logger.info(f"API source {source_id} validation passed: {samples} items")

        return ValidationResponse(
            source_id=source_id,
            is_valid=True,
            content_type="api",
            sample_completeness=1.0,
            avg_content_length=avg_len,
            rejection_reason=None,
            samples_analyzed=samples,
        )

    except Exception as e:
        logger.warning(f"API source {source_id} validation failed: {e}")
        source.pending_review = True
        source.review_reason = f"Validation error: {str(e)[:100]}"
        db.commit()
        return ValidationResponse(
            source_id=source_id,
            is_valid=False,
            content_type="unknown",
            sample_completeness=0.0,
            avg_content_length=0,
            rejection_reason=f"Validation error: {str(e)}",
        )


async def _validate_rss_source(source: Source, db: Session) -> ValidationResponse:
    """验证 RSS 源质量。"""
    source_id = source.source_id

    try:
        validator = SourceQualityValidator()
        result = await validator.validate_source(source.config or {})

        # Update source with validation results
        source.content_type = result.content_type
        source.avg_content_length = result.avg_content_length

        if not result.is_valid:
            source.pending_review = True
            source.review_reason = result.rejection_reason
            logger.warning(
                f"Source {source_id} quality validation failed: {result.rejection_reason}"
            )
        else:
            # Clear pending review if validation passes
            source.pending_review = False
            source.review_reason = None
            logger.info(
                f"Source {source_id} quality validation passed: "
                f"content_type={result.content_type}, avg_length={result.avg_content_length}"
            )

        db.commit()

        return ValidationResponse(
            source_id=source_id,
            is_valid=result.is_valid,
            content_type=result.content_type,
            sample_completeness=result.sample_completeness,
            avg_content_length=result.avg_content_length,
            rejection_reason=result.rejection_reason,
            samples_analyzed=result.samples_analyzed,
        )

    except Exception as e:
        logger.error(f"Validation error for source {source_id}: {e}", exc_info=True)
        return ValidationResponse(
            source_id=source_id,
            is_valid=False,
            content_type="unknown",
            sample_completeness=0.0,
            avg_content_length=0,
            rejection_reason=f"Validation error: {str(e)}",
        )


async def _validate_youtube_source(source: Source, db: Session) -> ValidationResponse:
    """验证 YouTube 源。"""
    source_id = source.source_id
    config = source.config or {}

    try:
        # 支持 channel_url 和 feed_url
        channel_url = config.get("channel_url") or config.get("feed_url")

        if not channel_url:
            logger.warning(f"YouTube {source_id} validation failed: no URL")
            return ValidationResponse(
                source_id=source_id,
                is_valid=False,
                content_type="unknown",
                sample_completeness=0.0,
                avg_content_length=0,
                rejection_reason="No channel URL configured",
            )

        # 验证 URL 格式：支持多种 YouTube 频道 URL 格式
        # - /channel/CHANNEL_ID
        # - /c/CUSTOM_NAME
        # - /user/USERNAME
        # - /@HANDLE
        # 支持 https://、http://、www. 前缀
        valid_patterns = [
            r"(?:https?://)?(?:www\.)?youtube\.com/channel/[A-Za-z0-9_-]+",
            r"(?:https?://)?(?:www\.)?youtube\.com/c/[A-Za-z0-9_-]+",
            r"(?:https?://)?(?:www\.)?youtube\.com/user/[A-Za-z0-9_-]+",
            r"(?:https?://)?(?:www\.)?youtube\.com/@[A-Za-z0-9_-]+",
        ]
        is_valid_url = any(
            re.search(pattern, channel_url) for pattern in valid_patterns
        )

        if not is_valid_url:
            logger.warning(
                f"YouTube source {source_id} validation failed: "
                f"invalid URL format - {channel_url}"
            )
            return ValidationResponse(
                source_id=source_id,
                is_valid=False,
                content_type="unknown",
                sample_completeness=0.0,
                avg_content_length=0,
                rejection_reason=(
                    "Invalid YouTube channel URL format. "
                    "Expected: /channel/ID, /c/NAME, /user/NAME, or /@HANDLE"
                ),
            )

        # 清除 pending_review（YouTube 源不需要 RSS 质量验证）
        if source.pending_review:
            source.pending_review = False
            source.review_reason = None
            db.commit()

        logger.info(
            f"YouTube source {source_id} validation passed: "
            f"URL format valid, pending_review cleared"
        )

        # YouTube 源的 sample_completeness 为 0，因为验证时不分析内容
        # 实际内容质量由采集时的 TranscriptExtractor 评估
        return ValidationResponse(
            source_id=source_id,
            is_valid=True,
            content_type="video",
            sample_completeness=0.0,  # 未分析内容，设为 0
            avg_content_length=0,
            rejection_reason=None,
            samples_analyzed=0,
        )

    except Exception as e:
        logger.error(
            f"YouTube source {source_id} validation failed with unexpected error: {e}",
            exc_info=True,
        )
        return ValidationResponse(
            source_id=source_id,
            is_valid=False,
            content_type="unknown",
            sample_completeness=0.0,
            avg_content_length=0,
            rejection_reason=f"Validation error: {str(e)}",
        )


@router.post("/sources/{source_id}/schedule", response_model=ScheduleResponse)
async def set_schedule(
    source_id: str,
    request: ScheduleRequest,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> ScheduleResponse:
    """设置源采集调度。"""
    validate_source_id(source_id)

    source = db.query(Source).filter(Source.source_id == source_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    source.schedule_interval = request.interval
    source.next_ingest_at = datetime.now(UTC) + timedelta(seconds=request.interval)

    db.commit()
    db.refresh(source)

    logger.info(f"Set schedule for source {source_id}: interval={request.interval}s")

    return ScheduleResponse(
        source_id=source_id,
        schedule_interval=request.interval,
        next_ingest_at=source.next_ingest_at,
        message="Schedule updated",
    )


@router.delete("/sources/{source_id}/schedule")
async def remove_schedule(
    source_id: str,
    db: Session = Depends(get_db),
    _admin: ApiClient = Depends(require_permissions(["admin"])),
) -> dict:
    """取消源采集调度。"""
    validate_source_id(source_id)

    source = db.query(Source).filter(Source.source_id == source_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    source.schedule_interval = None
    source.next_ingest_at = None

    db.commit()

    logger.info(f"Removed schedule for source {source_id}")

    return {
        "source_id": source_id,
        "schedule_interval": None,
        "next_ingest_at": None,
        "message": "Schedule removed"
    }
