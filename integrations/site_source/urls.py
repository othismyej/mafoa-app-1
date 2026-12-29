from django.urls import path

from .webhooks import recevoir_webhook_site

urlpatterns = [
    # KAN-28 : webhooks signés du site (aucune session ; signature HMAC).
    path("webhooks/site/", recevoir_webhook_site, name="webhook_site"),
]
