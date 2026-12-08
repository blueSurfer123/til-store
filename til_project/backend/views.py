import logging
import os
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import FileResponse, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny,IsAuthenticated
from rest_framework.response import Response

from .currency import SUPPORTED_CURRENCIES, CurrencyServiceUnavailable, convert
from .forms import EmailOTPForm, RegistrationForm
from .mfa import (
    OTPDeliveryError,
    VerificationStatus,
    issue_email_otp,
    verify_email_otp,
)
from . import notifications
from .models import Cart, CartItem, Category, Game, Library, LoginThrottle, Order, RefundRequest, Sale, StripeEvent, Transaction, User
from .payments import cancel_payment_intent, confirm_payment_intent, create_payment_intent, process_payment, refund_payment, verify_webhook_event, WebhookError
from .permissions import IsDeveloper, IsDeveloperOwner, is_admin
from .realtime import notify_sale_changed
from .sales import discounted
from .security import (
    clear_login_failures,
    consume_request_allowance,
    login_retry_after,
    record_login_failure,
)
from .serializers import (
    CartItemSerializer,
    CategorySerializer,
    EmailOTPSerializer,
    GameSerializer,
    LibrarySerializer,
    ProfileSerializer,
    LoginSerializer,
    OrderHistorySerializer,
    OrderSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    RefundRequestSerializer,
    RegistrationSerializer,
    SaleSerializer,
    UserSerializer,
)


MFA_CHALLENGE_SESSION_KEY = "pending_mfa_challenge_id"
MFA_NEXT_SESSION_KEY = "pending_mfa_next"


class CsrfCheckedSessionAuthentication(SessionAuthentication):
    """Session auth that checks the CSRF token even when nobody is signed in.

    DRF's SessionAuthentication only checks CSRF for a signed-in user, so the
    sign-in endpoints (used while signed out) would accept a POST from another
    website. That lets an attacker sign a victim's browser into the attacker's
    account ("login CSRF"). api.js already sends X-CSRFToken on every POST.
    """

    def authenticate(self, request):
        self.enforce_csrf(request)
        return super().authenticate(request)


# Applied to every endpoint that is used while signed out and changes state.
csrf_checked = authentication_classes([CsrfCheckedSessionAuthentication])


def _safe_next_url(request, next_url):
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return reverse("home")


def _too_many_requests_message(action, retry_after):
    minutes = max(1, -(-retry_after // 60))  # round up
    return (
        f"Too many {action} requests from your network. "
        f"Please try again in {minutes} minute{'s' if minutes != 1 else ''}."
    )


def _begin_browser_mfa(request, user, next_url=None):
    challenge = issue_email_otp(user)
    request.session[MFA_CHALLENGE_SESSION_KEY] = str(challenge.id)
    request.session[MFA_NEXT_SESSION_KEY] = _safe_next_url(request, next_url)
    return redirect("verify-login")


def _mfa_api_response(request, user, challenge, response_status, next_url=None):
    request.session[MFA_CHALLENGE_SESSION_KEY] = str(challenge.id)
    request.session[MFA_NEXT_SESSION_KEY] = _safe_next_url(request, next_url)
    return Response(
        {
            "mfa_required": True,
            "challenge_id": str(challenge.id),
            "expires_in": settings.EMAIL_OTP_TTL_SECONDS,
            "user": UserSerializer(user).data,
        },
        status=response_status,
    )


def home(request):
    return render(request, "backend/home.html")


def store_front(request):
    return render(request, "game_store/store_front.html")


def game_detail(request, game_id):
    response = render(request, "game_store/game_detail.html", {
        "game_id": game_id,
        "stripe_publishable_key": settings.STRIPE_PUBLISHABLE_KEY,
    })
    # buy now mounts the stripe card element on this page, so widen the CSP here the same
    # way the cart does (the middleware's setdefault leaves our explicit header in place).
    response["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self' https://js.stripe.com; frame-src https://js.stripe.com; "
        "connect-src 'self' https://api.stripe.com; object-src 'none'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'"
    )
    return response


@login_required
def developer_games(request):
    if request.user.role != User.Role.DEVELOPER:
        raise PermissionDenied("A developer account is required for this page.")
    return render(request, "backend/developer_games.html")


@login_required
def profile(request):
    return render(request, "backend/profile.html", {"currencies": SUPPORTED_CURRENCIES})


@login_required
def library(request):
    return render(request, "backend/library.html")


@login_required
def cart(request):
    response = render(request, "backend/cart.html", {"stripe_publishable_key": settings.STRIPE_PUBLISHABLE_KEY})
    # the Payment Element needs Stripe's script, iframe and api; widen the CSP for this
    # page only (the middleware's setdefault leaves our explicit header in place).
    response["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self' https://js.stripe.com; frame-src https://js.stripe.com; "
        "connect-src 'self' https://api.stripe.com; object-src 'none'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'"
    )
    return response


@login_required
def orders(request):
    return render(request, "backend/orders.html")


@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("home")

    form = RegistrationForm(request.POST or None)
    if request.method == "POST":
        retry_after = consume_request_allowance(request, LoginThrottle.Scope.REGISTER)
        if retry_after:
            form.errors.clear()
            form.add_error(None, _too_many_requests_message("registration", retry_after))
            response = render(
                request, "registration/register.html", {"form": form}, status=429
            )
            response["Retry-After"] = str(retry_after)
            return response
    if request.method == "POST" and form.is_valid():
        user = form.save()
        try:
            return _begin_browser_mfa(request, user)
        except OTPDeliveryError:
            form.add_error(
                None,
                "Your account was created, but we could not send a verification "
                "code. Please try signing in again shortly.",
            )
            return render(
                request, "registration/register.html", {"form": form}, status=503
            )

    return render(request, "registration/register.html", {"form": form})


@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        return redirect("home")

    form = AuthenticationForm(request, data=request.POST or None)
    next_url = request.POST.get("next") or request.GET.get("next")
    username = request.POST.get("username", "")
    retry_after = login_retry_after(request, username) if request.method == "POST" else 0

    if retry_after:
        form.add_error(None, "Too many sign-in attempts. Please try again later.")
        response = render(
            request,
            "registration/login.html",
            {"form": form, "next": next_url},
            status=429,
        )
        response["Retry-After"] = str(retry_after)
        return response

    if request.method == "POST" and form.is_valid():
        clear_login_failures(request, username)
        try:
            return _begin_browser_mfa(request, form.get_user(), next_url)
        except OTPDeliveryError:
            form.add_error(
                None,
                "We could not send a verification code. Please try again shortly.",
            )
            return render(
                request,
                "registration/login.html",
                {"form": form, "next": next_url},
                status=503,
            )

    if request.method == "POST":
        retry_after = record_login_failure(request, username)
        if retry_after:
            form.add_error(None, "Too many sign-in attempts. Please try again later.")
            response = render(
                request,
                "registration/login.html",
                {"form": form, "next": next_url},
                status=429,
            )
            response["Retry-After"] = str(retry_after)
            return response

    return render(
        request,
        "registration/login.html",
        {"form": form, "next": next_url},
    )


@require_http_methods(["GET", "POST"])
def verify_login(request):
    if request.user.is_authenticated:
        return redirect("home")

    challenge_id = request.session.get(MFA_CHALLENGE_SESSION_KEY)
    if not challenge_id:
        return redirect("login")

    form = EmailOTPForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        result = verify_email_otp(challenge_id, form.cleaned_data["code"])
        if result.status is VerificationStatus.VALID:
            next_url = request.session.pop(MFA_NEXT_SESSION_KEY, reverse("home"))
            request.session.pop(MFA_CHALLENGE_SESSION_KEY, None)
            login(
                request,
                result.user,
                backend="django.contrib.auth.backends.ModelBackend",
            )
            return redirect(next_url)

        if result.status is VerificationStatus.EXPIRED:
            form.add_error(None, "That code has expired. Please sign in again.")
            request.session.pop(MFA_CHALLENGE_SESSION_KEY, None)
            request.session.pop(MFA_NEXT_SESSION_KEY, None)
        elif result.status is VerificationStatus.LOCKED:
            form.add_error(None, "Too many incorrect codes. Please sign in again.")
            request.session.pop(MFA_CHALLENGE_SESSION_KEY, None)
            request.session.pop(MFA_NEXT_SESSION_KEY, None)
        else:
            form.add_error("code", "That verification code is incorrect.")

    return render(
        request,
        "registration/verify_login.html",
        {
            "form": form,
            "challenge_id": challenge_id,
            "otp_minutes": settings.EMAIL_OTP_TTL_SECONDS // 60,
        },
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_checked
def api_register(request):
    retry_after = consume_request_allowance(request, LoginThrottle.Scope.REGISTER)
    if retry_after:
        return Response(
            {"detail": _too_many_requests_message("registration", retry_after)},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )
    serializer = RegistrationSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = serializer.save()
    try:
        challenge = issue_email_otp(user)
    except OTPDeliveryError:
        return Response(
            {
                "detail": "Account created, but the verification code could not be sent."
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return _mfa_api_response(
        request, user, challenge, status.HTTP_201_CREATED
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_checked
def api_login(request):
    serializer = LoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    username = serializer.validated_data["username"]
    retry_after = login_retry_after(request, username)
    if retry_after:
        return Response(
            {"detail": "Too many sign-in attempts. Please try again later."},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )
    user = authenticate(request, **serializer.validated_data)
    if user is None:
        retry_after = record_login_failure(request, username)
        headers = {"Retry-After": str(retry_after)} if retry_after else None
        return Response(
            {"detail": "Invalid username or password."},
            status=(
                status.HTTP_429_TOO_MANY_REQUESTS
                if retry_after
                else status.HTTP_400_BAD_REQUEST
            ),
            headers=headers,
        )
    clear_login_failures(request, username)
    try:
        challenge = issue_email_otp(user)
    except OTPDeliveryError:
        return Response(
            {"detail": "The verification code could not be sent. Try again shortly."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return _mfa_api_response(
        request,
        user,
        challenge,
        status.HTTP_202_ACCEPTED,
        request.data.get("next"),
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_checked
def api_verify_login(request):
    serializer = EmailOTPSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    # Only the browser session that started this sign-in may finish it, the same as
    # the non-JS verify_login view. Without this, a challenge id and code could be
    # replayed from a different browser. Checked before verifying so a mismatch
    # doesn't use up one of the challenge's attempts.
    if request.session.get(MFA_CHALLENGE_SESSION_KEY) != str(serializer.validated_data["challenge_id"]):
        return Response(
            {"detail": "Invalid verification challenge or code."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    result = verify_email_otp(**serializer.validated_data)

    if result.status is VerificationStatus.VALID:
        next_url = request.session.pop(MFA_NEXT_SESSION_KEY, reverse("home"))
        request.session.pop(MFA_CHALLENGE_SESSION_KEY, None)
        login(
            request,
            result.user,
            backend="django.contrib.auth.backends.ModelBackend",
        )
        response_data = dict(UserSerializer(result.user).data)
        response_data["redirect_to"] = next_url
        return Response(response_data)

    if result.status is VerificationStatus.EXPIRED:
        detail = "The verification code has expired. Sign in again."
    elif result.status is VerificationStatus.LOCKED:
        detail = "Too many incorrect codes. Sign in again."
    else:
        detail = "Invalid verification challenge or code."

    if result.status in {VerificationStatus.EXPIRED, VerificationStatus.LOCKED}:
        request.session.pop(MFA_CHALLENGE_SESSION_KEY, None)
        request.session.pop(MFA_NEXT_SESSION_KEY, None)

    return Response(
        {"detail": detail},
        status=(
            status.HTTP_429_TOO_MANY_REQUESTS
            if result.status is VerificationStatus.LOCKED
            else status.HTTP_400_BAD_REQUEST
        ),
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_checked
def api_password_reset(request):
    retry_after = consume_request_allowance(request, LoginThrottle.Scope.PASSWORD_RESET)
    if retry_after:
        return Response(
            {"detail": _too_many_requests_message("password reset", retry_after)},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )
    serializer = PasswordResetRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    form = PasswordResetForm({"email": serializer.validated_data["email"]})
    if form.is_valid():
        form.save(
            request=request,
            use_https=request.is_secure(),
            from_email=settings.DEFAULT_FROM_EMAIL,
            subject_template_name="registration/password_reset_subject.txt",
            email_template_name="registration/password_reset_email.txt",
        )

    # Always return the same response so callers cannot enumerate accounts.
    return Response(
        {
            "detail": (
                "If an active account uses that email address, a password reset "
                "link has been sent."
            )
        },
        status=status.HTTP_202_ACCEPTED,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_checked
def api_password_reset_confirm(request):
    serializer = PasswordResetConfirmSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response(status=status.HTTP_204_NO_CONTENT)


class RateLimitedPasswordResetView(auth_views.PasswordResetView):
    """The browser (non-AJAX) reset form, with the same per-IP limit as the API."""

    def post(self, request, *args, **kwargs):
        retry_after = consume_request_allowance(request, LoginThrottle.Scope.PASSWORD_RESET)
        if retry_after:
            form = self.get_form()
            form.errors.clear()
            form.add_error(None, _too_many_requests_message("password reset", retry_after))
            response = self.render_to_response(self.get_context_data(form=form), status=429)
            response["Retry-After"] = str(retry_after)
            return response
        return super().post(request, *args, **kwargs)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_logout(request):
    logout(request)
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_me(request):
    return Response(UserSerializer(request.user).data)


def _can_manage_sales(user):
    # a store wide sale affects every developer's games, so only an admin (the Admins
    # group, same as the admin panel) controls it - not any individual developer
    return user.is_authenticated and is_admin(user)


@api_view(["GET"])
@permission_classes([AllowAny])
def api_current_sale(request):
    """The sale running right now, or null. Public so the storefront and the
    websocket can both read the current state."""
    sale = Sale.current()
    return Response({"sale": SaleSerializer(sale).data if sale else None})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_start_sale(request):
    """Start a sale (admin or developer). Ends any sale already running so there
    is only ever one, then notifies the websocket layer."""
    if not _can_manage_sales(request.user):
        return Response({"detail": "Only an admin or developer can start a sale."}, status = status.HTTP_403_FORBIDDEN)

    serializer = SaleSerializer(data = request.data)
    serializer.is_valid(raise_exception = True)
    with transaction.atomic():
        Sale.objects.filter(is_active = True).update(is_active = False, deactivated_at = timezone.now())
        sale = Sale.objects.create(
            name = serializer.validated_data["name"],
            percent_off = serializer.validated_data["percent_off"],
            is_active = True,
            activated_at = timezone.now(),
            created_by = request.user,
        )
    notify_sale_changed(sale)
    return Response(SaleSerializer(sale).data, status = status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_end_sale(request):
    """End the running sale (admin or developer) and notify the websocket layer."""
    if not _can_manage_sales(request.user):
        return Response({"detail": "Only an admin or developer can end a sale."}, status = status.HTTP_403_FORBIDDEN)

    sale = Sale.current()
    if sale is None:
        return Response({"detail": "There is no active sale."}, status = status.HTTP_400_BAD_REQUEST)
    sale.is_active = False
    sale.deactivated_at = timezone.now()
    sale.save(update_fields = ["is_active", "deactivated_at"])
    notify_sale_changed(None)
    return Response(SaleSerializer(sale).data)


class StandardResultsSetPagination(PageNumberPagination):
    page_size = 20


@api_view(["GET"])
@permission_classes([IsDeveloper])
def api_developer_games(request):
    """The caller's own games, drafts included (the public list only shows published ones)."""
    games = (
        Game.objects.filter(developer=request.user)
        .prefetch_related("categories")  # one query for every game's categories, not one per game
        .order_by("-created_at")
    )
    return Response(GameSerializer(games, many=True, context={"request": request}).data)


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def api_profile(request):
    """Read or update the caller's own profile (JSON, or multipart when uploading a picture)."""
    if request.method == "PATCH":
        serializer = ProfileSerializer(
            request.user, data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
    return Response(ProfileSerializer(request.user, context={"request": request}).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_library(request):
    """Games the caller owns, newest purchase first."""
    entries = (
        Library.objects.filter(user=request.user)
        .select_related("game__developer")
        .prefetch_related("game__categories")
        .order_by("-acquired_at")
    )
    return Response(LibrarySerializer(entries, many=True, context={"request": request}).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_library_download(request, game_id):
    """Stream a game's file, only to someone who owns it.

    A game the caller does not own gives 404 rather than 403, so the endpoint
    does not reveal which game ids exist.
    """
    entry = Library.objects.select_related("game").filter(user=request.user, game_id=game_id).first()
    if entry is None:
        return Response(
            {"detail": "This game is not in your library."},
            status=status.HTTP_404_NOT_FOUND,
        )
    game_file = entry.game.game_file
    if not game_file:
        return Response(
            {"detail": "The developer has not uploaded a file for this game yet."},
            status=status.HTTP_404_NOT_FOUND,
        )
    try:
        handle = game_file.open("rb")
    except FileNotFoundError:
        return Response(
            {"detail": "This game's file is missing. Please contact the developer."},
            status=status.HTTP_404_NOT_FOUND,
        )
    return FileResponse(handle, as_attachment=True, filename=os.path.basename(game_file.name))


def _as_decimal(value):
    # parse a price query param, or None when it is missing or not a number, so a bad
    # filter like ?min_price=abc is ignored instead of raising a 500
    if not value:
        return None
    try:
        d = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return None
    # reject NaN / Infinity, which parse fine but blow up the SQL comparison
    if not d.is_finite():
        return None
    return d


class GameViewSet(viewsets.ModelViewSet):
    def get_queryset(self):
        user = self.request.user

        if self.action in ['update', 'destroy', 'partial_update']:
            if user.is_authenticated:
                return Game.objects.filter(developer = user)
            return Game.objects.none()

        params = self.request.query_params
        has_filters = bool(
            params.get('search') or params.get('min_price')
            or params.get('max_price') or params.get('ordering')
            or params.getlist('category')
        )

        if has_filters or not user.is_authenticated:
            queryset = Game.objects.filter(is_published = True)
        else:
            queryset = Game.objects.filter(Q(is_published = True) | Q(developer = user))

        queryset = queryset.select_related('developer').prefetch_related('categories')

        search_term = params.get('search')
        if search_term:
            search_term = search_term.strip().lower()
            queryset = queryset.filter(Q(title__icontains = search_term) | Q(developer__display_name__icontains = search_term))

        # ignore anything that isn't a plain in-range id so a crafted ?category= (e.g. the
        # superscript '2', which str.isdigit() accepts but int() rejects, or an int too big
        # for the column) drops the filter instead of raising a 500
        category_ids = []
        for c in params.getlist('category'):
            try:
                value = int(c)
            except (TypeError, ValueError):
                continue
            if 1 <= value <= 2147483647:    # postgres int4 range for the id column
                category_ids.append(value)
        if category_ids:
            queryset = queryset.filter(categories__id__in = category_ids)
            queryset = queryset.distinct()

        min_price = _as_decimal(params.get("min_price"))
        if min_price is not None:
            queryset = queryset.filter(price__gte = min_price)

        max_price = _as_decimal(params.get("max_price"))
        if max_price is not None:
            queryset = queryset.filter(price__lte = max_price)

        ordering = params.get("ordering")

        if ordering in ["title", "-title", "price", "-price"]:
            queryset = queryset.order_by(ordering)
        else:
            queryset = queryset.order_by("-created_at")

        return queryset

    def get_serializer_context(self):
        context = super().get_serializer_context()
        user = self.request.user
        if user.is_authenticated:
            context['owned_ids'] = set(Library.objects.filter(user = user).values_list('game_id', flat = True))
        else:
            context['owned_ids'] = set()
        # preload the active sale once so the whole listing prices in a single query
        context['sale'] = Sale.current()
        return context

    def get_permissions(self):
        if (self.action == 'create') or (self.action == 'update') or (self.action == 'destroy') or (self.action == 'partial_update'):
            return [IsDeveloperOwner()]
        return [AllowAny()]

    def perform_create(self, serializer):
        serializer.save(developer = self.request.user)

    def destroy(self, request, *args, **kwargs):
        # a game with orders/library entries is PROTECTed at the db level so buyers' history
        # survives; turn that into a clear message rather than a 500, and point at takedown.
        # Unpaid orders (an abandoned Buy now, or a declined card) are not purchases, so
        # they're removed first - otherwise any user could make a game undeletable just
        # by creating an order for it. Paid (completed/refunded) orders still block.
        game = self.get_object()
        try:
            with transaction.atomic():
                # Lock the unpaid rows: a pay() finishing right now either commits first
                # (the order drops out of this filter and the delete is refused below), or
                # waits and then finds its order gone, which reverses the charge.
                unpaid_ids = list(
                    Order.objects.select_for_update()
                    .filter(game = game, status__in = [Order.Status.PENDING, Order.Status.FAILED])
                    .values_list("id", flat = True)
                )
                Order.objects.filter(id__in = unpaid_ids).delete()
                self.perform_destroy(game)
            return Response(status = status.HTTP_204_NO_CONTENT)
        except ProtectedError:
            return Response(
                {"detail": "This game has been purchased, so it can't be deleted. Unpublish it to take it off the store."},
                status = status.HTTP_409_CONFLICT,
            )

    serializer_class = GameSerializer
    pagination_class = StandardResultsSetPagination

class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer

def _price_for(game, user):
    """The price for one game right now: the active sale applied, converted to the user's
    currency (falling back to AUD if rates are unavailable). Used both when an order is
    created and again at payment time, so a buy-now order left unpaid can't lock in a sale
    price and be paid later once the sale has ended (no stockpiling the discount)."""
    sale = Sale.current()
    base = discounted(game.price, sale)
    currency = user.preferred_currency or "AUD"
    try:
        amount = convert(base, currency)
    except (CurrencyServiceUnavailable, ValueError):
        amount, currency = base.quantize(Decimal("0.01"), rounding = ROUND_HALF_UP), "AUD"
    return amount, currency, sale


def _reprice(order):
    """Recompute an order's price against the current sale and persist it if it changed,
    so the intent and the charge use today's price, not the order's creation-time price."""
    amount, currency, sale = _price_for(order.game, order.user)
    if (order.amount_payable, order.currency, order.sale_id) != (amount, currency, sale.id if sale else None):
        order.amount_payable = amount
        order.currency = currency
        order.sale = sale
        order.save(update_fields = ["amount_payable", "currency", "sale"])


logger = logging.getLogger(__name__)


def _notify_purchase(user, orders):
    """Send the purchase-completed notifications as a best-effort step. A notification is
    not part of the payment: if it fails it must never undo a recorded, paid purchase. The
    caller runs this only after the settlement atomic has committed, so a failure here
    can't roll back the orders (which would also skip the compensating refund and leave the
    buyer charged for nothing); we just swallow and log it."""
    try:
        notifications.purchase_completed(user, orders)
    except Exception:
        logger.exception("purchase-completed notification failed for %s", user)


def _void_authorization(payment_intent_id, user_id = None):
    """Release the card authorisation when we reject a purchase *before* settling it
    (already owned, taken down, stale cart). Under manual capture the browser only placed a
    hold; no money has moved, so we cancel the hold rather than refund. Mock/free refs and a
    missing intent placed no hold, so there's nothing to do.

    user_id is the user this request is for; cancel_payment_intent won't release an intent
    that belongs to someone else, since the id is taken from the request body."""
    # the id comes straight from the request body, so ignore anything that isn't a string
    if not isinstance(payment_intent_id, str) or not payment_intent_id or payment_intent_id in ("free_no_charge", "mock_provider"):
        return
    # if this intent already funded a completed order it isn't ours to release - it's being
    # replayed on a reject path. Cancelling a captured intent would fail at Stripe anyway, but
    # don't even attempt it: the real purchase stands. (These early returns run before
    # _settle_payment's replay guard, so the replay has to be stopped here too.)
    if Transaction.objects.filter(payment_provider_ref = payment_intent_id, outcome = "success").exists():
        return
    cancel_payment_intent(payment_intent_id, user_id = user_id)


def _refund_orphaned_intent(payment_intent_id, amount, currency):
    """Reverse a charge we *have* captured but then couldn't record (the DB write failed
    after settlement), rather than leave the user paying for nothing. Mock/free refs and a
    missing intent took no real money. Returns True when the reversal succeeded (or there was
    nothing to reverse), False when a real refund failed."""
    if not payment_intent_id or payment_intent_id in ("free_no_charge", "mock_provider"):
        return True
    result = refund_payment(payment_intent_id, amount, currency)
    return result.get("outcome") == "success"


def _settle_payment(payment_intent_id, amount, currency, user):
    """Shared payment gating for the cart checkout and single-game buy now, so both
    verify a payment exactly the same way.

    When the browser confirmed a Stripe intent it sends back its id; a real intent must
    not already have funded an order (replay) and must verify for this amount, currency
    and user. A paid purchase with real stripe configured but no intent means the card
    step was skipped and is rejected. With no key (mock mode) or a free purchase it falls
    back to the mock provider.

    Returns (result, error): `error` is a Response to return as-is on a gating failure
    (replay or a missing intent); otherwise `result` is the provider dict
    {"outcome", "payment_provider_ref"} and the caller handles the outcome, since the
    cart and buy now report a decline differently."""
    if payment_intent_id is not None and not isinstance(payment_intent_id, str):
        return None, Response({"detail": "Invalid payment reference."}, status = status.HTTP_400_BAD_REQUEST)
    if payment_intent_id:
        is_real = payment_intent_id not in ("free_no_charge", "mock_provider")
        if is_real and Transaction.objects.filter(payment_provider_ref = payment_intent_id).exists():
            return None, Response({"detail": "This payment has already been used."}, status = status.HTTP_409_CONFLICT)
        result = confirm_payment_intent(payment_intent_id, amount, currency, user_id = user.id)
    elif settings.STRIPE_SECRET_KEY and amount > 0:
        return None, Response({"detail": "Payment is required."}, status = status.HTTP_402_PAYMENT_REQUIRED)
    else:
        result = process_payment(SimpleNamespace(amount_payable = amount, currency = currency))
    return result, None


def _record_or_reverse(payment_ref, amount, currency, record):
    """Record a settled payment's fulfilment inside an atomic block, and if the write fails
    reverse the captured charge rather than leave the user paying for nothing.

    Shared by buy-now and the cart so the savepoint, the compensating refund and its honest
    error message are single-sourced and can't drift between the two paths. `record` takes
    the payment ref, does the writes, and returns whatever the caller needs afterwards.
    Returns (value, error): on success (record's return, None); on a failed write
    (None, Response) with the charge reversed where possible."""
    try:
        with transaction.atomic():
            value = record(payment_ref)
    except Exception:
        # Full traceback goes to the server log only; the user gets the generic message below.
        logger.exception("Recording settled payment %s failed; reversing the charge", payment_ref)
        reversed_ok = _refund_orphaned_intent(payment_ref, amount, currency)
        detail = (
            "Could not complete the purchase, so the charge has been reversed. Please try again."
            if reversed_ok else
            "Could not complete the purchase and could not automatically reverse the charge. Please contact support."
        )
        return None, Response({"detail": detail}, status = status.HTTP_500_INTERNAL_SERVER_ERROR)
    return value, None


def _reconcile_charge_refunded(charge):
    """A charge was fully refunded (e.g. an admin issued it directly in the Stripe dashboard).
    Mirror it so an order isn't still shown as paid. Idempotent: orders already marked
    refunded are skipped.

    Only acts on a FULL refund. A cart shares one PaymentIntent across several orders and a
    single-game refund is a *partial* refund of that charge, which also raises charge.refunded
    but with refunded=false - marking every order on the intent then would wrongly revoke the
    games that weren't refunded. A charge-level event can't say which order a partial refund
    was for, so we leave partials to the app's own per-order refund flow and only mirror a
    full refund, where every order on the charge is genuinely refunded."""
    if not charge.get("refunded"):
        # partial refund (or none): not safe to mark whole-intent refunded from here
        return
    intent_id = charge.get("payment_intent")
    if not intent_id:
        return
    for order in Order.objects.filter(
        transaction__payment_provider_ref = intent_id
    ).exclude(status = Order.Status.REFUNDED):
        order.status = Order.Status.REFUNDED
        order.save(update_fields = ["status"])


def _reconcile_payment_succeeded(intent):
    """A PaymentIntent was captured. In the normal flow our own pay()/checkout() already
    recorded a successful Transaction for it, so there's nothing to do. If there's no record,
    we do NOT refund here: manual capture + recording happen in one request and Stripe can
    deliver this event before that request commits, so an eager refund would reverse a
    good, in-flight payment. We only flag it, for a reconciliation sweep to resolve once the
    in-flight window has passed."""
    intent_id = intent.get("id")
    if Transaction.objects.filter(payment_provider_ref = intent_id, outcome = "success").exists():
        return
    logger.warning(
        "stripe webhook: captured intent %s has no recorded order yet; "
        "flagged for reconciliation (not refunding - may be in flight)", intent_id,
    )


@csrf_exempt
@require_http_methods(["POST"])
def stripe_webhook(request):
    """Stripe -> server reconciliation. The endpoint is unauthenticated, so the Stripe
    signature is the only trust boundary (verify_webhook_event). Idempotent via StripeEvent,
    because Stripe delivers at-least-once and retries any non-2xx. Handlers must be safe to
    run against events that race our own synchronous payment flow."""
    try:
        event = verify_webhook_event(request.body, request.META.get("HTTP_STRIPE_SIGNATURE", ""))
    except WebhookError:
        return HttpResponse(status = 400)

    # Record the event id and dispatch its handler in one transaction. If we've already
    # processed this id (Stripe delivers at-least-once), created is False and we just ack. If
    # a handler raises, the atomic block rolls back the StripeEvent row too, so we return a
    # non-2xx and Stripe's retry re-runs it rather than the failure swallowing the event.
    try:
        with transaction.atomic():
            _, created = StripeEvent.objects.get_or_create(
                event_id = event["id"], defaults = {"type": event["type"]},
            )
            if created:
                obj = event["data"]["object"]
                if event["type"] == "charge.refunded":
                    _reconcile_charge_refunded(obj)
                elif event["type"] == "payment_intent.succeeded":
                    _reconcile_payment_succeeded(obj)
                # any other event type is recorded and acknowledged with nothing to do
    except Exception:
        logger.exception("stripe webhook: handler failed for event %s", event.get("id"))
        return HttpResponse(status = 500)
    return HttpResponse(status = 200)


class OrderViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    @action(detail = True, methods = ['post'], url_path = "create-payment-intent", url_name = "create-payment-intent")
    def start_payment(self, request, pk = None):
        """Open a Stripe PaymentIntent for this single order so the browser's card element
        can collect and confirm the card, the same flow the cart uses. The price is locked
        on the order (amount_payable), so the intent, the confirm check and the charge all
        use that one number."""
        order = self.get_object()
        # only a *successful* payment blocks a fresh intent; a prior decline must be retryable
        if Transaction.objects.filter(order = order, outcome = "success").exists():
            return Response({"detail": "This order has already been paid."}, status = status.HTTP_400_BAD_REQUEST)
        # re-price to the current sale so the intent is opened for today's price, not the
        # price frozen when the order was created
        _reprice(order)
        # tag the intent with the user so a succeeded intent can't be replayed by someone else
        intent = create_payment_intent(order.amount_payable, order.currency, metadata = {"user_id": str(order.user.id)})
        return Response({**intent, "amount": str(order.amount_payable), "currency": order.currency})

    @action(detail = True, methods = ['post'])
    def pay(self, request, pk = None):
        order = self.get_object()

        # serialise this user's settlement: a double-submitted pay, or a concurrent cart
        # checkout with the same intent, waits here and then sees the order already paid,
        # instead of funding or replaying the one charge twice (H1/H2 race).
        with transaction.atomic():
            User.objects.select_for_update().get(pk = order.user_id)
            order.refresh_from_db()

            # only a *successful* payment counts as already paid; a prior decline left no
            # successful transaction, so the order can still be retried
            intent_id = request.data.get("payment_intent_id")
            if Transaction.objects.filter(order = order, outcome = "success").exists():
                # paid already (e.g. from another tab, since an unpaid order is reused).
                # Release this request's hold if it's a different intent; the one that
                # paid is left alone (_void_authorization skips intents that funded a sale).
                _void_authorization(intent_id, order.user_id)
                return Response({"status": order.status})

            # the game may have been bought elsewhere since this order was created, so don't
            # charge for it again - release the card authorisation the browser placed
            if Library.objects.filter(user = order.user, game = order.game).exists():
                _void_authorization(intent_id, order.user_id)
                return Response({"detail": "You already own this game."}, status = status.HTTP_400_BAD_REQUEST)

            # the game may have been taken down / unpublished after this order was created;
            # the cart checkout drops such items, so buy-now must refuse (and release) too
            if not Game.objects.filter(pk = order.game_id, is_published = True).exists():
                _void_authorization(intent_id, order.user_id)
                return Response({"detail": "This game is no longer available for purchase."}, status = status.HTTP_400_BAD_REQUEST)

            # re-price to the current sale before charging: a stale order can't pay an
            # expired discount (the authorised intent's amount must still match this, so a
            # sale that ended mid-flow is rejected and the hold released, then retried)
            _reprice(order)

            # same verification as the cart: a verified intent when real stripe is configured,
            # the mock provider only in mock mode or for a free order
            result, error = _settle_payment(intent_id, order.amount_payable, order.currency, order.user)
            if error is not None:
                return error
            outcome = result["outcome"]
            payment_ref = result["payment_provider_ref"]

            if outcome != "success":
                # record the decline (for audit) but via update_or_create so it overwrites any
                # earlier attempt's row instead of hitting the one-to-one. the "already paid"
                # guard keys on outcome == success, so a failure row no longer bricks a retry.
                Transaction.objects.update_or_create(
                    order = order,
                    defaults = {"outcome": outcome, "payment_provider_ref": payment_ref},
                )
                order.status = "failed"
                order.save(update_fields = ["status"])
                return Response({"status": order.status})

            def record(payment_ref):
                # update_or_create so a retry after a prior (unrecorded) decline, or any
                # stale transaction row, is replaced rather than hitting the one-to-one
                Transaction.objects.update_or_create(
                    order = order,
                    defaults = {"outcome": outcome, "payment_provider_ref": payment_ref},
                )
                order.status = "completed"
                order.save(update_fields = ["status"])
                Library.objects.get_or_create(user = order.user, game = order.game)

            _, error = _record_or_reverse(payment_ref, order.amount_payable, order.currency, record)
            if error is not None:
                return error

        # outside the settlement atomic: the purchase is committed, so a failing
        # notification can't roll it back (which would also skip the compensating refund)
        _notify_purchase(order.user, [order])
        return Response({"status": order.status})

    @action(detail = True, methods = ['post'])
    def refund(self, request, pk = None):
        order = self.get_object()
        if order.status != Order.Status.COMPLETED:
            return Response({"detail": "Only a completed order can be refunded."}, status = status.HTTP_400_BAD_REQUEST)

        already = {"detail": "A refund has already been requested for this order."}
        try:
            # the OneToOne already stops two requests, the IntegrityError catch turns a
            # racing duplicate into a clean 400 instead of a 500
            if hasattr(order, "refund_request"):
                return Response(already, status = status.HTTP_400_BAD_REQUEST)
            refund = RefundRequest.objects.create(order = order, reason = request.data.get("reason", ""))
        except IntegrityError:
            return Response(already, status = status.HTTP_400_BAD_REQUEST)
        notifications.refund_requested(refund)
        return Response(RefundRequestSerializer(refund).data, status = status.HTTP_201_CREATED)

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        return (
            Order.objects.filter(user=self.request.user)
            .select_related("game", "refund_request")   # the My orders list shows both
            .order_by("-created_at")
        )

    def get_serializer_class(self):
        # Reading orders (the My orders page) adds the game title, cover and refund
        # status; creating an order still uses the plain OrderSerializer.
        if self.action in ("list", "retrieve"):
            return OrderHistorySerializer
        return OrderSerializer

    #extra prevention from buying a game you already have - just incase but asuming that there won't be a front end option for this
    def perform_create(self, serializer):
        game = serializer.validated_data['game']
        # the storefront only lists published games, but the api takes a raw game id,
        # so block ordering a draft or a game a developer has pulled from sale
        if not game.is_published:
            raise serializers.ValidationError("This game is not available for purchase.")
        if Library.objects.filter(user=self.request.user, game=game).exists():
            raise serializers.ValidationError("You already own this game.")

        # reuse this user's unpaid order for the game instead of adding another, so
        # repeated Buy now clicks (or API calls) can't pile up pending orders. It is
        # re-priced the same way a new order would be.
        unpaid = (
            Order.objects.filter(
                user = self.request.user, game = game,
                status__in = [Order.Status.PENDING, Order.Status.FAILED],
            )
            .order_by("-created_at")
            .first()
        )
        if unpaid is not None:
            _reprice(unpaid)
            if unpaid.status != Order.Status.PENDING:
                unpaid.status = Order.Status.PENDING
                unpaid.save(update_fields = ["status"])
            serializer.instance = unpaid
            return

        # priced now for display, but re-priced at payment time so the sale can't be banked
        amount, currency, sale = _price_for(game, self.request.user)
        serializer.save(user=self.request.user, amount_payable=amount, currency=currency, sale=sale)



    serializer_class = OrderSerializer
    pagination_class = StandardResultsSetPagination

class CartItemViewset(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    serializer_class = CartItemSerializer

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = CartItem.objects.filter(cart__user = self.request.user)
        if self.action == "list":
            # The cart page shows each game's details: load them in a fixed number of queries.
            queryset = queryset.select_related("game").prefetch_related("game__categories").order_by("-added_at")
        return queryset

    #extra prevention from adding a game you already own - just incase the front end doesn't stop it
    def perform_create(self, serializer):
        game = serializer.validated_data['game']
        user = self.request.user
        if Library.objects.filter(user = user, game = game).exists():
            raise serializers.ValidationError("You already own this game.")

        if CartItem.objects.filter(cart__user = user, game = game).exists():
            raise serializers.ValidationError("This game is already in your cart.")

        cart, _ = Cart.objects.get_or_create(user = user)
        serializer.save(cart = cart)

    def _price_cart(self, user):
        """Shared pricing for the cart: returns (items, total, currency) with the active
        sale applied, or a Response to return early (empty cart, or stale items removed)."""
        items = list(self.get_queryset().select_related("game"))
        if not items:
            return None, Response({"detail": "Your cart is empty."}, status = status.HTTP_400_BAD_REQUEST)

        owned_ids = set(Library.objects.filter(user = user).values_list("game_id", flat = True))
        stale = [item for item in items if item.game_id in owned_ids or not item.game.is_published]
        if stale:
            CartItem.objects.filter(id__in = [item.id for item in stale]).delete()
            return None, Response(
                {"detail": "Some items were no longer available and have been removed from your cart. Please review and check out again."},
                status = status.HTTP_409_CONFLICT,
            )

        sale = Sale.current()
        currency = user.preferred_currency or "AUD"
        try:
            total = sum(convert(discounted(item.game.price, sale), currency) for item in items)
        except (CurrencyServiceUnavailable, ValueError):
            currency = "AUD"
            total = sum(discounted(item.game.price, sale).quantize(Decimal("0.01"), rounding = ROUND_HALF_UP) for item in items)
        return {"total": total, "currency": currency}, None

    @action(detail = False, methods = ['post'], url_path = "create-payment-intent", url_name = "create-payment-intent")
    def start_payment(self, request):
        """Price the cart and open a Stripe PaymentIntent so the browser's Payment
        Element can collect and confirm the card."""
        priced, early = self._price_cart(request.user)
        if early is not None:
            return early
        # tag the intent with the user so a succeeded intent can't be replayed by someone else
        intent = create_payment_intent(priced["total"], priced["currency"], metadata = {"user_id": str(request.user.id)})
        return Response({**intent, "amount": str(priced["total"]), "currency": priced["currency"]})

    @action(detail = False, methods = ['post'])
    def checkout(self, request):
        user = request.user

        # lock this user's cart rows for the whole checkout so a double submitted request waits for the
        # first to finish (and then sees an empty cart) instead of both charging. the user row is locked
        # too so a concurrent buy-now pay with the same intent is serialised against this checkout
        # (H2 race). in production stripe idempotency keys would back this up.
        with transaction.atomic():
            User.objects.select_for_update().get(pk = user.id)
            items = list(self.get_queryset().select_for_update(of = ("self",)).select_related("game"))
            if not items:
                return Response({"detail": "Your cart is empty."}, status = status.HTTP_400_BAD_REQUEST)

            intent_id = request.data.get("payment_intent_id")

            # price the whole cart first so a rejection below can report what was authorised
            sale = Sale.current()
            currency = user.preferred_currency or "AUD"
            try:
                priced = [(item, convert(discounted(item.game.price, sale), currency)) for item in items]
            except (CurrencyServiceUnavailable, ValueError):
                currency = "AUD"    # fall back to base currency if rates unavailable/unsupported
                priced = [(item, discounted(item.game.price, sale).quantize(Decimal("0.01"), rounding = ROUND_HALF_UP)) for item in items]

            total = sum(amount for _, amount in priced)

            # a game can be bought elsewhere (buy now) or pulled from sale after it went in the cart,
            # so drop anything the user now owns or that is no longer published before charging
            owned_ids = set(Library.objects.filter(user = user).values_list("game_id", flat = True))
            stale = [item for item in items if item.game_id in owned_ids or not item.game.is_published]
            if stale:
                CartItem.objects.filter(id__in = [item.id for item in stale]).delete()
                # the browser only authorised the card (manual capture), so release the hold
                # rather than keep money for a checkout we're rejecting
                _void_authorization(intent_id, user.id)
                return Response(
                    {"detail": "Some items were no longer available and have been removed from your cart. Please review and check out again."},
                    status = status.HTTP_409_CONFLICT,
                )

            # the browser confirms the card with the Payment Element and sends back the intent
            # id; _settle_payment verifies it succeeded for exactly this total, for this user,
            # and wasn't already used. a paid cart MUST come with a verified intent when real
            # stripe is configured - no intent only falls back to the mock charge in mock mode
            # (no key) or for a genuinely free cart.
            result, error = _settle_payment(intent_id, total, currency, user)
            if error is not None:
                return error
            if result["outcome"] != "success":
                return Response({"detail": "Payment failed."}, status = status.HTTP_402_PAYMENT_REQUIRED)

            payment_ref = result["payment_provider_ref"]

            def record(payment_ref):
                orders = []
                for item, amount in priced:
                    order = Order.objects.create(
                        user = user,
                        game = item.game,
                        amount_payable = amount,
                        currency = currency,
                        status = "completed",
                        sale = sale,
                    )
                    Transaction.objects.create(
                        order = order,
                        outcome = "success",
                        payment_provider_ref = payment_ref,
                    )
                    Library.objects.get_or_create(user = user, game = item.game)
                    orders.append(order)

                # delete only the items we actually charged for, by id, so a game added to
                # the cart mid-checkout isn't silently dropped unpaid
                CartItem.objects.filter(id__in = [item.id for item, _ in priced]).delete()
                return orders

            orders, error = _record_or_reverse(payment_ref, total, currency, record)
            if error is not None:
                return error

        # outside the settlement atomic: the orders are committed, so a failing
        # notification can't roll them back (which would also skip the compensating refund)
        _notify_purchase(user, orders)
        return Response(OrderSerializer(orders, many = True).data, status = status.HTTP_201_CREATED)

class RefundRequestViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    # gamers see their own refund requests here; admins approve or reject them
    # in the admin panel (admin_panel.py), which calls payments.refund_payment
    serializer_class = RefundRequestSerializer
    pagination_class = StandardResultsSetPagination

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        return (
            RefundRequest.objects.select_related("order__game", "order__user")
            .filter(order__user = self.request.user)
            .order_by("-requested_at")
        )
