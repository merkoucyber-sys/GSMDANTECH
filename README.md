# GSMDANTECH

Mobile web repair tools server.

## Local development

1. Create and activate a Python virtual environment.
2. Install dependencies with `python -m pip install -r requirements.txt`.
3. Copy `.env.example` to `.env`.
4. Generate a Django secret key with:

   ```powershell
   python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
   ```

   Put the generated value in `DANTECH_SECRET_KEY` in `.env`.
5. Run `python manage.py migrate`, then `python manage.py runserver`.

The local `.env`, SQLite database, and virtual environment are excluded from Git. Never commit payment credentials. Set `DANTECH_DEBUG=false` and configure `DANTECH_ALLOWED_HOSTS` for deployment. Payment provider callbacks require a public HTTPS URL in `DANTECH_PUBLIC_URL`.

See [PAYMENTS.md](PAYMENTS.md) for payment provider setup.
