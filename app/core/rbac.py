from django.contrib.auth.models import Group, Permission

ROLE_ADMIN = "Administrador"
ROLE_ENGINEER = "Engenheiro"
ROLE_WAREHOUSE = "Almoxarife"
ROLE_FINANCE = "Financeiro"

PROJECT_APP_LABELS = ("core", "catalog", "pricing", "billing", "exports", "rdo", "stock", "solar")

ROLE_PERMISSIONS: dict[str, tuple[str, ...] | str] = {
    ROLE_ADMIN: "ALL",
    ROLE_ENGINEER: (
        # core
        "core.view_client",
        "core.view_project",
        "core.change_project",
        "core.view_projectlocation",
        "core.add_projectlocation",
        "core.change_projectlocation",
        "core.view_projectstage",
        "core.view_locationtemplate",
        "core.view_locationtemplateitem",
        # catalog & pricing
        "catalog.view_budgetitem",
        "catalog.view_budgetitemadditionalmaterial",
        "catalog.view_discipline",
        "catalog.view_unit",
        "pricing.view_priceindex",
        "pricing.view_projectpriceadjustment",
        # billing (medições, linhas, ambientes — sem baixar/alterar pagamentos financeiros)
        "billing.view_measurementperiod",
        "billing.add_measurementperiod",
        "billing.change_measurementperiod",
        "billing.view_measurementline",
        "billing.add_measurementline",
        "billing.change_measurementline",
        "billing.delete_measurementline",
        "billing.view_measurementlinehistory",
        "billing.add_measurementlinehistory",
        "billing.change_measurementlinehistory",
        "billing.delete_measurementlinehistory",
        "billing.view_measurementworkflowhistory",
        "billing.view_measurementsettlement",
        "billing.view_predefinedenvironment",
        "billing.add_predefinedenvironment",
        "billing.change_predefinedenvironment",
        "billing.delete_predefinedenvironment",
        "billing.view_predefinedenvironmentdiscipline",
        "billing.add_predefinedenvironmentdiscipline",
        "billing.change_predefinedenvironmentdiscipline",
        "billing.delete_predefinedenvironmentdiscipline",
        "billing.view_predefinedenvironmentmaterial",
        "billing.add_predefinedenvironmentmaterial",
        "billing.change_predefinedenvironmentmaterial",
        "billing.delete_predefinedenvironmentmaterial",
        # rdo
        "rdo.view_dailyworklog",
        "rdo.add_dailyworklog",
        "rdo.change_dailyworklog",
        "rdo.delete_dailyworklog",
        "rdo.view_dailyworkteamentry",
        "rdo.add_dailyworkteamentry",
        "rdo.change_dailyworkteamentry",
        "rdo.delete_dailyworkteamentry",
        "rdo.view_dailyworkactivityentry",
        "rdo.add_dailyworkactivityentry",
        "rdo.change_dailyworkactivityentry",
        "rdo.delete_dailyworkactivityentry",
        "rdo.view_dailyworkoccurrence",
        "rdo.add_dailyworkoccurrence",
        "rdo.change_dailyworkoccurrence",
        "rdo.delete_dailyworkoccurrence",
        "rdo.view_dailyworkmaterialentry",
        "rdo.add_dailyworkmaterialentry",
        "rdo.change_dailyworkmaterialentry",
        "rdo.delete_dailyworkmaterialentry",
        "rdo.view_projectworkorderinfo",
        "rdo.add_projectworkorderinfo",
        "rdo.change_projectworkorderinfo",
        # exports
        "exports.view_measurementexport",
        "exports.add_measurementexport",
        # stock (somente leitura)
        "stock.view_material",
        "stock.view_stocklocation",
        "stock.view_stockbalance",
        "stock.view_stockmovement",
        "stock.view_stockreceipt",
        "stock.view_stockissue",
        "stock.view_measurementstockposting",
    ),
    ROLE_WAREHOUSE: (
        # core & catalog (consulta básica)
        "core.view_client",
        "core.view_project",
        "core.view_projectlocation",
        "catalog.view_unit",
        "catalog.view_discipline",
        "catalog.view_budgetitem",
        # stock operacional completo
        "stock.view_material",
        "stock.add_material",
        "stock.change_material",
        "stock.view_materialalias",
        "stock.add_materialalias",
        "stock.change_materialalias",
        "stock.view_materialsupplierreference",
        "stock.add_materialsupplierreference",
        "stock.change_materialsupplierreference",
        "stock.view_materialeapreference",
        "stock.add_materialeapreference",
        "stock.change_materialeapreference",
        "stock.view_materialunitconversion",
        "stock.add_materialunitconversion",
        "stock.change_materialunitconversion",
        "stock.view_stocklocation",
        "stock.add_stocklocation",
        "stock.change_stocklocation",
        "stock.view_stockbalance",
        "stock.change_stockbalance",
        "stock.view_stockmovement",
        "stock.add_stockmovement",
        "stock.view_stockreceipt",
        "stock.add_stockreceipt",
        "stock.change_stockreceipt",
        "stock.view_stockreceiptitem",
        "stock.add_stockreceiptitem",
        "stock.change_stockreceiptitem",
        "stock.view_stockissue",
        "stock.add_stockissue",
        "stock.change_stockissue",
        "stock.view_stockissueitem",
        "stock.add_stockissueitem",
        "stock.change_stockissueitem",
        "stock.view_stockissueallocation",
        "stock.add_stockissueallocation",
        "stock.view_stockissuereturn",
        "stock.add_stockissuereturn",
        "stock.view_projectstocksettings",
        "stock.add_projectstocksettings",
        "stock.change_projectstocksettings",
        "stock.view_materialmeasurementwarehouse",
        "stock.add_materialmeasurementwarehouse",
        "stock.change_materialmeasurementwarehouse",
        "stock.view_measurementstockrule",
        "stock.add_measurementstockrule",
        "stock.change_measurementstockrule",
        "stock.view_measurementstockposting",
        "stock.change_measurementstockposting",
        "stock.view_initialstockimport",
        "stock.add_initialstockimport",
        "stock.change_initialstockimport",
        "stock.view_stockimport",
        "stock.add_stockimport",
        "stock.change_stockimport",
        "stock.view_stocktransferimport",
        "stock.add_stocktransferimport",
        "stock.change_stocktransferimport",
    ),
    ROLE_FINANCE: (
        # core & catalog
        "core.view_client",
        "core.view_project",
        "core.view_projectlocation",
        "core.view_projectstage",
        "catalog.view_budgetitem",
        "catalog.view_discipline",
        "catalog.view_unit",
        # pricing (INCC e reajustes)
        "pricing.view_priceindex",
        "pricing.add_priceindex",
        "pricing.change_priceindex",
        "pricing.view_projectpriceadjustment",
        "pricing.add_projectpriceadjustment",
        "pricing.change_projectpriceadjustment",
        # billing (consulta de medições + gestão de recebimentos/abatimentos)
        "billing.view_measurementperiod",
        "billing.view_measurementline",
        "billing.view_measurementlinehistory",
        "billing.view_measurementworkflowhistory",
        "billing.view_measurementsettlement",
        "billing.add_measurementsettlement",
        "billing.change_measurementsettlement",
        "billing.delete_measurementsettlement",
        # exports (Boletim e Sienge)
        "exports.view_measurementexport",
        "exports.add_measurementexport",
    ),
}


def _resolve_permissions(spec: tuple[str, ...] | str) -> list[Permission]:
    if spec == "ALL":
        return list(Permission.objects.filter(content_type__app_label__in=PROJECT_APP_LABELS))

    pairs = []
    for perm_str in spec:
        app_label, codename = perm_str.split(".", 1)
        pairs.append((app_label, codename))

    existing = {
        (p.content_type.app_label, p.codename): p
        for p in Permission.objects.select_related("content_type").filter(
            content_type__app_label__in={app for app, _ in pairs},
            codename__in={code for _, code in pairs},
        )
    }
    return [existing[pair] for pair in pairs if pair in existing]


def seed_rbac_groups() -> dict[str, dict[str, int | bool]]:
    summary: dict[str, dict[str, int | bool]] = {}
    for role_name, perm_spec in ROLE_PERMISSIONS.items():
        group, created = Group.objects.get_or_create(name=role_name)
        perms = _resolve_permissions(perm_spec)
        group.permissions.set(perms)
        summary[role_name] = {
            "created": created,
            "permissions_count": len(perms),
        }
    return summary
