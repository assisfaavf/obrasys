from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db.models import Max
from django.utils import timezone

from billing.models import MeasurementPeriod, MeasurementWorkflowHistory, WorkflowStatus
from exports.models import ExportStatus, ExportType, MeasurementExport
from utils.paths import get_exports_dir

DEFAULT_RETENTION_DAYS = 30
DEFAULT_KEEP_LATEST = 3


def get_sienge_master_status(project_id: int) -> dict:
    """Retorna se o Sienge Master da obra esta atualizado, desatualizado ou ainda nao gerado."""
    finalized_qs = MeasurementPeriod.objects.filter(project_id=project_id).exclude(
        workflow_status__in=[WorkflowStatus.DRAFT, WorkflowStatus.CANCELLED]
    )
    finalized_count = finalized_qs.count()

    latest_master = (
        MeasurementExport.objects.filter(
            project_id=project_id,
            export_type=ExportType.SIENGE_MASTER,
            status=ExportStatus.OK,
        )
        .order_by("-created_at", "-id")
        .only("id", "created_at", "file_path")
        .first()
    )

    if finalized_count == 0 and latest_master is None:
        return {
            "status": "NO_DATA",
            "is_stale": False,
            "label": "Sem medicoes finalizadas",
            "last_generated_at": None,
            "latest_change_at": None,
            "finalized_periods_count": 0,
        }

    latest_finalized_at = finalized_qs.aggregate(ts=Max("finalized_at")).get("ts")
    latest_workflow_at = (
        MeasurementWorkflowHistory.objects.filter(period__project_id=project_id)
        .aggregate(ts=Max("changed_at"))
        .get("ts")
    )
    candidates = [ts for ts in (latest_finalized_at, latest_workflow_at) if ts is not None]
    latest_change_at = max(candidates) if candidates else None

    if latest_master is None:
        return {
            "status": "NOT_GENERATED",
            "is_stale": True,
            "label": "Sienge Mestre ainda nao gerado",
            "last_generated_at": None,
            "latest_change_at": latest_change_at,
            "finalized_periods_count": finalized_count,
        }

    if latest_change_at is not None and latest_master.created_at < latest_change_at:
        return {
            "status": "STALE",
            "is_stale": True,
            "label": "Sienge Mestre desatualizado",
            "last_generated_at": latest_master.created_at,
            "latest_change_at": latest_change_at,
            "finalized_periods_count": finalized_count,
        }

    return {
        "status": "UP_TO_DATE",
        "is_stale": False,
        "label": "Sienge Mestre atualizado",
        "last_generated_at": latest_master.created_at,
        "latest_change_at": latest_change_at,
        "finalized_periods_count": finalized_count,
    }


def _resolve_export_path(exports_root: Path, raw_file_path: str) -> Path | None:
    if not (raw_file_path or "").strip():
        return None
    candidate = Path(raw_file_path)
    if not candidate.is_absolute():
        candidate = exports_root / candidate
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(exports_root):
        return None
    return resolved


def cleanup_old_exports(
    *,
    max_age_days: int | None = None,
    keep_latest_per_scope: int = DEFAULT_KEEP_LATEST,
    dry_run: bool = False,
    exports_dir: Path | None = None,
    reference_time: datetime | None = None,
) -> dict:
    """Remove arquivos antigos em assets/exports/ preservando as versoes mais recentes de cada escopo."""
    retention_days = (
        int(max_age_days)
        if max_age_days is not None
        else int(getattr(settings, "OBRASYS_EXPORT_RETENTION_DAYS", DEFAULT_RETENTION_DAYS))
    )
    if retention_days < 0:
        raise ValueError("max_age_days deve ser >= 0.")
    if keep_latest_per_scope < 0:
        raise ValueError("keep_latest_per_scope deve ser >= 0.")

    exports_root = (exports_dir or get_exports_dir()).resolve()
    now = reference_time or timezone.now()
    if timezone.is_naive(now):
        now = now.replace(tzinfo=dt_timezone.utc)
    cutoff = now - timedelta(days=retention_days)
    cutoff_ts = cutoff.timestamp()

    preserved_paths: set[Path] = set()
    if keep_latest_per_scope > 0:
        counts_by_scope: dict[tuple[int, int | None, str], int] = {}
        ok_exports = (
            MeasurementExport.objects.filter(status=ExportStatus.OK)
            .order_by("-created_at", "-id")
            .only("project_id", "period_id", "export_type", "file_path")
        )
        for export in ok_exports:
            scope = (export.project_id, export.period_id, export.export_type)
            seen = counts_by_scope.get(scope, 0)
            if seen >= keep_latest_per_scope:
                continue
            resolved = _resolve_export_path(exports_root, export.file_path)
            if resolved is not None:
                preserved_paths.add(resolved)
                counts_by_scope[scope] = seen + 1

    deleted_paths: list[str] = []
    freed_bytes = 0
    preserved_on_disk = 0

    if exports_root.exists():
        for file_path in sorted(exports_root.rglob("*")):
            if not file_path.is_file():
                continue
            try:
                resolved = file_path.resolve()
                if not resolved.is_relative_to(exports_root):
                    continue
                stat = resolved.stat()
            except OSError:
                continue

            if resolved in preserved_paths or stat.st_mtime >= cutoff_ts:
                preserved_on_disk += 1
                continue

            freed_bytes += stat.st_size
            deleted_paths.append(str(resolved.relative_to(exports_root)))
            if not dry_run:
                resolved.unlink(missing_ok=True)

        if not dry_run:
            # Prune empty directories bottom-up without ever deleting exports_root
            for dir_path in sorted(
                (p for p in exports_root.rglob("*") if p.is_dir()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                try:
                    dir_path.rmdir()
                except OSError:
                    pass

    return {
        "dry_run": dry_run,
        "retention_days": retention_days,
        "keep_latest_per_scope": keep_latest_per_scope,
        "deleted_count": len(deleted_paths),
        "freed_bytes": freed_bytes,
        "preserved_count": preserved_on_disk,
        "deleted_paths": deleted_paths,
    }
