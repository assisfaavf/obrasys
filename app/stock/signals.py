from django.db.models.signals import pre_delete
from django.dispatch import receiver

from billing.models import MeasurementLine, MeasurementPeriod
from stock.measurement_consumption import reverse_measurement_stock_consumption
from stock.measurement_posting import reverse_measurement_postings
from stock.models import MeasurementStockPosting


@receiver(pre_delete, sender=MeasurementPeriod)
def reverse_measurement_stock_before_delete(sender, instance, **kwargs):
    reverse_measurement_stock_consumption(instance)


@receiver(pre_delete, sender=MeasurementLine)
def reverse_line_stock_before_delete(sender, instance, **kwargs):
    MeasurementPeriod.objects.select_for_update().get(pk=instance.period_id)
    reverse_measurement_postings(MeasurementStockPosting.objects.filter(line=instance))
