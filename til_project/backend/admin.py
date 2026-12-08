from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import (
    AdminAction, Cart, CartItem, Category, Game, GameTakedown, Library, Order,
    RefundRequest, Transaction, User,
)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("username", "email", "display_name", "role", "is_staff")
    list_filter = ("role", "is_staff", "is_active")
    search_fields = ("username", "email", "display_name")
    fieldsets = BaseUserAdmin.fieldsets + (
        (
            "Platform profile",
            {"fields": ("display_name", "role", "profile_image", "preferred_currency")},
        ),
    )
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ("Platform profile", {"fields": ("email", "display_name", "role")}),
    )


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


@admin.register(Game)
class GameAdmin(admin.ModelAdmin):
    list_display = ("title", "developer", "price", "is_published", "created_at")
    list_filter = ("is_published", "categories")
    search_fields = ("title", "developer__username", "developer__display_name")
    filter_horizontal = ("categories",)
    readonly_fields = ("created_at",)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "game", "amount_payable", "currency", "status", "created_at")
    list_filter = ("status", "currency")
    search_fields = ("user__username", "game__title")
    readonly_fields = ("created_at",)


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "outcome", "payment_provider_ref", "processed_at")
    list_filter = ("outcome",)
    readonly_fields = ("processed_at",)


@admin.register(Library)
class LibraryAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "game", "acquired_at")
    search_fields = ("user__username", "game__title")
    readonly_fields = ("acquired_at",)


@admin.register(RefundRequest)
class RefundRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "status", "requested_at", "resolved_at")
    list_filter = ("status",)
    readonly_fields = ("requested_at",)


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "created_at")
    readonly_fields = ("created_at",)


@admin.register(CartItem)
class CartItemAdmin(admin.ModelAdmin):
    list_display = ("id", "cart", "game", "added_at")
    search_fields = ("cart__user__username", "game__title")
    readonly_fields = ("added_at",)

@admin.register(AdminAction)
class AdminActionAdmin(admin.ModelAdmin):
    list_display = ("created_at", "admin", "action", "target_label")
    list_filter = ("action",)
    search_fields = ("target_label", "reason", "admin__username")

    # The log is read-only, even here.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(GameTakedown)
class GameTakedownAdmin(admin.ModelAdmin):
    list_display = ("game", "admin", "created_at")