from django.core.management.base import BaseCommand

from exports.services.retention import (
    DEFAULT_KEEP_LATEST,
    DEFAULT_RETENTION_DAYS,
    cleanup_old_exports,
)


class Command(BaseCommand):
    help = "Limpa arquivos antigos de exportacao em assets/exports/ preservando as versoes mais recentes."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=DEFAULT_RETENTION_DAYS,
            help=f"Idade minima em dias para remocao (padrao: {DEFAULT_RETENTION_DAYS}).",
        )
        parser.add_argument(
            "--keep",
            type=int,
            default=DEFAULT_KEEP_LATEST,
            help=f"Quantidade de exportacoes OK mais recentes preservadas por escopo (padrao: {DEFAULT_KEEP_LATEST}).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Apenas simula a limpeza sem apagar arquivos.",
        )

    def handle(self, *args, **options):
        result = cleanup_old_exports(
            max_age_days=options["days"],
            keep_latest_per_scope=options["keep"],
            dry_run=options["dry_run"],
        )
        mode = "[DRY-RUN] " if result["dry_run"] else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{mode}Limpeza de exports concluida: {result['deleted_count']} arquivo(s) "
                f"({result['freed_bytes']} bytes), {result['preserved_count']} preservado(s)."
            )
        )
