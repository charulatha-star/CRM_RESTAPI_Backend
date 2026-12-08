import json
from json import JSONDecodeError

from django.contrib.auth import authenticate, get_user_model, login, logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST


def _user_data(user):
    groups = list(user.groups.values_list("name", flat=True))
    if "Clients" in groups:
        dashboard = "client"
    elif user.is_superuser:
        dashboard = "welcome"
    else:
        dashboard = "staff"
    return {
        "username": user.get_username(),
        "email": user.email,
        "first_name": user.first_name,
        "is_superuser": user.is_superuser,
        "groups": groups,
        "dashboard": dashboard,
    }


@require_GET
@ensure_csrf_cookie
def csrf_cookie(request):
    return JsonResponse({"detail": "CSRF cookie set"})


@require_POST
@csrf_protect
def login_view(request):
    try:
        payload = json.loads(request.body or b"{}")
    except (JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"detail": "Request body must be valid JSON."}, status=400)

    identifier = str(payload.get("username", payload.get("email", ""))).strip()
    password = str(payload.get("password", ""))
    if not identifier or not password:
        return JsonResponse({"detail": "Enter your username/email and password."}, status=400)

    user = authenticate(request, username=identifier, password=password)
    if user is None and "@" in identifier:
        User = get_user_model()
        matching_user = User.objects.filter(email__iexact=identifier).only("username").first()
        if matching_user:
            user = authenticate(request, username=matching_user.get_username(), password=password)

    # Django Admin login in the current CRM accepts active staff accounts only.
    if user is None or not user.is_active or not user.is_staff:
        return JsonResponse({"detail": "Invalid username/email or password."}, status=401)

    login(request, user)
    return JsonResponse({"authenticated": True, "user": _user_data(user)})


@require_GET
def current_user(request):
    user = request.user
    if not user.is_authenticated or not user.is_active or not user.is_staff:
        return JsonResponse({"detail": "Not authenticated."}, status=401)
    return JsonResponse({"authenticated": True, "user": _user_data(user)})


@require_POST
@csrf_protect
def password_change(request):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "Please sign in again to change your password."}, status=401)
    try:
        payload = json.loads(request.body or b"{}")
    except (JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"detail": "Request body must be valid JSON."}, status=400)
    form = PasswordChangeForm(request.user, payload)
    if not form.is_valid():
        return JsonResponse({"errors": {field: [str(error) for error in messages]
                                         for field, messages in form.errors.items()}}, status=400)
    user = form.save()
    update_session_auth_hash(request, user)
    return JsonResponse({"detail": "Your password has been changed successfully."})


@require_POST
@csrf_protect
def logout_view(request):
    logout(request)
    return JsonResponse({"authenticated": False})
