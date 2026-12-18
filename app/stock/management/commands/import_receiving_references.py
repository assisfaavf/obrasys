import json
from collections import defaultdict
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalog.models import Unit
from core.models import Project
from stock.material_matching import description_key, identification_unit
from stock.models import Material, MaterialSupplierReference, MaterialUnitConversion
from stock.purchase_import import normalize_description
from stock.receipt_conversion_history import HISTORICAL_EQUIVALENCES


class Command(BaseCommand):
    help = "Carrega o catálogo conferido e as referências de NF-e ou orçamento sem registrar estoque."

    def add_arguments(self, parser):
        parser.add_argument("file", type=Path, help="JSON com materials, references e, opcionalmente, equivalences.")
        parser.add_argument("--project-id", type=int, required=True)
        parser.add_argument("--apply", action="store_true", help="Grava os dados. Por padrão, simula a carga.")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            project = Project.objects.select_for_update().get(pk=options["project_id"])
            data = json.loads(options["file"].read_text(encoding="utf-8-sig"))
            materials, new_materials = self.load_materials(project, data["materials"])
            references = self.load_references(project, materials, data["references"])
            equivalences = self.load_equivalences(materials, data.get("equivalences", []))
        except Project.DoesNotExist as exc:
            raise CommandError("Obra não encontrada.") from exc
        except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError, ValidationError) as exc:
            raise CommandError(f"Dados de recebimento inválidos: {exc}") from exc

        if not options["apply"]:
            transaction.set_rollback(True)
        mode = "Gravados" if options["apply"] else "Previstos"
        self.stdout.write(f"{mode}: {new_materials} materiais, {references} referências e {equivalences} equivalências 1:1.")

    def load_materials(self, project, rows):
        existing = defaultdict(list)
        for material in project.stock_materials.select_related("unit"):
            existing[description_key(material.name), identification_unit(material.unit.code)].append(material)
        materials = {}
        count = 0
        for row in rows:
            code, name, unit_code = row["code"], row["name"], row["unit"]
            if code in materials:
                raise CommandError(f"Código {code} repetido no catálogo da carga.")
            key = (description_key(name), identification_unit(unit_code))
            material = Material.objects.select_related("unit").filter(code=code).first()
            if not material:
                matches = existing[key]
                if len(matches) > 1:
                    raise CommandError(f"Mais de um cadastro para {name} ({unit_code}).")
                material = matches[0] if matches else None
            if material:
                if (material.project_id != project.pk or not material.is_active
                        or identification_unit(material.unit.code) != key[1]):
                    raise CommandError(f"Cadastro {code} incompatível com a obra ou a unidade da carga.")
            else:
                unit, _ = Unit.objects.get_or_create(code=unit_code, defaults={"name": row.get("unit_name") or unit_code})
                attributes = {field: row.get(field, "") for field in ("category", "subcategory", "item_type", "brand")}
                material = Material(project=project, code=code, name=name, unit=unit, **attributes)
                material.full_clean()
                material.save()
                existing[key].append(material)
                count += 1
            materials[code] = material
        return materials, count

    def load_references(self, project, materials, rows):
        existing = defaultdict(set)
        references = MaterialSupplierReference.objects.filter(material__project=project)
        for key, quote, number, material_id, document, code in references.values_list(
            "access_key", "quotation_number", "item_number", "material_id", "supplier_document", "supplier_code",
        ):
            existing[(key, number) if key else (document, quote, number)].add((material_id, document, code))
        pending = []
        for row in rows:
            material = materials[row["material"]]
            key = row.get("access_key", "")
            quote = row.get("quotation_number", "")
            document, code, number = row["supplier_document"], row["supplier_code"], row["item_number"]
            reference = MaterialSupplierReference(
                material=material, access_key=key, quotation_number=quote, item_number=number,
                supplier_document=document, supplier_code=code,
            )
            reference.full_clean(validate_unique=False, validate_constraints=False)
            matches = existing[(key, number) if key else (document, quote, number)]
            value = (material.pk, document, code)
            if matches == {value}:
                continue
            if matches:
                source = f"NF-e {key[25:34]}" if key else f"orçamento {quote}"
                raise CommandError(f"Referência divergente em {source}, item {number}.")
            matches.add(value)
            pending.append(reference)
        MaterialSupplierReference.objects.bulk_create(pending)
        return len(pending)

    def load_equivalences(self, materials, rows):
        count = 0
        for row in rows:
            material = materials[row["material"]]
            source = row["source_unit"]
            source_key = normalize_description(source)
            if (source_key, normalize_description(material.unit.code)) not in HISTORICAL_EQUIVALENCES:
                raise CommandError(f"Equivalência 1:1 não reconhecida para {source} e {material.unit.code}.")
            if not MaterialUnitConversion.objects.filter(
                material=material, normalized_source_unit=source_key, target_unit=material.unit,
            ).exists():
                rule = MaterialUnitConversion(
                    material=material, source_unit=source, target_unit=material.unit, factor=1,
                    reason=row["reason"],
                )
                rule.save()
                count += 1
        return count
