from functools import wraps

from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied

from core.models import Project, ProjectMembership
from core.rbac import ROLE_ADMIN


def _normalize_perms(perms) -> tuple[str, ...]:
    if not perms:
        return ()
    if isinstance(perms, str):
        return (perms,)
    return tuple(perms)


def user_has_global_project_access(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    if user.groups.filter(name=ROLE_ADMIN).exists():
        return True
    return not ProjectMembership.objects.filter(user=user).exists()


def user_allowed_project_ids(user) -> set[int] | None:
    """Retorna None quando o usuário tem acesso global a todas as obras, ou o conjunto de IDs autorizados."""
    if user_has_global_project_access(user):
        return None
    return set(ProjectMembership.objects.filter(user=user).values_list("project_id", flat=True))


def user_can_access_project(user, project_or_id) -> bool:
    if not user or not user.is_authenticated:
        return False
    allowed_ids = user_allowed_project_ids(user)
    if allowed_ids is None:
        return True
    project_id = project_or_id.pk if isinstance(project_or_id, Project) else project_or_id
    if project_id is None:
        return True
    return int(project_id) in allowed_ids


def ensure_project_access(user, project_or_id) -> None:
    if not user_can_access_project(user, project_or_id):
        raise PermissionDenied("Você não possui acesso a esta obra.")


def filter_projects_for_user(queryset, user, project_field: str = ""):
    allowed_ids = user_allowed_project_ids(user)
    if allowed_ids is None:
        return queryset
    if not allowed_ids:
        return queryset.none()
    lookup = f"{project_field}__in" if project_field else "pk__in"
    return queryset.filter(**{lookup: allowed_ids})


def rbac_required(perms=(), *, any_of=()):
    """Exige usuário staff autenticado e permissões explícitas (lança HTTP 403 se não autorizado)."""
    required_all = _normalize_perms(perms)
    required_any = _normalize_perms(any_of)

    def decorator(view_func):
        @staff_member_required(login_url="login")
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            user = request.user
            if required_all and not user.has_perms(required_all):
                raise PermissionDenied("Você não possui permissão para acessar esta funcionalidade.")
            if required_any and not any(user.has_perm(perm) for perm in required_any):
                raise PermissionDenied("Você não possui permissão para acessar esta funcionalidade.")
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator
