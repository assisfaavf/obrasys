import logging
from subprocess import SubprocessError

from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse
from django.shortcuts import render
from django.utils.translation import override

from .forms import ProposalForm
from .proposals import build_proposal, build_proposal_pdf


logger = logging.getLogger(__name__)


@staff_member_required
def proposal_view(request):
    with override("pt-br"):
        form = ProposalForm(request.POST if request.method == "POST" else None)
        if form.is_valid():
            if request.POST.get("format") == "pdf":
                try:
                    output, filename = build_proposal_pdf(form.cleaned_data)
                except (OSError, SubprocessError):
                    logger.exception("Falha na conversão da proposta solar para PDF")
                    form.add_error(None, "Não foi possível gerar o PDF. Tente novamente ou baixe a proposta em Word.")
                    return render(request, "solar/proposal.html", {"form": form}, status=503)
                return FileResponse(output, as_attachment=True, filename=filename, content_type="application/pdf")
            output, filename = build_proposal(form.cleaned_data)
            return FileResponse(output, as_attachment=True, filename=filename)
        return render(request, "solar/proposal.html", {"form": form})
