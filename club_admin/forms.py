from __future__ import annotations

from django import forms

from accounts.models import SiteControl


class AdminCreateUserForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocapitalize": "none", "placeholder": "username"}
        ),
    )
    first_name = forms.CharField(
        label="Display name (optional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g. Jordan"}),
    )
    email = forms.EmailField(
        label="Email (optional)",
        required=False,
        widget=forms.EmailInput(attrs={"placeholder": "student@school.edu"}),
    )
    password = forms.CharField(
        label="Initial password",
        widget=forms.PasswordInput(
            attrs={"autocomplete": "new-password", "placeholder": "At least 8 characters"}
        ),
    )
    is_approved_by_club = forms.BooleanField(
        label="Approved club member",
        required=False,
        initial=True,
    )
    make_admin = forms.BooleanField(
        label="Grant Club Admin (Lead) role",
        required=False,
        initial=False,
    )


class AdminPasswordResetForm(forms.Form):
    new_password = forms.CharField(
        label="New password",
        widget=forms.PasswordInput(
            attrs={"autocomplete": "new-password", "placeholder": "At least 8 characters"}
        ),
    )


class SiteControlForm(forms.Form):
    ai_access_mode = forms.ChoiceField(
        label="AI Access Mode",
        choices=SiteControl.AIAccessMode.choices,
        widget=forms.RadioSelect,
    )
    allow_public_signup = forms.BooleanField(
        label="Allow public self-signup",
        required=False,
    )
    daily_ai_budget_override = forms.IntegerField(
        label="Daily AI Budget Override (blank = env default)",
        min_value=0,
        max_value=2_147_483_647,
        required=False,
        widget=forms.NumberInput(attrs={"placeholder": "Leave blank to use DAILY_AI_BUDGET"}),
    )
