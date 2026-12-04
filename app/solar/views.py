from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse
from django.shortcuts import render
from django.utils.translation import override

from .forms import ProposalForm
from .proposals import build_proposal


@staff_member_required
def proposal_view(request):
    with override("pt-br"):
        form = ProposalForm(request.POST if request.method == "POST" else None)
        if form.is_valid():
            output, filename = build_proposal(form.cleaned_data)
            return FileResponse(output, as_attachment=True, filename=filename)
        return render(request, "solar/proposal.html", {"form": form})
