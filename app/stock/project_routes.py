from django.urls import reverse


def stock_url(project_id, name, *args):
    if project_id is None:
        return reverse(f"stock:{name}", args=args)
    return reverse(f"stock:project_{name}", args=(project_id, *args))
