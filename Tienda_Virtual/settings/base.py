
from datetime import timedelta
from pathlib import Path
import os
from dotenv import load_dotenv




# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(os.path.join(BASE_DIR, '.env'))

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/4.2/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.getenv('DJANGO_SECRET_KEY')

# Cifrado del access_token de Mercado Pago de cada tienda (apps/pagos/crypto.py).
# Obligatoria en producción (ver settings/production.py); con fallback de
# desarrollo en local.py/test.py.
PAGOS_ENCRYPTION_KEY = os.getenv('PAGOS_ENCRYPTION_KEY')

# URLs públicas usadas para armar el checkout de Mercado Pago (apps/pagos/mercadopago.py):
# `BACKEND_PUBLIC_URL` es donde Mercado Pago manda el webhook de confirmación,
# `CATALOG_WEB_BASE_URL` es a dónde redirige al cliente después de pagar.
BACKEND_PUBLIC_URL = os.getenv('BACKEND_PUBLIC_URL', 'http://127.0.0.1:8000')
CATALOG_WEB_BASE_URL = os.getenv('CATALOG_WEB_BASE_URL', 'http://localhost:3000')

# OAuth de Mercado Pago (apps/pagos/mercadopago.py): una sola aplicación de la
# plataforma, registrada en el panel de Mercado Pago, autorizada una vez por
# cada tienda. Obligatorias en producción (ver settings/production.py).
MP_CLIENT_ID = os.getenv('MP_CLIENT_ID')
MP_CLIENT_SECRET = os.getenv('MP_CLIENT_SECRET')
MP_OAUTH_REDIRECT_URI = os.getenv('MP_OAUTH_REDIRECT_URI')
# Capa extra de validación del webhook (x-signature) — opcional, no reemplaza
# la confirmación por API que ya existe. Se genera en el panel de Mercado
# Pago, Tus integraciones → la app → Webhooks → Configurar notificación.
MP_WEBHOOK_SECRET = os.getenv('MP_WEBHOOK_SECRET')
# Bandera TEMPORAL de desarrollo: el Client ID/Secret solo existen en
# "Credenciales de producción" del panel de Mercado Pago, pero pasando
# `test_token: true` en el intercambio OAuth se puede seguir probando con
# cuentas de prueba sin arriesgar nada real. Sacarla cuando se pase a usar
# la app en serio (nunca debería estar en True en producción).
MP_OAUTH_TEST_TOKEN = os.getenv('MP_OAUTH_TEST_TOKEN', 'False') == 'True'




REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    # Por defecto TODO exige autenticación. Las vistas públicas (catálogo, login,
    # registro) lo desactivan explícitamente con permission_classes = [AllowAny] / [].
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 10,  # Number of items per page
    # Límite de peticiones para el tráfico no autenticado (login, registro,
    # refresh, catálogo público). Ajustar el rate según tráfico real.
    'DEFAULT_THROTTLE_CLASSES': (
        'rest_framework.throttling.AnonRateThrottle',
    ),
    'DEFAULT_THROTTLE_RATES': {
        'anon': '60/min',
        # /catalogo/*: SSR de catalog-web, un solo cubo compartido por todas
        # las tiendas y todas las visitas (ver CatalogoAnonRateThrottle).
        'catalogo': '600/min',
        # /pagos/*: escritura (crear pedido) + consulta de estado, no lectura
        # SSR de alto volumen -> más estricto que 'catalogo' a propósito.
        'pagos': '20/min',
    },
    # Sin esto, DRF identifica a quién limitar usando el X-Forwarded-For tal
    # cual lo manda el cliente -> cualquiera evade el throttle mandando un
    # valor distinto en cada request (verificado: bypass total). En
    # producción hay exactamente 1 proxy de confianza delante (nginx, ver
    # deploy/nginx/default.conf), que siempre AGREGA la IP real al final de
    # X-Forwarded-For; con NUM_PROXIES=1, DRF toma esa última IP (la que puso
    # nginx, no la que mandó el cliente). En dev/test no hay proxy real, pero
    # tampoco hay exposición a atacantes.
    'NUM_PROXIES': 1,
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=15),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=1),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
}


# Application definition

BASE_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

#Aplicaciones Locales "las que yo realizo"
LOCAL_APPS=[
    'apps.base',
    'apps.colletion',
    'apps.shoppingcart',
    'apps.inventario',
    'apps.myStore',
    'apps.catalogo',
    'apps.pagos',
]

#Aplicaciones de terceros "librerias externas"
THIRD_APPS=[
    "corsheaders",
    'storages',"rest_framework",
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist', 
    
]

INSTALLED_APPS= BASE_APPS + LOCAL_APPS + THIRD_APPS

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]


ROOT_URLCONF = 'Tienda_Virtual.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]


AUTH_USER_MODEL = 'base.CustomUser'#Modelo de usuerio 


WSGI_APPLICATION = 'Tienda_Virtual.wsgi.application'

# Password validation
# https://docs.djangoproject.com/en/4.2/ref/settings/#auth-password-validators


AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]
# Internationalization
# https://docs.djangoproject.com/en/4.2/topics/i18n/


LANGUAGE_CODE = 'es-co'

TIME_ZONE = 'America/Bogota'

USE_I18N = True

USE_TZ = True


# Logging: handler de consola para que los logger.info/warning/exception de las
# apps se vean (antes el código usaba print()).
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'simple': {
            'format': '{levelname} {asctime} {name} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
        },
    },
    'root': {'handlers': ['console'], 'level': 'INFO'},
    'loggers': {
        'django': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'apps': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'celery': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
    },
}


# ---------------------------------------------------------------------------
# Celery
# ---------------------------------------------------------------------------
# La config vive aquí (no solo en production.py) para que `celery -A` funcione
# con cualquier módulo de settings. En local se pone CELERY_TASK_ALWAYS_EAGER=True
# para ejecutar las tareas en el acto sin broker ni worker.
CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL', 'redis://localhost:6379/0')
CELERY_RESULT_BACKEND = os.getenv('CELERY_RESULT_BACKEND', 'redis://localhost:6379/0')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ALWAYS_EAGER = os.getenv('CELERY_TASK_ALWAYS_EAGER', 'False') == 'True'
CELERY_TASK_EAGER_PROPAGATES = True



