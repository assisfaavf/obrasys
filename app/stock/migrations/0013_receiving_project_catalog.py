import django.db.models.deletion
from django.db import migrations, models


def assign_palatium_catalog(apps, schema_editor):
    database = schema_editor.connection.alias
    materials = apps.get_model("stock", "Material").objects.using(database).filter(code__startswith="PAL-MAT-")
    if not materials.exists():
        return
    projects = apps.get_model("core", "Project").objects.using(database)
    project = projects.get(name__iexact="Condom\u00ednio Palatium")
    materials.update(project_id=project.pk)


class Migration(migrations.Migration):
    dependencies = [("stock", "0012_stock_receiving")]

    operations = [
        migrations.AddField(
            model_name="material", name="project",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="stock_materials", to="core.project"),
        ),
        migrations.AddField(
            model_name="stockreceiptitem", name="new_material_unit",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    to="catalog.unit"),
        ),
        migrations.RunPython(assign_palatium_catalog, migrations.RunPython.noop),
    ]
