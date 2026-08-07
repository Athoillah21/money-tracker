from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),

    path('transactions/', views.transaction_list, name='transaction_list'),
    path('transactions/new/', views.transaction_create, name='transaction_create'),
    path('transactions/<int:pk>/edit/', views.transaction_edit, name='transaction_edit'),
    path('transactions/<int:pk>/delete/', views.transaction_delete, name='transaction_delete'),
    path('transactions/scan/', views.receipt_scan, name='receipt_scan'),

    path('categories/', views.category_list, name='category_list'),
    path('categories/new/', views.category_create, name='category_create'),
    path('categories/<int:pk>/edit/', views.category_edit, name='category_edit'),
    path('categories/<int:pk>/delete/', views.category_delete, name='category_delete'),

    path('wallets/', views.wallet_list, name='wallet_list'),
    path('wallets/new/', views.wallet_create, name='wallet_create'),
    # Before the <int:pk> wallet routes only for readability -- "transfers"
    # cannot match an int converter, so the order is not load-bearing.
    path('wallets/transfers/new/', views.transfer_create, name='transfer_create'),
    path(
        'wallets/transfers/<int:pk>/edit/',
        views.transfer_edit, name='transfer_edit',
    ),
    path(
        'wallets/transfers/<int:pk>/delete/',
        views.transfer_delete, name='transfer_delete',
    ),
    path('wallets/<int:pk>/edit/', views.wallet_edit, name='wallet_edit'),
    path('wallets/<int:pk>/delete/', views.wallet_delete, name='wallet_delete'),

    path('budgets/', views.budget_list, name='budget_list'),
    path('budgets/<int:pk>/delete/', views.budget_delete, name='budget_delete'),

    path('rate/refresh/', views.rate_refresh, name='rate_refresh'),
    path('rate/override/', views.rate_override, name='rate_override'),

    path('export.csv', views.export_csv, name='export_csv'),
    path('import/', views.import_csv, name='import_csv'),

    path(
        'login/',
        auth_views.LoginView.as_view(
            template_name='tracker/login.html', redirect_authenticated_user=True,
        ),
        name='login',
    ),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
]
