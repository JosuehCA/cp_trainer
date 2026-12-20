from __future__ import annotations

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, UserCreationForm

User = get_user_model()


class StyledAuthenticationForm(AuthenticationForm):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update(
            {"autocomplete": "username", "autocapitalize": "none", "placeholder": "Username"}
        )
        self.fields["password"].widget.attrs.update(
            {"autocomplete": "current-password", "placeholder": "Password"}
        )


class TraineeSignupForm(UserCreationForm):
    first_name = forms.CharField(
        label="Display name (optional)",
        max_length=150,
        required=False,
    )
    email = forms.EmailField(
        label="Email (optional)",
        required=False,
    )

    class Meta:
        model = User
        fields = ("username", "first_name", "email")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update(
            {"autocomplete": "username", "autocapitalize": "none", "placeholder": "Choose a username"}
        )
        self.fields["first_name"].widget.attrs.update(
            {"autocomplete": "name", "placeholder": "e.g. Alex"}
        )
        self.fields["email"].widget.attrs.update(
            {"autocomplete": "email", "placeholder": "you@school.edu"}
        )
        self.fields["password1"].widget.attrs.update(
            {"autocomplete": "new-password", "placeholder": "At least 8 characters"}
        )
        self.fields["password2"].widget.attrs.update(
            {"autocomplete": "new-password", "placeholder": "Confirm password"}
        )

    def save(self, commit: bool = True):
        user = super().save(commit=False)
        user.is_staff = False
        user.is_superuser = False
        user.is_approved_by_club = False
        if commit:
            user.save()
        return user


class ProfileUpdateForm(forms.ModelForm):
    first_name = forms.CharField(label="Display name", max_length=150, required=False)
    email = forms.EmailField(label="Email", required=False)

    class Meta:
        model = User
        fields = ("first_name", "email")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["first_name"].widget.attrs.update({"autocomplete": "name"})
        self.fields["email"].widget.attrs.update({"autocomplete": "email"})


class StyledPasswordChangeForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["old_password"].widget.attrs.pop("autofocus", None)
        self.fields["old_password"].widget.attrs.update({"autocomplete": "current-password"})
        self.fields["new_password1"].widget.attrs.update({"autocomplete": "new-password"})
        self.fields["new_password2"].widget.attrs.update({"autocomplete": "new-password"})
