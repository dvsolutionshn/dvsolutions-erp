from django import forms


class TextoHistoriaClinicaForm(forms.Form):
    """Campos del editor breve ya existente, para recuperar su borrador."""

    texto_historia = forms.CharField(required=False, widget=forms.Textarea)
