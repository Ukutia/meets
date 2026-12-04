"""
URL configuration for backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.1/topics/http/urls/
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
from django.contrib import admin
from django.urls import path, include, re_path
from rest_framework.routers import DefaultRouter
from django.conf.urls.static import static
from django.conf import settings

from backend.views import hello_world
from core.views_publico import verificar_boleta
from core.mcp_server import mcp_view



urlpatterns = [
    path('api/hello-world/', hello_world),
    path('admin/', admin.site.urls),
    path('api/', include('core.urls')),
    # Sitio público de verificación de boletas (va impreso en cada boleta).
    path('verificar/', verificar_boleta, name='verificar_boleta'),
    # Servidor MCP de solo lectura para asistentes (Claude, ChatGPT). Ver docs/mcp.md.
    re_path(r'^mcp/?$', mcp_view, name='mcp'),
    re_path(r'^mcp/(?P<token>[A-Za-z0-9_\-]+)/?$', mcp_view, name='mcp_token'),
]

# Archivos subidos: se guardan en la base de datos (core.storage) y se sirven
# siempre, no solo con DEBUG.
from django.urls import re_path
from core.views import servir_archivo
urlpatterns += [re_path(r'^media/(?P<path>.*)$', servir_archivo)]

