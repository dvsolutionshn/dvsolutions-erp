"""Display appointment defaults through the shared rescheduling calculation."""
from django import template

from crm.mobile_rescheduling import rango_reagendable_cita


register = template.Library()


@register.filter
def fin_cita_app(cita):
    """Return the existing/calculated end, without changing the appointment."""
    return rango_reagendable_cita(cita)[1]
