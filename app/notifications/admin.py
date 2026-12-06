from django.contrib import admin

from core.admin_mixins import NoRelatedPopupsMixin
from .models import Notification
from .push_queue import enqueue_push_for_users


@admin.register(Notification)
class NotificationAdmin(NoRelatedPopupsMixin, admin.ModelAdmin):
    list_display = ('user', 'title', 'notification_type', 'is_read', 'created_at')
    list_filter = ('notification_type', 'is_read', 'created_at')
    search_fields = ('user__username', 'title', 'message')
    readonly_fields = ('created_at',)

    fieldsets = (
        ('Получатель', {'fields': ('user',)}),
        ('Содержание', {'fields': ('title', 'message', 'notification_type', 'link')}),
        ('Статус', {'fields': ('is_read', 'created_at')}),
    )

    def save_model(self, request, obj, form, change):
        """Поставить пуш в очередь при создании нового непрочитанного уведомления."""
        super().save_model(request, obj, form, change)
        if not change and not obj.is_read:
            enqueue_push_for_users([obj.user_id])
