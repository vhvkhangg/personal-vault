"""What the restore server sets differently from the app; never used alone. `prod_restore` lays it
over the real settings, and tests over their own."""

ROOT_URLCONF = "config.restore_urls"
SYNC_AUTOMATIC = False  # nothing but the restore uses the data
APPEND_SLASH = False  # any other address is a plain 404
# No session, login or messages: they are in the database that is missing or being replaced.
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
