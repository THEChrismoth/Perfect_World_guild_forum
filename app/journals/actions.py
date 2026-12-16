"""Записи успешных управленческих действий и разрешённые значения для сравнения."""

from datetime import date, time

from .models import ActionEntry

# Свободный текст, учётные данные и приватные поля не входят в снимки.
SNAPSHOT_FIELDS = {
    'auth.user': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions'),
    'auth.group': ('permissions',),
    'auction.auctionlot': (
        'status',
        'initial_price',
        'current_price',
        'min_step',
        'end_date',
        'ended_at',
    ),
    'core.modulesettings': ('forum', 'arena', 'skirmishes', 'events', 'auction', 'koslist'),
    'core.sitesettings': (
        'email_port',
        'email_security',
        'accent_color',
        'statistics_visibility',
        'skirmish_include_children',
        'skirmish_min_minutes',
    ),
    'events.eventtype': (
        'is_active',
        'parties_count',
        'party_size',
        'points_present',
        'points_absent',
        'min_presence_minutes',
        'penalty_scope',
    ),
    'events.eventnotification': (
        'event_type',
        'event_date',
        'start_time',
        'duration_minutes',
        'recipient_groups',
        'sent_at',
    ),
    'events.party': ('leader', 'number'),
    'events.eventattendance': ('status',),
    'forum.category': ('order', 'view_groups'),
    'forum.subcategory': ('order', 'category', 'view_groups'),
    'forum.topic': ('subcategory', 'author'),
    'profiles.profile': (
        'player_class',
        'main_set',
        'activity_points',
        'spent_points',
        'earned_points',
    ),
    'reception.application': ('status',),
    'skirmishes.skirmish': ('started_at', 'ended_at', 'reviewed_at', 'min_minutes'),
    'skirmishes.participant': ('minutes', 'attendance_override'),
    'backups.backupsettings': (
        'enabled',
        'frequency',
        'run_time',
        'include_media',
        'keep_local',
        'keep_yandex',
    ),
    'teamspeak.tslink': ('status',),
    'teamspeak.tsroom': ('status',),
}


def snapshot(obj):
    """Снять разрешённые значения в формате журнала, используя ID для связей."""
    data = {}
    for name in SNAPSHOT_FIELDS.get(obj._meta.label_lower, ()):
        field = obj._meta.get_field(name)
        label = str(field.verbose_name)
        if field.many_to_many:
            data[label] = sorted(related.pk for related in getattr(obj, name).all())
            continue
        value = getattr(obj, field.attname)
        if field.choices:
            data[label] = str(dict(field.flatchoices).get(value, '—'))
        elif value is None or isinstance(value, (int, bool)):
            data[label] = value
        elif isinstance(value, (date, time)):
            data[label] = value.isoformat()
    return data


def actor_role(actor):
    """Зафиксировать роль пользователя для записи в журнале."""
    from core.roles import MODERATOR_GROUP

    if actor.is_superuser:
        return ActionEntry.Role.ADMIN
    if actor.groups.filter(name=MODERATOR_GROUP).exists():
        return ActionEntry.Role.MODERATOR
    return ActionEntry.Role.MANAGER


def action_entry(actor, action, obj, *, before=None, after=None, role=None):
    """Подготовить запись с одним объектом и изменившимися значениями."""
    before = before or {}
    after = after or {}
    return ActionEntry(
        actor=actor,
        actor_id_at_action=actor.pk,
        role=role or actor_role(actor),
        action=action,
        module=obj._meta.app_label,
        model_name=obj._meta.model_name,
        object_id=str(obj.pk),
        changes={
            name: [before.get(name), after.get(name)]
            for name in dict.fromkeys((*before, *after))
            if before.get(name) != after.get(name)
        },
    )


def record_action(actor, action, obj, *, before=None, after=None):
    """Сохранить действие в текущей транзакции, если операция выполнена пользователем."""
    if actor is not None:
        action_entry(actor, action, obj, before=before, after=after).save()
