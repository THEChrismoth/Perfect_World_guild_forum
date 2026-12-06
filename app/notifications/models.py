import uuid

from django.conf import settings
from django.db import models
from django.contrib.auth.models import User, Group
from django.urls import reverse
from django.utils import timezone


class Notification(models.Model):
    """Универсальная модель уведомлений для всего сайта."""

    NOTIFICATION_TYPES = [
        ('info', 'ℹ️ Информация'),
        ('success', '✅ Успех'),
        ('warning', '⚠️ Предупреждение'),
        ('error', '❌ Ошибка'),
        ('application', '📝 Заявка'),
        ('auction', '🎯 Аукцион'),
        ('forum', '💬 Форум'),
        ('system', '⚙️ Система'),
    ]

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='notifications', verbose_name='Получатель'
    )
    title = models.CharField('Заголовок', max_length=200)
    message = models.TextField('Сообщение')
    notification_type = models.CharField(
        'Тип', max_length=20, choices=NOTIFICATION_TYPES, default='info'
    )
    link = models.CharField('Ссылка', max_length=500, blank=True, null=True)
    is_read = models.BooleanField('Прочитано', default=False)
    created_at = models.DateTimeField('Создано', auto_now_add=True)

    class Meta:
        verbose_name = 'Уведомление'
        verbose_name_plural = 'Уведомления'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_notification_type_display()}: {self.title} - {self.user.username}'

    def mark_as_read(self):
        """Пометить как прочитанное."""
        self.is_read = True
        self.save()

    def get_icon(self):
        """Вернуть иконку для типа уведомления."""
        icons = {
            'info': 'ℹ️',
            'success': '✅',
            'warning': '⚠️',
            'error': '❌',
            'application': '📝',
            'auction': '🎯',
            'forum': '💬',
            'system': '⚙️',
        }
        return icons.get(self.notification_type, '🔔')


class PushSubscription(models.Model):
    """Связать браузерную подписку с учётной записью."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='push_subscriptions'
    )
    endpoint = models.URLField(max_length=2048)
    endpoint_hash = models.CharField(max_length=64, unique=True)
    p256dh = models.CharField(max_length=87)
    auth = models.CharField(max_length=22)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class PushDelivery(models.Model):
    """Хранить ожидающий сигнал о новых уведомлениях для одного устройства."""

    subscription = models.OneToOneField(
        PushSubscription, on_delete=models.CASCADE, related_name='pending_delivery'
    )
    generation = models.UUIDField(default=uuid.uuid4)
    expires_at = models.DateTimeField(db_index=True)
    available_at = models.DateTimeField(db_index=True)
    leased_until = models.DateTimeField(default=timezone.now)
    lease_token = models.UUIDField(null=True)
    attempts = models.PositiveSmallIntegerField(default=0)
