from django.conf import settings
from django.db import models
from django.utils import timezone


class ActionEntry(models.Model):
    """Запись управленческого действия с ролью на момент операции."""

    class Role(models.TextChoices):
        ADMIN = 'admin', 'Администратор'
        MODERATOR = 'moderator', 'Модератор'
        MANAGER = 'manager', 'Пользователь с правом управления'

    class Action(models.TextChoices):
        ADD = 'add', 'Создание'
        CHANGE = 'change', 'Изменение'
        DELETE = 'delete', 'Удаление'
        PASSWORD = 'password', 'Смена пароля'
        APPLICATION_VOTING = 'application_voting', 'Допуск к голосованию'
        APPLICATION_APPROVE = 'application_approve', 'Одобрение заявки'
        APPLICATION_REJECT = 'application_reject', 'Отклонение заявки'
        AUCTION_FINISH = 'auction_finish', 'Завершение аукциона'
        AUCTION_CANCEL = 'auction_cancel', 'Отмена аукциона'
        ROSTER = 'roster', 'Изменение состава отряда'
        INVITE = 'invite', 'Рассылка приглашения'
        POINTS = 'points', 'Корректировка очков'
        SKIRMISH_START = 'skirmish_start', 'Запуск замеса'
        SKIRMISH_FINISH = 'skirmish_finish', 'Завершение замеса'
        SKIRMISH_CONFIRM = 'skirmish_confirm', 'Подтверждение итогов замеса'
        ATTENDANCE = 'attendance', 'Корректировка явки'
        BACKUP = 'backup', 'Запрос резервной копии'
        TS_UNLINK = 'ts_unlink', 'Отзыв привязки TeamSpeak'
        TS_REMOVE_ROOM = 'ts_remove_room', 'Запрос удаления комнаты TeamSpeak'

    created_at = models.DateTimeField('Время', default=timezone.now, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name='Пользователь',
        on_delete=models.SET_NULL,
        null=True,
        related_name='+',
    )
    actor_id_at_action = models.PositiveBigIntegerField('ID пользователя')
    role = models.CharField('Роль', max_length=12, choices=Role.choices)
    action = models.CharField('Действие', max_length=24, choices=Action.choices)
    module = models.CharField('Раздел', max_length=64)
    model_name = models.CharField('Модель', max_length=64)
    object_id = models.CharField('ID объекта', max_length=64)
    changes = models.JSONField('Изменения', default=dict, blank=True)

    class Meta:
        verbose_name = 'действие'
        verbose_name_plural = 'Действия'
        ordering = ['-created_at', '-pk']
        default_permissions = ('view',)

    def __str__(self):
        return f'{self.get_action_display()} · #{self.pk}'
