from django.urls import path
from . import push_views, views

app_name = 'notifications'

urlpatterns = [
    path('', views.notification_list, name='notification_list'),
    path('push/', push_views.push_settings, name='push_settings'),
    path('push/subscription/', push_views.push_subscription, name='push_subscription'),
    path('<int:notification_id>/', views.notification_detail, name='notification_detail'),
    path('<int:notification_id>/read/', views.mark_as_read, name='mark_as_read'),
    path('read-all/', views.mark_all_as_read_view, name='mark_all_as_read'),
    path('delete-all/', views.delete_all_notifications, name='delete_all'),
    path(
        'read-all-dropdown/', views.mark_all_as_read_from_dropdown, name='mark_all_as_read_dropdown'
    ),
    path('<int:notification_id>/delete/', views.delete_notification, name='delete_notification'),
]
