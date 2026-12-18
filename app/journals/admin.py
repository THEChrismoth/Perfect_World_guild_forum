from django.apps import apps
from django.contrib import admin
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html, format_html_join
from django.utils import timezone

from .models import ActionEntry, BotEntry, ErrorEntry


class ModuleFilter(admin.SimpleListFilter):
    title = 'Раздел'
    parameter_name = 'module'

    def lookups(self, request, model_admin):
        labels = (
            model_admin.get_queryset(request)
            .order_by('module')
            .values_list('module', flat=True)
            .distinct()
        )
        sections = {config.label: config.verbose_name for config in apps.get_app_configs()}
        return [(label, sections.get(label, label)) for label in labels]

    def queryset(self, request, queryset):
        return queryset.filter(module=self.value()) if self.value() else queryset


class ReviewFilter(admin.SimpleListFilter):
    title = 'Статус разбора'
    parameter_name = 'review'

    def lookups(self, request, model_admin):
        return [('open', 'На разборе'), ('resolved', 'Разобрана')]

    def queryset(self, request, queryset):
        if self.value() in ('open', 'resolved'):
            return queryset.filter(resolved_at__isnull=self.value() == 'open')
        return queryset


class JournalAdmin(admin.ModelAdmin):
    """Открыть записи журнала только суперпользователям."""

    list_per_page = 30
    actions = None
    change_form_template = 'admin/journals/change_form.html'

    class Media:
        css = {'all': ('admin/css/journals.css',)}

    def changelist_view(self, request, extra_context=None):
        return super().changelist_view(request, {'title': self.list_title, **(extra_context or {})})

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ActionEntry)
class ActionEntryAdmin(JournalAdmin):
    list_title = 'Журнал действий'
    list_display = ('action_summary', 'created_at', 'actor_display', 'role', 'target')
    list_filter = ('role', 'action', ModuleFilter, 'created_at')
    search_fields = ('actor__username', '=actor_id_at_action', '=object_id')
    search_help_text = 'Ник или ID пользователя, ID объекта.'
    list_select_related = ('actor',)
    readonly_fields = ('created_at', 'actor_display', 'role', 'action', 'target', 'changes_display')
    fields = readonly_fields

    @admin.display(description='Пользователь', ordering='actor__username')
    def actor_display(self, obj):
        return (
            f'{obj.actor.username} · #{obj.actor_id_at_action}'
            if obj.actor
            else f'#{obj.actor_id_at_action}'
        )

    def _target_label(self, obj):
        try:
            model = apps.get_model(obj.module, obj.model_name)
        except LookupError:
            return f'{obj.module}.{obj.model_name} #{obj.object_id}'
        return f'{str(model._meta.verbose_name).capitalize()} #{obj.object_id}'

    @admin.display(description='Действие', ordering='action')
    def action_summary(self, obj):
        return format_html(
            '{}<span class="ga-journal-row-meta">{} · {}<br>{}<br>{}</span>',
            obj.get_action_display(),
            self.actor_display(obj),
            obj.get_role_display(),
            self._target_label(obj),
            timezone.localtime(obj.created_at).strftime('%d.%m.%Y %H:%M'),
        )

    @admin.display(description='Объект')
    def target(self, obj):
        label = self._target_label(obj)
        if obj.action in (ActionEntry.Action.DELETE, ActionEntry.Action.TS_UNLINK):
            return label
        try:
            url = reverse(f'admin:{obj.module}_{obj.model_name}_change', args=[obj.object_id])
        except NoReverseMatch:
            return label
        return format_html('<a href="{}">{}</a>', url, label)

    @admin.display(description='До → после')
    def changes_display(self, obj):
        if not obj.changes:
            return 'Нет значений для сравнения'

        def display(value):
            if value is None:
                return '—'
            if isinstance(value, bool):
                return 'Да' if value else 'Нет'
            if isinstance(value, list):
                return ', '.join(map(str, value)) or '—'
            return value

        return format_html_join(
            '',
            '<div><strong>{}</strong> · {} → {}</div>',
            (
                (label, display(before), display(after))
                for label, (before, after) in obj.changes.items()
            ),
        )


@admin.register(ErrorEntry)
class ErrorEntryAdmin(JournalAdmin):
    list_title = 'Журнал ошибок'
    list_display = ('issue_summary', 'source', 'location', 'last_seen', 'occurrences', 'resolved')
    list_filter = ('source', ReviewFilter, 'last_seen')
    search_fields = ('location',)
    list_select_related = ('resolved_by',)
    readonly_fields = (
        'issue',
        'source',
        'location',
        'first_seen',
        'last_seen',
        'occurrences',
        'resolved_at',
        'resolved_by',
    )
    fields = readonly_fields
    actions = ('mark_resolved', 'reopen')

    @admin.display(description='Статус', ordering='resolved_at')
    def resolved(self, obj):
        if obj.resolved_at:
            return format_html('<span class="ga-pill ga-pill-approved">{}</span>', 'Разобрана')
        return format_html('<span class="ga-pill ga-pill-pending">{}</span>', 'На разборе')

    @admin.display(description='Ошибка', ordering='issue')
    def issue_summary(self, obj):
        return format_html(
            '{}<span class="ga-journal-row-meta">{} · {}<br>{}<br>{} · Случаев: {}</span>',
            obj.get_issue_display(),
            obj.get_source_display(),
            self.resolved(obj),
            obj.location or '—',
            timezone.localtime(obj.last_seen).strftime('%d.%m.%Y %H:%M'),
            obj.occurrences,
        )

    @admin.action(permissions=['view'], description='Отметить разобранными')
    def mark_resolved(self, request, queryset):
        count = queryset.filter(resolved_at__isnull=True).update(
            resolved_at=timezone.now(),
            resolved_by=request.user,
        )
        self.message_user(request, f'Отмечено разобранными: {count}')

    @admin.action(permissions=['view'], description='Вернуть к разбору')
    def reopen(self, request, queryset):
        count = queryset.filter(resolved_at__isnull=False).update(
            resolved_at=None, resolved_by=None
        )
        self.message_user(request, f'Возвращено к разбору: {count}')


@admin.register(BotEntry)
class BotEntryAdmin(JournalAdmin):
    list_title = 'Журнал действий бота TeamSpeak'
    list_display = ('action_summary', 'created_at', 'status', 'user', 'details')
    list_filter = ('status', 'type', 'created_at')
    list_select_related = ('user',)
    search_fields = ('user__username', '=pk', 'payload__class_name', 'error')
    search_help_text = 'Ник игрока, номер записи, класс или текст ошибки.'
    readonly_fields = (
        'type', 'status', 'user', 'details', 'server_key', 'parameters', 'result',
        'error', 'created_at', 'started_at', 'finished_at',
    )
    fields = readonly_fields

    @admin.display(description='Действие', ordering='type')
    def action_summary(self, obj):
        return format_html(
            '{}<span class="ga-journal-row-meta">{} · {}<br>{}<br>{}</span>',
            obj.get_type_display(), obj.get_status_display(), obj.user or 'Бот',
            self.details(obj), timezone.localtime(obj.created_at).strftime('%d.%m.%Y %H:%M'),
        )

    @admin.display(description='Подробности')
    def details(self, obj):
        parts = [obj.payload.get('class_name'), obj.payload.get('name')]
        if obj.payload.get('sgid'):
            parts.append(f"Группа №{obj.payload['sgid']}")
        if obj.error:
            parts.append(obj.error[:120])
        return ' · '.join(filter(None, parts)) or '—'

    @admin.display(description='Параметры')
    def parameters(self, obj):
        # Не показывать одноразовую ссылку для подтверждения и пароли комнат.
        keys = ('username', 'uid', 'room_id', 'cid', 'name', 'sgid', 'class_name', 'max_clients')
        return {key: obj.payload[key] for key in keys if key in obj.payload} or '—'
