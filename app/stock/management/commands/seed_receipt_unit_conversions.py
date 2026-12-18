from django.core.management.base import BaseCommand, CommandError
from django.db.models import F

from core.models import Project
from stock.models import Material, MaterialUnitConversion
from stock.purchase_import import normalize_description
from stock.receipt_conversion_history import HISTORICAL_EQUIVALENCES, confirmed_receipt_items


class Command(BaseCommand):
    help = "Prepara regras 1:1 a partir de recebimentos de NF-e já confirmados na obra."

    def add_arguments(self, parser):
        parser.add_argument("--project-id", type=int, required=True, help="ID da obra no Obrasys.")
        parser.add_argument("--apply", action="store_true", help="Grava as regras. Por padrão, mostra uma prévia.")

    def handle(self, *args, **options):
        project_id = options["project_id"]
        if not Project.objects.filter(pk=project_id).exists():
            raise CommandError("Obra não encontrada.")

        materials = Material.objects.filter(project_id=project_id)
        lines = confirmed_receipt_items(materials).filter(confirmed_unit=F("material__unit__code")).values_list(
            "material_id", "material__code", "material__unit_id", "confirmed_unit", "original_unit",
            "original_quantity", "confirmed_quantity", "movement__quantity",
        )
        candidates = {}
        conflicting = set()
        for material_id, code, unit_id, target, source, original, confirmed, posted in lines.iterator():
            source_key = normalize_description(source)
            if (source_key, normalize_description(target)) not in HISTORICAL_EQUIVALENCES:
                continue
            key = (material_id, source_key, unit_id)
            if original != confirmed or confirmed != posted:
                conflicting.add(key)
            else:
                candidates.setdefault(key, (code, source, target))

        existing = set(MaterialUnitConversion.objects.filter(material__project_id=project_id).values_list(
            "material_id", "normalized_source_unit", "target_unit_id",
        ))
        pending = []
        for material_id, source_key, unit_id in sorted(candidates.keys() - conflicting - existing):
            code, source, target = candidates[material_id, source_key, unit_id]
            self.stdout.write(f"{code} | {source} → {target} | fator 1")
            pending.append(MaterialUnitConversion(
                material_id=material_id, source_unit=source, normalized_source_unit=source_key,
                target_unit_id=unit_id, factor=1, reason="Equivalência 1:1 verificada em recebimentos da obra.",
            ))

        self.stdout.write(f"Regras candidatas: {len(pending)}. Vínculos com divergência: {len(conflicting)}.")
        if options["apply"]:
            MaterialUnitConversion.objects.bulk_create(pending, ignore_conflicts=True)
            self.stdout.write("Carga concluída. As regras existentes e os saldos foram preservados.")
        else:
            self.stdout.write("Prévia. Use --apply para gravar as regras.")
