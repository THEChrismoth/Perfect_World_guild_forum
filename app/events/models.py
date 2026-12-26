from django.db import models
from django.contrib.auth.models import User, Group
from django.urls import reverse
from uuslug import uuslug


class EventType(models.Model):
    """Тип ивента (шаблон отрядов)."""

    name = models.CharField('Название типа ивента', max_length=100)
    slug = models.SlugField('Слаг', unique=True, blank=True, editable=False)
    description = models.TextField('Описание', blank=True)

    # Количество отрядов.
    parties_count = models.PositiveIntegerField(
        'Количество отрядов', default=1, help_text='Сколько отрядов в ивенте'
    )

    # Размер отряда.
    party_size = models.PositiveIntegerField(
        'Размер отряда', default=10, help_text='Количество участников в отряде (включая лидера)'
    )

    # Иконка.
    icon = models.CharField('Иконка', max_length=10, default='⚔️')

    # Активен ли тип.
    is_active = models.BooleanField('Активен', default=True)
    archived_at = models.DateTimeField('Дата архивации', null=True, editable=False)

    # Порядок сортировки.
    order = models.IntegerField('Порядок', default=0)

    # Связь с подкатегорией форума (опционально).
    forum_subcategory = models.ForeignKey(
        'forum.SubCategory',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='event_types',
        verbose_name='Подкатегория форума',
    )

    # ===== Очки активности за посещение (учёт ведёт бот TeamSpeak) =====
    PENALTY_SCOPE_CHOICES = [
        ('promised', 'Ответившим «Приду», но не пришедшим'),
        ('not_declined', 'Всем приглашённым, кроме ответивших «Не приду»'),
        ('all', 'Всем приглашённым, кто не пришёл'),
    ]
    ts_channels = models.TextField(
        'Каналы TeamSpeak',
        blank=True,
        help_text='Где засчитывается присутствие — по одному каналу в строке, путь через « / », '
        'например: Гильдия / МТВ / ГВГ. Подканалы (пати) учитываются автоматически. '
        'Пусто — посещение этого ивента не учитывается',
    )
    points_present = models.PositiveIntegerField('Очков за участие', default=0)
    points_absent = models.PositiveIntegerField(
        'Штраф за отсутствие', default=0, help_text='Сколько очков вычитается'
    )
    min_presence_minutes = models.PositiveIntegerField(
        'Минимум минут в канале',
        default=30,
        help_text='Сколько минут нужно провести в каналах ивента, чтобы участие засчиталось',
    )
    penalty_scope = models.CharField(
        'Кого штрафовать', max_length=20, choices=PENALTY_SCOPE_CHOICES, default='promised'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Тип ивента'
        verbose_name_plural = 'Типы ивентов'
        ordering = ['order', 'name']

    def __str__(self):
        return f'{self.icon} {self.name}'

    def save(self, *args, **kwargs):
        if not self.slug:
            # uuslug переводит кириллицу в латиницу и делает адрес уникальным; slugify от Django
            # Кириллицу выбрасывает — из «МТВ» получалась пустая строка и страница ивентов падала.
            self.slug = uuslug(self.name, instance=self, max_length=50)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('events:event_detail', kwargs={'event_type_slug': self.slug})

    @property
    def total_slots(self):
        """Посчитать общее количество мест в отрядах типа ивента."""
        return self.parties_count * self.party_size


class Event(models.Model):
    """Хранит единственный постоянный состав для типа ивента."""

    event_type = models.OneToOneField(
        EventType, on_delete=models.PROTECT, related_name='roster', verbose_name='Тип ивента'
    )

    notes = models.TextField('Примечания', blank=True, help_text='Постоянные примечания к составу')
    is_active = models.BooleanField('Активен', default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Ивент'
        verbose_name_plural = 'Ивенты'

    def __str__(self):
        return f'{self.event_type.icon} {self.event_type.name}'

    def get_absolute_url(self):
        return reverse('events:event_detail', kwargs={'event_type_slug': self.event_type.slug})


class Party(models.Model):
    """Отряд в ивенте."""

    event = models.ForeignKey(
        Event, on_delete=models.CASCADE, related_name='parties', verbose_name='Ивент'
    )
    number = models.PositiveIntegerField('Номер отряда')
    leader = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='led_parties',
        verbose_name='Лидер отряда',
    )

    class Meta:
        verbose_name = 'Отряд'
        verbose_name_plural = 'Отряды'
        ordering = ['event', 'number']
        unique_together = ['event', 'number']

    def __str__(self):
        leader_name = self.leader.username if self.leader else 'Не назначен'
        return f'{self.event} - Отряд {self.number} (Лидер: {leader_name})'

    @property
    def members_count(self):
        return self.members.count() + (1 if self.leader else 0)

    @property
    def is_full(self):
        return self.members_count >= self.event.event_type.party_size

    @property
    def available_slots(self):
        return self.event.event_type.party_size - self.members_count


class PartyMember(models.Model):
    """Участник отряда (не лидер)."""

    party = models.ForeignKey(
        Party, on_delete=models.CASCADE, related_name='members', verbose_name='Отряд'
    )
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='event_memberships', verbose_name='Игрок'
    )
    joined_at = models.DateTimeField('Добавлен', auto_now_add=True)

    class Meta:
        verbose_name = 'Участник отряда'
        verbose_name_plural = 'Участники отрядов'
        unique_together = ['party', 'user']

    def __str__(self):
        return f'{self.user.username} - отряд {self.party.number}'


class EventNotification(models.Model):
    """Уведомление о проведении ивента на конкретную дату."""

    class AttendanceSource(models.TextChoices):
        UNKNOWN = '', 'Нет отчёта'
        TEAMSPEAK = 'ts', 'TeamSpeak'
        MANUAL = 'manual', 'Проверено офицером'

    attendance_source = models.CharField(
        'Источник явки',
        max_length=6,
        choices=AttendanceSource,
        default='',
        blank=True,
        editable=False,
    )

    event_type = models.ForeignKey(
        EventType, on_delete=models.CASCADE, related_name='notifications', verbose_name='Тип ивента'
    )

    event_date = models.DateField('Дата проведения')
    # Время нужно для учёта посещения в TeamSpeak: присутствие считается в окне [начало; начало + длительность].
    start_time = models.TimeField(
        'Время начала',
        null=True,
        blank=True,
        help_text='По времени сервера (Москва). Без времени посещение не учитывается',
    )
    duration_minutes = models.PositiveIntegerField('Длительность, минут', default=120)
    points_processed_at = models.DateTimeField(
        'Очки начислены', null=True, blank=True, editable=False
    )
    final_min_minutes = models.PositiveIntegerField(
        'Минимум минут при подведении итогов', null=True, editable=False
    )
    subject = models.CharField('Тема', max_length=200, blank=True)
    message = models.TextField('Сообщение', blank=True)

    # Группы получателей (можно выбрать несколько).
    recipient_groups = models.ManyToManyField(
        Group,
        blank=True,
        verbose_name='Группы получателей',
        help_text='Выберите группы пользователей, которые получат уведомление. Если не выбрано - отправляется всем членам гильдии',
    )

    sent_at = models.DateTimeField('Отправлено', null=True, blank=True)
    sent_to_users = models.ManyToManyField(
        User,
        related_name='event_notifications',
        verbose_name='Отправлено пользователям',
        blank=True,
    )

    class Meta:
        verbose_name = 'Дата проведения'
        verbose_name_plural = 'Даты проведения'
        ordering = ['-event_date', '-sent_at']
        unique_together = ['event_type', 'event_date']

    def __str__(self):
        return f'{self.event_type.name} - {self.event_date}'

    def save(self, *args, **kwargs):
        if not self.subject:
            self.subject = f'{self.event_type.name} · {self.event_date:%d.%m.%Y}'
        super().save(*args, **kwargs)

    @property
    def needs_attendance_review(self):
        """Определить, закончился ли отслеживаемый ивент без отчёта бота."""
        from django.utils import timezone

        return bool(
            self.sent_at
            and not self.points_processed_at
            and not self.attendance_source
            and self.event_type.ts_channels.strip()
            and self.ends_at
            and self.ends_at <= timezone.now()
        )

    @property
    def presence_threshold(self):
        """Вернуть порог зачёта, действовавший при подведении итогов."""
        if self.final_min_minutes is not None:
            return self.final_min_minutes
        return self.event_type.min_presence_minutes

    @property
    def response_open(self):
        """Вернуть возможность ответить на отправленное приглашение."""
        from django.utils import timezone

        if not self.sent_at or self.points_processed_at:
            return False
        if self.ends_at:
            return timezone.now() < self.ends_at
        return timezone.localdate() <= self.event_date

    @property
    def starts_at(self):
        if not self.start_time:
            return None
        from django.utils import timezone as dj_timezone
        import datetime

        return dj_timezone.make_aware(datetime.datetime.combine(self.event_date, self.start_time))

    @property
    def ends_at(self):
        import datetime

        start = self.starts_at
        return start + datetime.timedelta(minutes=self.duration_minutes) if start else None


class DatedRoster(models.Model):
    """Редактируемый состав одного проведения с общей версией всех отрядов."""

    notification = models.OneToOneField(
        EventNotification, on_delete=models.CASCADE, related_name='dated_roster'
    )
    version = models.PositiveBigIntegerField(default=1)
    removed_players = models.ManyToManyField(
        User, related_name='+', editable=False, verbose_name='Игроки, убранные из состава вручную'
    )

    class Meta:
        verbose_name = 'Состав на дату'
        verbose_name_plural = 'Составы на даты'


class DatedParty(models.Model):
    """Отряд с номером и размером на момент отправки приглашения."""

    roster = models.ForeignKey(DatedRoster, on_delete=models.CASCADE, related_name='parties')
    number = models.PositiveIntegerField('Номер отряда')
    capacity = models.PositiveIntegerField('Вместимость')

    class Meta:
        verbose_name = 'Отряд на дату'
        verbose_name_plural = 'Отряды на дату'
        ordering = ['number']
        constraints = [
            models.UniqueConstraint(fields=['roster', 'number'], name='unique_dated_party_number'),
        ]


class DatedPartyMember(models.Model):
    """Назначение на дату. Пустой отряд обозначает резерв."""

    roster = models.ForeignKey(DatedRoster, on_delete=models.CASCADE, related_name='members')
    party = models.ForeignKey(
        DatedParty, on_delete=models.CASCADE, related_name='members', null=True
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    is_leader = models.BooleanField('Лидер', default=False)

    class Meta:
        verbose_name = 'Участник отряда на дату'
        verbose_name_plural = 'Участники отрядов на дату'
        ordering = ['-is_leader', 'user_id']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(is_leader=False) | models.Q(party__isnull=False),
                name='dated_leader_has_party',
            ),
            models.UniqueConstraint(fields=['roster', 'user'], name='unique_dated_player'),
            models.UniqueConstraint(
                fields=['party'], condition=models.Q(is_leader=True), name='unique_dated_leader'
            ),
        ]


class EventAttendance(models.Model):
    """Ответы пользователей на уведомление (кто придет/не придет)."""

    STATUS_CHOICES = [
        ('yes', '✅ Приду'),
        ('no', '❌ Не приду'),
        ('maybe', '🤔 Возможно'),
    ]

    notification = models.ForeignKey(
        EventNotification,
        on_delete=models.CASCADE,
        related_name='attendances',
        verbose_name='Уведомление',
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='event_attendances',
        verbose_name='Пользователь',
    )
    status = models.CharField('Статус', max_length=10, choices=STATUS_CHOICES)
    comment = models.TextField('Комментарий', blank=True)
    reserve_excluded = models.BooleanField(
        'Исключён из автоматического резерва', default=False, editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Ответ на уведомление'
        verbose_name_plural = 'Ответы на уведомления'
        unique_together = ['notification', 'user']

    def __str__(self):
        return f'{self.user.username} - {self.notification.event_type.name} ({self.notification.event_date}): {self.get_status_display()}'


# Синхронизация постоянных отрядов.

from django.db.models.signals import post_save
from django.dispatch import receiver


@receiver(post_save, sender=EventType)
def sync_event_parties(sender, instance, raw=False, **kwargs):
    """Создать постоянный состав и синхронизирует пустые отряды."""
    if raw:
        return
    event, _ = Event.objects.get_or_create(event_type=instance)
    for number in range(1, instance.parties_count + 1):
        Party.objects.get_or_create(event=event, number=number)
    for party in event.parties.filter(number__gt=instance.parties_count):
        if not party.leader_id and not party.members.exists():
            party.delete()


class EventRosterEntry(models.Model):
    """Сохраняет место приглашённого игрока в отряде на дату рассылки."""

    notification = models.ForeignKey(
        EventNotification, on_delete=models.CASCADE, related_name='roster_entries'
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    party_number = models.PositiveIntegerField('Номер отряда')
    is_leader = models.BooleanField('Лидер', default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['notification', 'user'], name='unique_event_roster_user'
            )
        ]
        ordering = ['party_number', '-is_leader', 'user__username']
