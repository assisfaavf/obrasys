from django.core.management.base import BaseCommand

from core.rbac import seed_rbac_groups


class Command(BaseCommand):
    help = "Cria ou atualiza os grupos padrao de RBAC (Administrador, Engenheiro, Almoxarife, Financeiro)."

    def handle(self, *args, **options):
        summary = seed_rbac_groups()
        for role_name, info in summary.items():
            action = "criado" if info["created"] else "atualizado"
            self.stdout.write(
                self.style.SUCCESS(f"Grupo '{role_name}' {action} ({info['permissions_count']} permissoes).")
            )
