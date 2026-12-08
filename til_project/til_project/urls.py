"""
URL configuration for til_project project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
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
from urllib.parse import urlencode

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.shortcuts import redirect
from django.urls import include, path, reverse


def admin_login(request):
    """Send Django admin sign-ins through the site's own login.

    The stock /admin/login/ form signs a staff user straight in with just a
    password, skipping the email code and the login lockout. Every admin page
    redirects here when you're signed out, so this one route covers them all.
    The login view checks `next` is a same-site URL before using it.
    """
    next_url = request.GET.get("next") or reverse("admin:index")
    return redirect(f"{reverse('login')}?{urlencode({'next': next_url})}")


urlpatterns = [
    # Must come before admin.site.urls so it replaces the admin's own login view.
    path('admin/login/', admin_login, name='admin-login'),
    path('admin/', admin.site.urls),
    path('', include('backend.urls')),
    path("api/", include("backend.api_urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
