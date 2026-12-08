from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import User, normalise_new_email


class RegistrationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "display_name", "role")

    def clean_email(self):
        return normalise_new_email(self.cleaned_data.get("email"), forms.ValidationError)


class EmailOTPForm(forms.Form):
    code = forms.RegexField(
        regex=r"^\d{6}$",
        max_length=6,
        min_length=6,
        label="Verification code",
        error_messages={"invalid": "Enter the six-digit code from your email."},
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "pattern": "[0-9]{6}",
            }
        ),
    )
