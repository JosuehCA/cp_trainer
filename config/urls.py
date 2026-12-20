from django.urls import include, path

urlpatterns = [
    path("accounts/", include("accounts.urls")),
    path("club/", include("club_admin.urls")),
    path("", include("trainer.urls")),
]
