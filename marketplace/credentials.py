from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def _fernet():
    key = settings.TOOL_CREDENTIALS_ENCRYPTION_KEY
    if not key:
        raise ImproperlyConfigured(
            "Set DANTECH_CREDENTIALS_KEY to a Fernet key before managing encrypted credentials."
        )

    try:
        return Fernet(key.encode("ascii"))
    except (TypeError, UnicodeEncodeError, ValueError) as error:
        raise ImproperlyConfigured(
            "DANTECH_CREDENTIALS_KEY must be a valid Fernet key."
        ) from error


def encrypt_secret(secret):
    if not isinstance(secret, str):
        secret = str(secret)
    return _fernet().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext):
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as error:
        raise ImproperlyConfigured(
            "Stored credentials cannot be decrypted; check the encryption key."
        ) from error
