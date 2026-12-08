import zipfile

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.password_validation import validate_password
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from rest_framework import serializers

from .currency import SUPPORTED_CURRENCIES

from decimal import ROUND_HALF_UP, Decimal

from .models import Cart, CartItem, Game, Category, Library, Order, RefundRequest, Sale, User, normalise_new_email
from .sales import discounted


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name"]


class GameSerializer(serializers.ModelSerializer):
    categories = CategorySerializer(many = True, read_only = True)
    owned = serializers.SerializerMethodField()
    on_sale = serializers.SerializerMethodField()
    sale_price = serializers.SerializerMethodField()

    category_ids = serializers.PrimaryKeyRelatedField(
        many = True,
        write_only = True,
        source = 'categories',
        queryset = Category.objects.all(),
        required = False
    )

    class Meta:
        model = Game
        fields = [
            "id",
            "title",
            "description",
            "price",
            "cover_image",
            "developer",
            "categories",
            "is_published",
            "created_at",
            "owned",
            "on_sale",
            "sale_price",
            "category_ids",
            "game_file",
        ]

        read_only_fields = ["developer"]
        # Upload only: the file is served through the library download
        # endpoint to owners, so its URL must not appear in public listings.
        extra_kwargs = {"game_file": {"write_only": True}}


    def get_fields(self):
        fields = super().get_fields()
        # A new game must ship a file; when editing, leaving it out keeps the current one.
        if self.instance is not None:
            fields["game_file"].required = False
        return fields


    def get_owned(self, obj):
        return obj.id in self.context.get('owned_ids', set())


    def _sale(self):
        # the store list preloads the active sale into context so this is one query
        # for the whole page; otherwise look it up once and cache it on the serializer
        # (many=True reuses one child instance) so it stays one query, not one per game.
        if 'sale' in self.context:
            return self.context['sale']
        if not hasattr(self, '_sale_cache'):
            self._sale_cache = Sale.current()
        return self._sale_cache


    def get_on_sale(self, obj):
        return self._sale() is not None


    def get_sale_price(self, obj):
        # the discounted base (AUD) price for display, or null when no sale is on.
        # the frontend converts it with the same currency picker it uses for price.
        sale = self._sale()
        if sale is None:
            return None
        return str(discounted(obj.price, sale).quantize(Decimal("0.01"), rounding = ROUND_HALF_UP))


    def validate(self, attrs):
        # Taken-down games stay unpublished until an admin restores them.
        if attrs.get("is_published") and getattr(self.instance, "takedown", None):
            raise serializers.ValidationError(
                "An admin has taken this game down, so it can't be published right now."
            )
        return attrs


    def validate_category_ids(self, value):
        if self.instance is None and len(value) < 1:
            raise serializers.ValidationError("At least one category is required.")
        return value


    def validate_price(self, value):
        # The form's min="0" is only a browser hint; without this a negative price
        # could be sent straight to the API and orders would get negative totals.
        if value < 0:
            raise serializers.ValidationError("Price cannot be negative. Use 0 for a free game.")
        return value


    def validate_game_file(self, value):
        # The browser's accept=".zip" is only a hint, so the real checks happen here.
        if not value.name.lower().endswith(".zip"):
            raise serializers.ValidationError("The game file must be a .zip archive.")
        max_bytes = settings.GAME_FILE_MAX_BYTES
        if value.size > max_bytes:
            raise serializers.ValidationError(
                f"The game file must be {max_bytes // (1024 * 1024)} MB or smaller."
            )
        # A name ending in .zip proves nothing; check the content is really a zip archive,
        # the same way ImageField checks that a cover is really an image.
        is_zip = zipfile.is_zipfile(value)
        value.seek(0)
        if not is_zip:
            raise serializers.ValidationError("The game file is not a valid .zip archive.")
        return value



class OrderSerializer(serializers.ModelSerializer):
    class Meta:
        model = Order
        fields = [
            "id",
            "user",
            "game",
            "amount_payable",
            "currency",
            "status",
            "sale",
            "created_at",
        ]
        read_only_fields = [
            "user",
            "amount_payable",
            "currency",
            "status",
            "sale",
            "created_at",
        ]


class SaleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Sale
        fields = ["id", "name", "percent_off", "is_active", "activated_at", "deactivated_at", "created_at"]
        read_only_fields = ["id", "is_active", "activated_at", "deactivated_at", "created_at"]

    def validate_percent_off(self, value):
        if not (1 <= value <= 95):
            raise serializers.ValidationError("Discount must be between 1 and 95 percent.")
        return value


class RefundRequestSerializer(serializers.ModelSerializer):
    order = OrderSerializer(read_only = True)

    class Meta:
        model = RefundRequest
        fields = ["id", "order", "reason", "status", "requested_at", "resolved_at"]
        read_only_fields = ["id", "order", "status", "requested_at", "resolved_at"]


class CartItemSerializer(serializers.ModelSerializer):
    game = GameSerializer(read_only = True)
    game_id = serializers.PrimaryKeyRelatedField(
        write_only = True,
        source = "game",
        queryset = Game.objects.filter(is_published = True),
    )

    class Meta:
        model = CartItem
        fields = ["id", "game", "game_id", "added_at"]


class CartSerializer(serializers.ModelSerializer):
    items = CartItemSerializer(many = True, read_only = True)

    class Meta:
        model = Cart
        fields = ["id", "items", "created_at"]


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "username", "email", "display_name", "role", "preferred_currency")
        read_only_fields = fields


class RegistrationSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, validators=[validate_password])

    class Meta:
        model = User
        fields = ("username", "email", "display_name", "role", "password")

    def validate_email(self, value):
        return normalise_new_email(value, serializers.ValidationError)

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class LibraryGameSerializer(serializers.ModelSerializer):
    categories = CategorySerializer(many=True, read_only=True)
    developer_name = serializers.CharField(source="developer.display_name", read_only=True)

    class Meta:
        model = Game
        fields = ("id", "title", "description", "price", "cover_image", "developer_name", "categories")


class LibrarySerializer(serializers.ModelSerializer):
    game = LibraryGameSerializer(read_only=True)
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = Library
        fields = ("game", "acquired_at", "download_url")

    def get_download_url(self, obj):
        # Null when the developer has not uploaded a file yet, so the page can say so.
        if not obj.game.game_file:
            return None
        return reverse("api-library-download", args=[obj.game_id])


class OrderRefundSerializer(serializers.ModelSerializer):
    class Meta:
        model = RefundRequest
        fields = ("status", "reason", "requested_at", "resolved_at")


class OrderHistorySerializer(OrderSerializer):
    """An order as the "My orders" page shows it: the game's title and cover, plus
    any refund request, so the page needs one request instead of one per order."""

    game_title = serializers.CharField(source="game.title", read_only=True)
    game_cover = serializers.ImageField(source="game.cover_image", read_only=True)
    refund = serializers.SerializerMethodField()

    class Meta(OrderSerializer.Meta):
        fields = OrderSerializer.Meta.fields + ["game_title", "game_cover", "refund"]

    def get_refund(self, obj):
        refund = getattr(obj, "refund_request", None)
        return OrderRefundSerializer(refund).data if refund else None


class EmailOTPSerializer(serializers.Serializer):
    challenge_id = serializers.UUIDField()
    code = serializers.RegexField(r"^\d{6}$")


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField(write_only=True)
    token = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        try:
            user_id = force_str(urlsafe_base64_decode(attrs["uid"]))
            user = User.objects.get(pk=user_id)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            raise serializers.ValidationError(
                {"token": "This password reset link is invalid or has expired."}
            )

        if not default_token_generator.check_token(user, attrs["token"]):
            raise serializers.ValidationError(
                {"token": "This password reset link is invalid or has expired."}
            )

        validate_password(attrs["new_password"], user=user)
        attrs["user"] = user
        return attrs

    def save(self):
        user = self.validated_data["user"]
        user.set_password(self.validated_data["new_password"])
        user.save(update_fields=["password"])
        return user


PROFILE_IMAGE_MAX_BYTES = 5 * 1024 * 1024
# A small file can still decode into a huge bitmap (a "decompression bomb"),
# so cap the pixel count as well as the file size.
PROFILE_IMAGE_MAX_PIXELS = 4096 * 4096


class ProfileSerializer(serializers.ModelSerializer):
    """The signed-in user's own profile: display name, picture and currency are editable."""

    preferred_currency = serializers.ChoiceField(choices=SUPPORTED_CURRENCIES, required=False)
    profile_image = serializers.ImageField(required=False, allow_null=True)
    remove_profile_image = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = User
        fields = (
            "id", "username", "email", "role",
            "display_name", "preferred_currency", "profile_image", "remove_profile_image",
        )
        read_only_fields = ("id", "username", "email", "role")

    def validate_profile_image(self, value):
        if value is not None and value.size > PROFILE_IMAGE_MAX_BYTES:
            raise serializers.ValidationError("The profile picture must be 5 MB or smaller.")
        # ImageField has already opened the file with Pillow; only the header is read here.
        image = getattr(value, "image", None)
        if image is not None:
            width, height = image.size
            if width * height > PROFILE_IMAGE_MAX_PIXELS:
                raise serializers.ValidationError("The profile picture must be 4096 x 4096 pixels or smaller.")
        return value

    def update(self, instance, validated_data):
        remove = validated_data.pop("remove_profile_image", False)
        new_image = validated_data.pop("profile_image", None)
        if (remove or new_image) and instance.profile_image:
            # Replacing or removing: delete the old file so uploads don't pile up.
            instance.profile_image.delete(save=False)
        if new_image:
            instance.profile_image = new_image
        elif remove:
            instance.profile_image = None
        return super().update(instance, validated_data)
