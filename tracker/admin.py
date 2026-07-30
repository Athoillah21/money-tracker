from django.contrib import admin

from .models import Budget, Category, Transaction, Wallet


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ['name', 'kind', 'color_slot', 'is_archived']
    list_filter = ['kind', 'is_archived']
    search_fields = ['name']


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ['name', 'wallet_type', 'opening_balance', 'is_archived']
    list_filter = ['wallet_type', 'is_archived']


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ['date', 'category', 'wallet', 'amount', 'note']
    list_filter = ['category__kind', 'category', 'wallet']
    search_fields = ['note']
    date_hierarchy = 'date'
    list_select_related = ['category', 'wallet']


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = ['category', 'month', 'amount']
    list_filter = ['month', 'category']
