import logging
from decimal import Decimal
from subprocess import SubprocessError

from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse
from django.shortcuts import render
from django.utils.translation import override

from .forms import ProposalForm
from .proposals import build_proposal, build_proposal_pdf
from .simulation import simulate
from .simulation_forms import RecipientForms, SimulationForm, UnitForm


logger = logging.getLogger(__name__)


@staff_member_required
def proposal_view(request):
    with override("pt-br"):
        data = request.POST if request.method == "POST" else None
        form = ProposalForm(data)
        enabled = form["include_simulation"].value()
        settings = SimulationForm(data if enabled else None)
        consumes = bool(settings["generator_consumes"].value())
        has_recipients = bool(settings["rateio"].value())
        settings_valid = settings.is_valid() if enabled else False
        count = settings.cleaned_data.get("recipient_count") if enabled else None
        generator = UnitForm(data if enabled else None, prefix="generator", consumes=consumes, initial={"name": "Unidade geradora"})
        recipients = RecipientForms(
            data if enabled and has_recipients else None, prefix="recipients",
            form_kwargs={"rateio_share": not enabled or (count or 0) > 1},
        )
        context = {"form": form, "settings": settings, "generator": generator, "recipients": recipients}
        valid = form.is_valid()
        simulation = None

        if enabled:
            for recipient in recipients:
                recipient.empty_permitted = False
            generator_valid = generator.is_valid()
            recipients_valid = recipients.is_valid() if has_recipients else True
            if has_recipients and settings_valid and recipients_valid:
                if count != len(recipients.forms):
                    settings.add_error("recipient_count", "O número de unidades preenchidas deve corresponder à quantidade informada.")
                    recipients_valid = False
                elif count > 1:
                    shares = [unit.cleaned_data.get("share") for unit in recipients]
                    if None in shares or sum(shares) != 100:
                        settings.add_error("recipient_count", "Informe os percentuais de todas as beneficiárias e confira se a soma é 100%.")
                        recipients_valid = False
            valid = valid and settings_valid and generator_valid and recipients_valid
            if valid:
                proposal = form.cleaned_data
                investment = proposal["total"] * (1 - proposal["discount"] / 100)
                simulation = simulate(
                    power=proposal["panel_count"] * proposal["panel_power"] / 1000, investment=investment,
                    settings=settings.cleaned_data, generator=generator.unit(),
                    recipients=tuple(unit.unit(share=unit.cleaned_data["share"] if len(recipients.forms) > 1 else Decimal(100)) for unit in recipients),
                )
                context["result"] = simulation

        action = request.POST.get("format", "docx")
        if valid and action != "calculate":
            if action == "pdf":
                try:
                    output, filename = build_proposal_pdf(form.cleaned_data, simulation=simulation)
                except (OSError, SubprocessError):
                    logger.exception("Falha na conversão da proposta solar para PDF")
                    form.add_error(None, "Não foi possível gerar o PDF. Tente novamente ou baixe a proposta em Word.")
                    return render(request, "solar/proposal.html", context, status=503)
                return FileResponse(output, as_attachment=True, filename=filename, content_type="application/pdf")
            output, filename = build_proposal(form.cleaned_data, simulation=simulation)
            return FileResponse(output, as_attachment=True, filename=filename)
        return render(request, "solar/proposal.html", context)
