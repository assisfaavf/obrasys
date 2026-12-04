from django.urls import path

from .views import proposal_view

app_name = "solar"

urlpatterns = [
    path("orcamentos/", proposal_view, name="proposal"),
]
