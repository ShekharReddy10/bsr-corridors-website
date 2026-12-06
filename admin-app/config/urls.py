from django.urls import include, path

from core.views.look import set_look

urlpatterns = [
    path("properties/look/", set_look, name="set_look"),  # Glass / Classic look, per device
    path("", include("tickets.urls")),  # first: /properties/tickets/ isn't a property called "tickets"
    path("", include("cluster.urls")),
    path("", include("core.urls")),
    path("", include("pg.urls")),
]
