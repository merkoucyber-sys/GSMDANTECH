from .models import ResellerAPISettings


DEFAULT_API_SITE_URL = "https://gsmdantech.up.railway.app"


def current_api_settings():
    return ResellerAPISettings.objects.filter(pk=1).first()


def public_api_base_url():
    api_settings = current_api_settings()
    site_url = (
        api_settings.public_site_url
        if api_settings
        else DEFAULT_API_SITE_URL
    )
    return f"{site_url.rstrip('/')}/api/v1/"


def reseller_api_is_enabled():
    api_settings = current_api_settings()
    return api_settings.is_enabled if api_settings else True
