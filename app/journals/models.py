from django.conf import settings
from django.db import models
from django.utils import timezone

from teamspeak.models import TsTask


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


class ErrorEntry(models.Model):
    """Группа однотипных ошибок с числом повторений и отметкой разбора."""

    class Source(models.TextChoices):
        SITE = 'site', 'Сайт'
        MAIL = 'mail', 'Почта'
        CAPTCHA = 'captcha', 'Капча'
        BACKUP = 'backup', 'Резервные копии'
        TEAMSPEAK = 'teamspeak', 'TeamSpeak'
        SCHEDULER = 'scheduler', 'Планировщик'
        WEB_PUSH = 'web_push', 'Пуш-уведомления'

    class Issue(models.TextChoices):
        HTTP = 'http', 'Сайт вернул ошибку сервера'
        MAIL_SEND = 'mail_send', 'Не удалось отправить письмо'
        CAPTCHA_NETWORK = 'captcha_network', 'Сервис капчи недоступен или вернул неверный ответ'
        CAPTCHA_CONFIG = 'captcha_config', 'Сервис капчи отклонил настройки'
        BACKUP_CREATE = 'backup_create', 'Не удалось создать резервную копию'
        BACKUP_UPLOAD = 'backup_upload', 'Не удалось загрузить копию на Яндекс Диск'
        BACKUP_ROTATE = 'backup_rotate', 'Не удалось удалить старые копии'
        TEAMSPEAK_TASK = 'teamspeak_task', 'Бот TeamSpeak не выполнил задачу'
        SCHEDULER_TICK = 'scheduler_tick', 'Ошибка цикла планировщика'
        SCHEDULER_AUCTION = 'scheduler_auction', 'Ошибка автоматического завершения торгов'
        WEB_PUSH_DELIVERY = 'web_push_delivery', 'Не удалось доставить пуш-уведомление'

    source = models.CharField('Источник', max_length=16, choices=Source.choices)
    issue = models.CharField('Ошибка', max_length=24, choices=Issue.choices)
    location = models.CharField('Где возникла', max_length=160, blank=True)
    first_seen = models.DateTimeField('Впервые')
    last_seen = models.DateTimeField('Последнее повторение', db_index=True)
    occurrences = models.PositiveBigIntegerField('Повторений', default=1)
    resolved_at = models.DateTimeField('Отмечена разобранной', null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Отметил',
    )

    class Meta:
        verbose_name = 'ошибку'
        verbose_name_plural = 'Ошибки'
        ordering = ['-last_seen', '-pk']
        default_permissions = ('view',)
        constraints = [
            models.UniqueConstraint(fields=['issue', 'location'], name='journal_unique_error')
        ]

    def __str__(self):
        return self.get_issue_display()


class BotEntry(TsTask):
    """Показывать историю задач и действий бота без копирования записей."""

    class Meta:
        proxy = True
        verbose_name = 'действие бота TeamSpeak'
        verbose_name_plural = 'Бот TeamSpeak'
        default_permissions = ('view',)
        ordering = ['-created_at', '-pk']
