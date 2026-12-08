import secrets
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils.html import escape
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import EmailOTPChallenge


class OTPDeliveryError(Exception):
    """Raised when a challenge was created but its code could not be delivered."""


class VerificationStatus(Enum):
    VALID = "valid"
    INVALID = "invalid"
    EXPIRED = "expired"
    LOCKED = "locked"


@dataclass(frozen=True)
class VerificationResult:
    status: VerificationStatus
    user: object | None = None


def _digest(challenge_id, code):
    return salted_hmac(
        "backend.email-otp",
        f"{challenge_id}:{code}",
        secret=settings.SECRET_KEY,
        algorithm="sha256",
    ).hexdigest()


def _send_code_email(user, code):
    minutes = settings.EMAIL_OTP_TTL_SECONDS // 60
    if user.email_verified:
        subject = "Your TIL Store sign-in code"
        purpose = "Use this code to finish signing in to TIL Store."
    else:
        subject = "Verify your TIL Store email address"
        purpose = "Use this code to verify your email address and activate your TIL Store account."
    text = (
        f"Hi {user.display_name or user.username},\n\n"
        f"{purpose}\n\n"
        f"Your TIL Store verification code is {code}. It expires in {minutes} minutes.\n\n"
        "If you did not try to sign in, you can ignore this email and your account stays safe."
    )
    html = (
        f"<p>Hi {escape(user.display_name or user.username)},</p>"
        f"<p>{purpose}</p>"
        f'<p style="font-size:28px;font-weight:bold;letter-spacing:6px">{code}</p>'
        f"<p>This code expires in {minutes} minutes.</p>"
        "<p>If you did not try to sign in, you can ignore this email.</p>"
    )
    message = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    message.attach_alternative(html, "text/html")
    message.send(fail_silently=False)


def issue_email_otp(user):
    """Create and email a single-use code without retaining the plaintext code."""

    now = timezone.now()
    code = f"{secrets.randbelow(1_000_000):06d}"

    with transaction.atomic():
        EmailOTPChallenge.objects.filter(
            user=user, consumed_at__isnull=True
        ).update(consumed_at=now)
        challenge = EmailOTPChallenge(
            user=user,
            expires_at=now + timedelta(seconds=settings.EMAIL_OTP_TTL_SECONDS),
        )
        challenge.code_digest = _digest(challenge.id, code)
        challenge.save()

    try:
        _send_code_email(user, code)
    except Exception as exc:
        challenge.delete()
        raise OTPDeliveryError from exc

    return challenge


def verify_email_otp(challenge_id, code):
    """Verify a code transactionally so it cannot be reused by concurrent requests."""

    now = timezone.now()
    with transaction.atomic():
        try:
            challenge = (
                EmailOTPChallenge.objects.select_for_update()
                .select_related("user")
                .get(pk=challenge_id)
            )
        except (EmailOTPChallenge.DoesNotExist, ValueError):
            return VerificationResult(VerificationStatus.INVALID)

        if challenge.consumed_at is not None:
            return VerificationResult(VerificationStatus.INVALID)

        if challenge.expires_at <= now:
            challenge.consumed_at = now
            challenge.save(update_fields=["consumed_at"])
            return VerificationResult(VerificationStatus.EXPIRED)

        if challenge.attempt_count >= settings.EMAIL_OTP_MAX_ATTEMPTS:
            challenge.consumed_at = now
            challenge.save(update_fields=["consumed_at"])
            return VerificationResult(VerificationStatus.LOCKED)

        if not constant_time_compare(challenge.code_digest, _digest(challenge.id, code)):
            challenge.attempt_count += 1
            update_fields = ["attempt_count"]
            status = VerificationStatus.INVALID
            if challenge.attempt_count >= settings.EMAIL_OTP_MAX_ATTEMPTS:
                challenge.consumed_at = now
                update_fields.append("consumed_at")
                status = VerificationStatus.LOCKED
            challenge.save(update_fields=update_fields)
            return VerificationResult(status)

        challenge.consumed_at = now
        challenge.save(update_fields=["consumed_at"])
        user = challenge.user
        if not user.email_verified:
            # The user just read a code sent to this address, so they own it.
            user.email_verified = True
            user.save(update_fields=["email_verified"])
        return VerificationResult(VerificationStatus.VALID, user)
