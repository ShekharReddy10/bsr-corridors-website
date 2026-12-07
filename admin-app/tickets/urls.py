from django.urls import path

from . import views

urlpatterns = [
    # Every property they work at (also where the bell, the pop-up and the updates live)
    path("properties/tickets/", views.ticket_list, name="all_tickets"),
    path("properties/tickets/new/", views.pick_property, name="all_ticket_new"),
    path("properties/tickets/feed/", views.feed, name="ticket_feed"),
    path("properties/tickets/popup/", views.popup, name="ticket_popup"),
    path("properties/tickets/updates/", views.updates, name="ticket_updates"),
    path("properties/tickets/updates/<int:pk>/", views.open_notice, name="ticket_notice"),
    path("properties/tickets/push/key/", views.push_key, name="push_key"),
    path("properties/tickets/push/", views.push_subscribe, name="push_subscribe"),
    path("properties/tickets/push/test/", views.push_test, name="push_test"),
    # One property's tickets (/tickets/… for BSR Corridors, /p/<code>/tickets/… for the others)
    path("tickets/", views.ticket_list, name="ticket_list"),
    path("tickets/new/", views.ticket_form, name="ticket_new"),
    path("tickets/<int:pk>/", views.ticket_detail, name="ticket_detail"),
    path("tickets/<int:pk>/edit/", views.ticket_form, name="ticket_edit"),
    path("tickets/<int:pk>/files/<int:note>/", views.ticket_file, name="ticket_file"),
]
