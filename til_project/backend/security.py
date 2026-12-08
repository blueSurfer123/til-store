from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import LoginThrottle


def _client_ip(request):
    # REMOTE_ADDR is supplied by the web server. Do not trust a client-provided
    # X-Forwarded-For header unless a known reverse proxy sanitises it first.
    return request.META.get("REMOTE_ADDR", "unknown")


def _key_hash(scope, value):
    return salted_hmac(
        f"login-throttle:{scope}", value, algorithm="sha256"
    ).hexdigest()


def _keys(request, username):
    ip_address = _client_ip(request)
    normalised_username = (username or "").strip().casefold()
    return (
        (LoginThrottle.Scope.IP, _key_hash(LoginThrottle.Scope.IP, ip_address)),
        (
            LoginThrottle.Scope.IDENTITY,
            _key_hash(
                LoginThrottle.Scope.IDENTITY,
                f"{ip_address}\0{normalised_username}",
            ),
        ),
    )


def login_retry_after(request, username):
    """Return lockout seconds, or zero when another attempt is allowed."""
    now = timezone.now()
    # The two-key query is deliberately kept explicit so each scope can use the
    # same digest without leaking the submitted username or the source address.
    locked_until = []
    for scope, key_hash in _keys(request, username):
        record = LoginThrottle.objects.filter(scope=scope, key_hash=key_hash).first()
        if record and record.locked_until and record.locked_until > now:
            locked_until.append(record.locked_until)
    if not locked_until:
        return 0
    return max(1, int((max(locked_until) - now).total_seconds()) + 1)


def _get_locked_record(scope, key_hash, now):
    try:
        return LoginThrottle.objects.select_for_update().get(
            scope=scope, key_hash=key_hash
        )
    except LoginThrottle.DoesNotExist:
        # The inner savepoint lets a concurrent first failure win the unique-key
        # race without breaking the surrounding transaction.
        try:
            with transaction.atomic():
                return LoginThrottle.objects.create(
                    scope=scope,
                    key_hash=key_hash,
                    window_started_at=now,
                )
        except IntegrityError:
            return LoginThrottle.objects.select_for_update().get(
                scope=scope, key_hash=key_hash
            )


def record_login_failure(request, username):
    now = timezone.now()
    window = timedelta(seconds=settings.LOGIN_FAILURE_WINDOW_SECONDS)
    lockout = timedelta(seconds=settings.LOGIN_LOCKOUT_SECONDS)

    with transaction.atomic():
        for scope, key_hash in _keys(request, username):
            record = _get_locked_record(scope, key_hash, now)
            if now - record.window_started_at >= window:
                record.failure_count = 0
                record.window_started_at = now
                record.locked_until = None

            record.failure_count += 1
            max_failures = (
                settings.LOGIN_IP_MAX_FAILURES
                if scope == LoginThrottle.Scope.IP
                else settings.LOGIN_MAX_FAILURES
            )
            if record.failure_count >= max_failures:
                record.locked_until = now + lockout
            record.save()

    return login_retry_after(request, username)


def clear_login_failures(request, username):
    # A valid login clears the per-identity counter. Keep the IP-wide counter:
    # otherwise an attacker could use their own valid account to repeatedly
    # reset the protection while guessing passwords for other accounts.
    for scope, key_hash in _keys(request, username):
        if scope == LoginThrottle.Scope.IDENTITY:
            LoginThrottle.objects.filter(scope=scope, key_hash=key_hash).delete()


# Registration and password-reset requests are limited per IP address, using
# the same hashed LoginThrottle rows as login so no raw IPs are stored.
_REQUEST_LIMITS = {
    LoginThrottle.Scope.REGISTER: "REGISTER_IP_MAX_REQUESTS",
    LoginThrottle.Scope.PASSWORD_RESET: "PASSWORD_RESET_IP_MAX_REQUESTS",
}


def consume_request_allowance(request, scope):
    """Count one request for this IP and scope.

    Returns 0 when the request may go ahead, otherwise the number of seconds
    until the IP may try again (the request must then be refused).
    """
    now = timezone.now()
    window = timedelta(seconds=settings.REQUEST_LIMIT_WINDOW_SECONDS)
    max_requests = getattr(settings, _REQUEST_LIMITS[scope])
    key_hash = _key_hash(scope, _client_ip(request))

    with transaction.atomic():
        record = _get_locked_record(scope, key_hash, now)
        if now - record.window_started_at >= window:
            record.failure_count = 0
            record.window_started_at = now
            record.locked_until = None

        if record.locked_until and record.locked_until > now:
            return max(1, int((record.locked_until - now).total_seconds()) + 1)

        record.failure_count += 1
        if record.failure_count >= max_requests:
            # This request is still allowed; the next one inside the window is not.
            record.locked_until = record.window_started_at + window
        record.save()
    return 0
