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
5. Generate a Fernet key with:

   ```powershell
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Put it in `DANTECH_CREDENTIALS_KEY` in `.env`. Keep this key stable; changing it makes saved supplier and tool-account credentials unreadable.
6. Run `python manage.py migrate`, then `python manage.py runserver`. In a second terminal, run `python manage.py process_supplier_orders` to process queued retries and any legacy queued orders.

The local `.env`, SQLite database, and virtual environment are excluded from Git. Never commit payment credentials. Set `DANTECH_DEBUG=false` and configure `DANTECH_ALLOWED_HOSTS` for deployment. Payment provider callbacks require a public HTTPS URL in `DANTECH_PUBLIC_URL`.

See [PAYMENTS.md](PAYMENTS.md) for payment provider setup.

## Railway deployment

1. Add a PostgreSQL service to the Railway project and reference its `DATABASE_URL` from the Django app service.
2. Set `DANTECH_SECRET_KEY`, `DANTECH_CREDENTIALS_KEY`, `DANTECH_DEBUG=false`, `DANTECH_ALLOWED_HOSTS`, `DANTECH_CSRF_TRUSTED_ORIGINS`, and `DANTECH_PUBLIC_URL` in the app service's Variables. Use the Railway HTTPS domain for the host, trusted origin, and public URL. Railway does not read the local `.env` file.
3. Add payment credentials as Railway Variables; never commit them. Configure the `DANTECH_EMAIL_*` variables if production email is needed.
4. Deploy the web service. Railway installs `requirements.txt`; the `Procfile` runs migrations and collects static assets before starting Gunicorn. Add a separate Railway worker service using the same repository and environment variables, with start command `python manage.py process_supplier_orders`; it processes queued retries and any legacy queued orders. New REST orders are submitted directly during checkout. Migrations create the database schema; they do not copy existing records from local SQLite.
5. Staff can sync FlashX services from **Admin dashboard → Suppliers → Sync catalog**. The sync supports FlashX catalog rows grouped under `rentals` and `activations`, including rental durations split across `duration` and `period`. Existing customer prices are preserved; newly discovered offers stay hidden at a placeholder price until staff configures and publishes them. Unsupported catalog service types are skipped and reported rather than aborting the whole sync. Staff can also manually add a supported rental, activation, or credit offer from **Admin dashboard → Manage tools → Add a supplier offer** by entering its exact FlashX service ID. For manual fulfillment, first add a supplier with **Manual fulfillment** under **Suppliers**, then leave the service ID blank when adding the offer. Manual orders go directly to staff review without an API call. To publish an official tool website, edit the product in **Manage tools** and add its HTTPS URL; signed-in customers can open active links from **Tools Library**.
6. New public registrations are automatically reseller accounts, and the customer navigation displays that role. The account migration also converts existing client accounts to resellers without changing staff or admin roles. REST API orders are submitted directly during checkout when the customer's wallet has enough funds. Confirmed supplier successes complete automatically; confirmed failures are refunded automatically. FlashX rentals need no email address; returned login credentials are encrypted at rest and shown only in that customer's order history. Manual orders and unclear API responses remain in **Admin dashboard → Supplier orders** for review. If an API reports insufficient supplier funds, the customer sees **Processing** and is told not to order again; the worker retries automatically every few seconds without charging the customer again, and staff see the insufficient-balance alert while the order is queued or processing. Staff can top up the supplier account. Staff can still confirm activations completed directly with the distributor. Completing an activation updates the order status without changing the customer's GSMDANTECH login status.

For an existing SQLite data transfer, copy the exact local `DANTECH_CREDENTIALS_KEY` into Railway before importing. It decrypts stored supplier and shared tool-account credentials; generating a replacement makes existing encrypted values unreadable. Keep the data export private and never commit it.

Railway's filesystem is not persistent for new user-uploaded media. Use persistent storage or object storage if admins will upload new product images.
