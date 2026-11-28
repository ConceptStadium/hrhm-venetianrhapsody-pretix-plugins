from django.urls import include, path
from pretix.multidomain import event_path

from .views import NotifyView, ReturnView, redirect_view

event_patterns = [
    path(
        "trustpayments/",
        include(
            [
                path("redirect/", redirect_view, name="redirect"),
                path("return/<str:order>/<str:hash>/<int:payment>/", ReturnView.as_view(), name="return"),
                event_path(
                    "notify/<str:order>/<str:hash>/<int:payment>/",
                    NotifyView.as_view(),
                    name="notify",
                    require_live=False,
                ),
            ]
        ),
    ),
]
