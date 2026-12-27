import hashlib
import secrets

from django.utils import timezone

from .models import ResellerAPIKey


def hash_api_key(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def issue_reseller_api_key(user):
    token = f"gsmd_{secrets.token_urlsafe(32)}"
    ResellerAPIKey.objects.update_or_create(
        user=user,
        defaults={
            "key_hash": hash_api_key(token),
            "key_prefix": token[:12],
            "created_at": timezone.now(),
            "last_used_at": None,
        },
    )
    return token
