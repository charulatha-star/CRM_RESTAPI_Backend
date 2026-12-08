from django.urls import path

from . import views

app_name = "accounts"
urlpatterns = [
    path("csrf/", views.csrf_cookie, name="csrf-cookie"),
    path("login/", views.login_view, name="login"),
    path("me/", views.current_user, name="current-user"),
    path("password-change/", views.password_change, name="password-change"),
    path("logout/", views.logout_view, name="logout"),
]
