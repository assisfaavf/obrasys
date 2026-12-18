import csv
from collections import defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import Project
from stock.material_matching import (
    compatible_length_variants, description_key, identification_unit, project_description_key,
)
from stock.models import Material, MaterialEapReference
from stock.receiving import description_reference_ids


COLUMNS = ("EAP", "Descrição na planilha de apartamentos", "Unid.", "Item no estoque")


class Command(BaseCommand):
    help = "Vincula descrições do DE_PARA_EAP a materiais existentes no catálogo da obra."

    def add_arguments(self, parser):
        parser.add_argument("file", type=Path, help="CSV UTF-8 da aba DE_PARA_EAP.")
        parser.add_argument("--project-id", required=True, type=int)
        parser.add_argument("--apply", action="store_true", help="Grava os vínculos. Por padrão, exibe uma prévia.")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            project = Project.objects.select_for_update().get(pk=options["project_id"])
        except Project.DoesNotExist as exc:
            raise CommandError("Obra não encontrada.") from exc

        materials = Material.objects.filter(project=project, is_active=True)
        catalogue = defaultdict(set)
        for material_id, name, unit in materials.values_list("pk", "name", "unit__code"):
            catalogue[project_description_key(name), identification_unit(unit)].add(material_id)

        mapped = defaultdict(list)
        rejected = 0
        try:
            with options["file"].open(encoding="utf-8-sig", newline="") as file:
                dialect = csv.Sniffer().sniff(file.readline(), delimiters=",;")
                file.seek(0)
                reader = csv.DictReader(file, delimiter=dialect.delimiter, strict=True)
                if not set(COLUMNS).issubset(reader.fieldnames or []):
                    raise CommandError("O CSV precisa das colunas originais da aba DE_PARA_EAP.")
                for row in reader:
                    eap, specification, unit, description = [(row[column] or "").strip() for column in COLUMNS]
                    if not any((eap, specification, unit, description)):
                        continue
                    key = description_key(description)
                    matches = catalogue.get((project_description_key(specification), identification_unit(unit)), set())
                    if not all((eap, specification, unit, key)) or len(eap) > 40 or len(unit) > 40 or len(description) > 255:
                        self.stdout.write(f"Linha {reader.line_num}: campos inválidos.")
                    elif not compatible_length_variants(description, specification):
                        self.stdout.write(f"Linha {reader.line_num} / EAP {eap}: variantes curta e longa incompatíveis.")
                    elif len(matches) != 1:
                        self.stdout.write(f"Linha {reader.line_num} / EAP {eap}: material técnico ausente ou ambíguo.")
                    else:
                        mapped[(key, identification_unit(unit))].append(MaterialEapReference(
                            material_id=next(iter(matches)), eap_code=eap, stock_description=description,
                            source_unit=unit, description_key=key,
                        ))
                        continue
                    rejected += 1
        except (OSError, UnicodeError, csv.Error) as exc:
            raise CommandError(f"Falha ao ler o CSV: {exc}") from exc

        existing = set(MaterialEapReference.objects.filter(material__project=project).values_list(
            "material_id", "eap_code", "description_key", "source_unit",
        ))
        new_references = []
        for aliases in mapped.values():
            sample = aliases[0]
            confirmed, references = description_reference_ids(sample.stock_description, sample.source_unit, materials)
            destinations = {alias.material_id for alias in aliases} | confirmed | references
            if len(destinations) != 1:
                self.stdout.write(f"Conferir vínculo conflitante: {sample.stock_description} ({sample.source_unit}).")
                rejected += len(aliases)
                continue
            for alias in aliases:
                key = (alias.material_id, alias.eap_code, alias.description_key, alias.source_unit)
                if key not in existing:
                    new_references.append(alias)
                    existing.add(key)

        if options["apply"]:
            MaterialEapReference.objects.bulk_create(new_references)
        mode = "Gravados" if options["apply"] else "Disponíveis na prévia"
        self.stdout.write(f"{mode}: {len(new_references)}. Linhas para conferir: {rejected}.")
