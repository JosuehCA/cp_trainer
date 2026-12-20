from django.urls import path

from club_admin import views

app_name = "club_admin"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("packs/", views.packs_list_view, name="packs_list"),
    path("packs/new", views.pack_builder_view, name="pack_builder"),
    path("api/packs/preview", views.api_pack_preview, name="api_pack_preview"),
    path("api/packs/swap", views.api_pack_swap, name="api_pack_swap"),
    path("api/packs", views.api_pack_publish, name="api_pack_publish"),
    path("users/", views.users_list_view, name="users_list"),
    path("users/create", views.user_create_view, name="user_create"),
    path("users/<int:user_id>/approval", views.user_toggle_approval_view, name="user_toggle_approval"),
    path("users/<int:user_id>/active", views.user_toggle_active_view, name="user_toggle_active"),
    path(
        "users/<int:user_id>/reset-password",
        views.user_reset_password_view,
        name="user_reset_password",
    ),
    path("users/<int:user_id>/role", views.user_toggle_role_view, name="user_toggle_role"),
    path("users/<int:user_id>/delete", views.user_delete_view, name="user_delete"),
    path("system/", views.system_control_view, name="system_control"),
]
