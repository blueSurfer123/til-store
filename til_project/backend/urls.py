from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import currency, views, admin_panel

urlpatterns = [
    path("", views.home, name="home"),
    path("register/", views.register, name="register"),
    path("developer/games/", views.developer_games, name="developer-games"),
    path("library/", views.library, name="library"),
    path("cart/", views.cart, name="cart"),
    path("orders/", views.orders, name="orders"),
    path("profile/", views.profile, name="profile"),
    path(
        "login/",
        views.login_view,
        name="login",
    ),
    path("login/verify/", views.verify_login, name="verify-login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path(
        "password-reset/",
        views.RateLimitedPasswordResetView.as_view(
            template_name="registration/password_reset_form.html",
            email_template_name="registration/password_reset_email.txt",
            subject_template_name="registration/password_reset_subject.txt",
            success_url=reverse_lazy("password-reset-done"),
        ),
        name="password-reset",
    ),
    path(
        "password-reset/done/",
        auth_views.PasswordResetDoneView.as_view(
            template_name="registration/password_reset_done.html"
        ),
        name="password-reset-done",
    ),
    path(
        "password-reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="registration/password_reset_confirm.html",
            success_url=reverse_lazy("password-reset-complete"),
        ),
        name="password-reset-confirm",
    ),
    path(
        "password-reset/complete/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="registration/password_reset_complete.html"
        ),
        name="password-reset-complete",
    ),
    path("api/auth/register/", views.api_register, name="api-register"),
    path("api/auth/login/", views.api_login, name="api-login"),
    path("api/auth/login/verify/", views.api_verify_login, name="api-verify-login"),
    path(
        "api/auth/password-reset/",
        views.api_password_reset,
        name="api-password-reset",
    ),
    path(
        "api/auth/password-reset/confirm/",
        views.api_password_reset_confirm,
        name="api-password-reset-confirm",
    ),
    path("api/auth/logout/", views.api_logout, name="api-logout"),
    path("api/auth/me/", views.api_me, name="api-me"),
    path("api/developer/games/", views.api_developer_games, name="api-developer-games"),
    path("api/library/", views.api_library, name="api-library"),
    path("api/profile/", views.api_profile, name="api-profile"),
    path("api/library/<int:game_id>/download/", views.api_library_download, name="api-library-download"),
    path("api/currency/rates/", currency.api_exchange_rates, name="api-currency-rates"),
    path("api/sales/current/", views.api_current_sale, name="api-current-sale"),
    path("api/sales/start/", views.api_start_sale, name="api-start-sale"),
    path("api/sales/end/", views.api_end_sale, name="api-end-sale"),
    path("game_store/", views.store_front, name="store-front"),
    path("game_store/<int:game_id>/", views.game_detail, name="game-detail"),
    path("admin-panel/", admin_panel.admin_panel_page, name="admin-panel"),
    path("api/admin-panel/summary/", admin_panel.api_admin_summary, name="api-admin-summary"),
    path("api/admin-panel/refunds/", admin_panel.api_admin_refunds, name="api-admin-refunds"),
    path(
        "api/admin-panel/refunds/<int:pk>/approve/",
        admin_panel.api_admin_approve_refund,
        name="api-admin-refund-approve",
    ),
    path(
        "api/admin-panel/refunds/<int:pk>/reject/",
        admin_panel.api_admin_reject_refund,
        name="api-admin-refund-reject",
    ),
    path("api/admin-panel/games/", admin_panel.api_admin_games, name="api-admin-games"),
    path(
        "api/admin-panel/games/<int:pk>/take-down/",
        admin_panel.api_admin_take_down_game,
        name="api-admin-game-take-down",
    ),
    path(
        "api/admin-panel/games/<int:pk>/restore/",
        admin_panel.api_admin_restore_game,
        name="api-admin-game-restore",
    ),
    path("api/admin-panel/users/", admin_panel.api_admin_users, name="api-admin-users"),
    path(
        "api/admin-panel/users/<int:pk>/deactivate/",
        admin_panel.api_admin_deactivate_user,
        name="api-admin-user-deactivate",
    ),
    path(
        "api/admin-panel/users/<int:pk>/reactivate/",
        admin_panel.api_admin_reactivate_user,
        name="api-admin-user-reactivate",
    ),
    path("api/admin-panel/activity/", admin_panel.api_admin_activity, name="api-admin-activity"),
]
