from django.apps import apps
from django.contrib import admin
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html, format_html_join

from .models import ActionEntry


class JournalAdmin(admin.ModelAdmin):
    """Открыть записи журнала только суперпользователям."""

    list_per_page = 30
    actions = None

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
    list_display = ('created_at', 'actor_display', 'role', 'action', 'target')
    list_filter = ('role', 'action', 'module', 'created_at')
    search_fields = ('actor__username', '=actor_id_at_action', '=object_id')
    search_help_text = 'Ник или ID пользователя, ID объекта.'
    list_select_related = ('actor',)
    readonly_fields = (*list_display, 'changes_display')
    fields = readonly_fields

    @admin.display(description='Пользователь', ordering='actor__username')
    def actor_display(self, obj):
        return (
            f'{obj.actor.username} · #{obj.actor_id_at_action}'
            if obj.actor
            else f'#{obj.actor_id_at_action}'
        )

    @admin.display(description='Объект')
    def target(self, obj):
        try:
            model = apps.get_model(obj.module, obj.model_name)
        except LookupError:
            return f'{obj.module}.{obj.model_name} #{obj.object_id}'
        label = f'{model._meta.verbose_name} #{obj.object_id}'
        if obj.action == ActionEntry.Action.DELETE:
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
