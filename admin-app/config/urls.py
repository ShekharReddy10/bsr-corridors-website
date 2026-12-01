from django.urls import include, path

urlpatterns = [
    path("", include("tickets.urls")),  # first: /properties/tickets/ isn't a property called "tickets"
    path("", include("cluster.urls")),
    path("", include("core.urls")),
    path("", include("pg.urls")),
]
