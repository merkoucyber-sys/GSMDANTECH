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

See [API.md](API.md) for reseller API authentication, endpoints, and examples.

## Railway deployment

1. Add a PostgreSQL service to the Railway project and reference its `DATABASE_URL` from the Django app service.
2. Set `DANTECH_SECRET_KEY`, `DANTECH_CREDENTIALS_KEY`, `DANTECH_DEBUG=false`, `DANTECH_ALLOWED_HOSTS`, `DANTECH_CSRF_TRUSTED_ORIGINS`, and `DANTECH_PUBLIC_URL` in the app service's Variables. Use the Railway HTTPS domain for the host, trusted origin, and public URL. Railway does not read the local `.env` file.
3. Add payment credentials as Railway Variables; never commit them. Configure the `DANTECH_EMAIL_*` variables if production email is needed.
4. Deploy the web service. Railway installs `requirements.txt`; the `Procfile` runs migrations and collects static assets before starting Gunicorn. Add a separate Railway worker service using the same repository and environment variables, with start command `python manage.py process_supplier_orders`; it processes queued retries and polls pending FlashX and configured REST orders for replies. New supplier orders are submitted directly during checkout. Migrations create the database schema; they do not copy existing records from local SQLite.
5. Staff can sync FlashX services and PureUnlockerPro Dhru Fusion account-activation plans from **Admin dashboard → Suppliers → Sync catalog**. To connect a provider, choose **API**, then select its protocol: **FlashX**, **Dhru Fusion**, or **Universal REST API**. For PureUnlockerPro, choose **Dhru Fusion**, set the API URL to `https://pureunlockerpro.com/distributor-api.html`, use the PureUnlockerPro account email as the API username, and paste the `pup_live_…` key from its API Dashboard. The API key is stored encrypted. Test the connection, then sync the catalog. New offers stay hidden until staff sets a customer price and publishes them; existing prices are preserved. The PureUnlockerPro customer must enter their PureUnlockerPro account email at checkout. Confirmed activation logins are encrypted at rest and shown only in that customer's order history. The provider docs say reseller API orders spend that account's credits (1 credit = 1 USD); add credits before publishing offers. For a distributor-funded account, PureUnlockerPro must provision it. Unsupported services are skipped and reported. For manual fulfillment, choose **Manual**; those orders are sent to staff review without an API call. To publish an official tool website, edit the product in **Manage tools** and add its HTTPS URL; signed-in customers can open active links from **Tools Library**.

   For another HTTPS/JSON distributor, choose **API → Universal REST API** and enter that provider's documented API base URL, credential, and configuration JSON. The JSON describes `auth` (`none`, `api_key_header`, `bearer`, or `basic`), `submit` and `status` methods/relative paths, the JSON submit `body`, and dotted response paths in `status.fields`. An optional `submit.fields` maps the initial submit response when its shape differs from the status response (the provider reference is required; status may be absent until polling). The submit body and paths can use `{{service_id}}`, `{{offer_type}}`, `{{customer_email}}`, `{{client_reference}}`, and (for status lookup) `{{provider_reference}}`; headers and bodies can also use encrypted `{{api_credential}}` and `{{api_username}}` placeholders. `status.status_values` maps provider status strings to `success`, `failed`, or `pending`; only map a status to `failed` when the provider confirms the order was not fulfilled. Credentials can be mapped with `username`, `password`, and optional `expires_at` fields. Pending orders with a returned provider reference are checked every 30 seconds; confirmed login details are encrypted and appear in the customer's history. For example:

   ```json
   {
     "auth": {"type": "api_key_header", "header": "X-API-Key"},
     "submit": {
       "method": "POST",
       "path": "/orders",
       "fields": {"provider_reference": "order.id"},
       "body": {
         "service_id": "{{service_id}}",
         "email": "{{customer_email}}",
         "client_reference": "{{client_reference}}"
       }
     },
     "status": {
       "method": "GET",
       "path": "/orders/{{provider_reference}}",
       "fields": {
         "status": "order.status",
         "provider_reference": "order.id",
         "message": "order.reply",
         "username": "order.username",
         "password": "order.password",
         "expires_at": "order.expires_at"
       },
       "status_values": {
         "success": ["completed", "replied", "expired"],
         "failed": ["failed", "rejected"]
       }
     }
   }
   ```

   Each provider still requires its API's endpoint/auth/field details from its documentation; REST alone does not define a universal order format. Custom REST catalog sync and balance display are not included, so add those offers manually using the provider's exact service IDs. FlashX and Dhru Fusion use their built-in integrations and do not need custom REST JSON.
6. New public registrations are automatically reseller accounts, and the customer navigation displays that role. The account migration also converts existing client accounts to resellers without changing staff or admin roles. API orders are submitted during checkout when the customer's wallet has enough funds. Confirmed supplier successes complete automatically; confirmed failures are refunded automatically. Manual orders and unclear API responses remain in **Admin dashboard → Supplier orders** for review. If an API reports insufficient supplier credits without charging the order, the customer sees **Processing** and is told not to order again; the worker retries automatically every few seconds without charging the customer again, and staff see the insufficient-balance alert while the order is queued or processing. PureUnlockerPro Dhru services activate customer accounts for the plan duration; they are not rentals, and the customer's email is required. Returned login details appear in that customer's order history. Completing an activation updates the order status without changing the customer's GSMDANTECH login status.

For an existing SQLite data transfer, copy the exact local `DANTECH_CREDENTIALS_KEY` into Railway before importing. It decrypts stored supplier and shared tool-account credentials; generating a replacement makes existing encrypted values unreadable. Keep the data export private and never commit it.

Railway's filesystem is not persistent for new user-uploaded media. Use persistent storage or object storage if admins will upload new product images.
