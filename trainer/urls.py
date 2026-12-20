from django.urls import path

from trainer import views

urlpatterns = [
    path("health/", views.health_check, name="health_check"),
    path("", views.play_home, name="play_home"),
    path("p/<str:puzzle_id>", views.shared_puzzle_view, name="shared_puzzle"),
    path("pack/<str:pack_code>", views.pack_runner_view, name="pack_runner"),
    path("manifest.webmanifest", views.manifest_view, name="pwa_manifest"),
    path("sw.js", views.service_worker_view, name="pwa_sw"),
    # HTMX / JSON API endpoints (trainee & guest)
    path("api/puzzles/next", views.api_next_puzzle, name="api_next_puzzle"),
    path("api/puzzles/<str:puzzle_id>/attempt", views.api_submit_attempt, name="api_submit_attempt"),
    path("api/puzzles/<str:puzzle_id>/hint", views.api_get_hint, name="api_get_hint"),
    path("api/puzzles/<str:puzzle_id>/reveal", views.api_reveal_puzzle, name="api_reveal_puzzle"),
    path("api/puzzles/<str:puzzle_id>/report", views.api_report_puzzle, name="api_report_puzzle"),
    # Authenticated trainee progress endpoints
    path("api/me/history", views.api_me_history, name="api_me_history"),
    path("api/me/reset-rating", views.api_me_reset_rating, name="api_me_reset_rating"),
    path("api/me/clear-seen", views.api_me_clear_seen, name="api_me_clear_seen"),
    path("api/me/import-local", views.api_me_import_local, name="api_me_import_local"),
]
