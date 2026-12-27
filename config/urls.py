"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib.auth.views import LogoutView
from django.conf import settings
from django.urls import path, reverse_lazy
from django.conf.urls.static import static
from django.views.generic import RedirectView

from accounts import views
from marketplace import api as marketplace_api
from marketplace import views as marketplace_views
from wallet import views as wallet_views

urlpatterns = [
    path('', views.home, name='home'),
    path(
        'admin/marketplace/toolaccessaccount/',
        RedirectView.as_view(
            url=reverse_lazy('tool_account_manager'),
            permanent=True,
        ),
    ),
    path('login/', views.login_view, name='login'),
    path('register/', views.register, name='register'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('dashboard/', views.dashboard, name='dashboard'),
    path('admin-panel/', views.admin_dashboard, name='admin_dashboard'),
    path('account/', views.account, name='account'),
    path('account/api-access/', views.api_access, name='api_access'),
    path('api/', marketplace_api.api_docs, name='api_docs'),
    path('api/docs/', marketplace_api.api_docs, name='api_documentation'),
    path('api/v1/catalog/', marketplace_api.api_catalog, name='api_catalog'),
    path('api/v1/wallet/', marketplace_api.api_wallet, name='api_wallet'),
    path('api/v1/orders/', marketplace_api.api_orders, name='api_orders'),
    path(
        'api/v1/orders/<int:order_id>/',
        marketplace_api.api_order_detail,
        name='api_order_detail',
    ),
    path('wallet/', wallet_views.wallet, name='wallet'),
    path(
        'admin-panel/exchange-rates/',
        wallet_views.exchange_rate_manager,
        name='exchange_rate_manager',
    ),
    path(
        'admin-panel/payment-instructions/',
        wallet_views.payment_instructions_manager,
        name='payment_instructions_manager',
    ),
    path(
        'admin-panel/manual-deposits/',
        wallet_views.manual_deposit_manager,
        name='manual_deposit_manager',
    ),
    path(
        'admin-panel/manual-deposits/<uuid:claim_id>/review/',
        wallet_views.review_manual_deposit,
        name='review_manual_deposit',
    ),
    path(
        'wallet/manual-deposits/claim/',
        wallet_views.submit_manual_deposit_claim,
        name='submit_manual_deposit_claim',
    ),
    path('wallet/add-funds/', wallet_views.add_funds, name='add_funds'),
    path(
        'wallet/payment/<uuid:reference>/',
        wallet_views.payment_detail,
        name='payment_detail',
    ),
    path(
        'wallet/payment/<uuid:reference>/status/',
        wallet_views.payment_status,
        name='payment_status',
    ),
    path(
        'wallet/payment/<uuid:reference>/verify/',
        wallet_views.verify_binance_payment,
        name='verify_binance_payment',
    ),
    path(
        'wallet/payment/return/<uuid:reference>/',
        wallet_views.payment_return,
        name='payment_return',
    ),
    path(
        'wallet/webhooks/mpesa/stk/',
        wallet_views.mpesa_stk_callback,
        name='mpesa_stk_callback',
    ),
    path(
        'wallet/webhooks/mpesa/paybill/',
        wallet_views.mpesa_paybill_callback,
        name='mpesa_c2b_callback',
    ),
    path(
        'wallet/webhooks/mpesa/paybill/validate/',
        wallet_views.mpesa_paybill_validation,
        name='mpesa_c2b_validation',
    ),
    path(
        'wallet/webhooks/flutterwave/',
        wallet_views.flutterwave_webhook,
        name='flutterwave_webhook',
    ),
    path(
        'wallet/webhooks/binance/',
        wallet_views.binance_webhook,
        name='binance_webhook',
    ),
    path(
        'wallet/webhooks/paypal/',
        wallet_views.paypal_webhook,
        name='paypal_webhook',
    ),
    path('rentals/', marketplace_views.rental_history, name='rental_history'),
    path('tools/library/', marketplace_views.tool_library, name='tool_library'),
    path('tools/', marketplace_views.tool_catalog, name='tool_catalog'),
    path('admin-panel/tools/', marketplace_views.tool_product_manager, name='tool_product_manager'),
    path(
        'admin-panel/tools/<int:tool_id>/edit/',
        marketplace_views.edit_tool_product,
        name='edit_tool_product',
    ),
    path(
        'admin-panel/tools/<int:tool_id>/delete/',
        marketplace_views.delete_tool_product,
        name='delete_tool_product',
    ),
    path(
        'admin-panel/tools/<int:tool_id>/toggle/',
        marketplace_views.toggle_tool_product,
        name='toggle_tool_product',
    ),
    path(
        'admin-panel/supplier-offers/<int:offer_id>/update/',
        marketplace_views.update_supplier_offer,
        name='update_supplier_offer',
    ),
    path(
        'admin-panel/reseller-prices/',
        marketplace_views.reseller_price_manager,
        name='reseller_price_manager',
    ),
    path(
        'admin-panel/reseller-prices/<int:price_id>/delete/',
        marketplace_views.delete_reseller_price,
        name='delete_reseller_price',
    ),
    path(
        'admin-panel/suppliers/',
        marketplace_views.supplier_manager,
        name='supplier_manager',
    ),
    path(
        'admin-panel/api-access/',
        marketplace_views.reseller_api_manager,
        name='reseller_api_manager',
    ),
    path(
        'admin-panel/suppliers/<int:supplier_id>/edit/',
        marketplace_views.edit_supplier,
        name='edit_supplier',
    ),
    path(
        'admin-panel/suppliers/<int:supplier_id>/test/',
        marketplace_views.test_supplier_connection,
        name='test_supplier_connection',
    ),
    path(
        'admin-panel/suppliers/<int:supplier_id>/sync/',
        marketplace_views.sync_supplier_catalog,
        name='sync_supplier_catalog',
    ),
    path(
        'admin-panel/supplier-orders/',
        marketplace_views.supplier_order_manager,
        name='supplier_order_manager',
    ),
    path(
        'admin-panel/supplier-orders/<int:order_id>/review/',
        marketplace_views.review_supplier_order,
        name='review_supplier_order',
    ),
    path(
        'supplier-orders/<int:order_id>/cancel/',
        marketplace_views.cancel_supplier_order,
        name='cancel_supplier_order',
    ),
    path('tools/<int:tool_id>/rent/', marketplace_views.rent_tool, name='rent_tool'),
    path('tools/<int:tool_id>/credits/', marketplace_views.buy_credits, name='buy_credits'),
    path(
        'supplier-offers/<int:offer_id>/order/',
        marketplace_views.buy_supplier_offer,
        name='buy_supplier_offer',
    ),
    path('rentals/<int:rental_id>/access/', marketplace_views.rental_access, name='rental_access'),
    path('admin-panel/tool-accounts/', marketplace_views.tool_account_manager, name='tool_account_manager'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
