from django.db import router, transaction

from .actions import SNAPSHOT_FIELDS, action_entry, actor_role, record_action, snapshot
from .models import ActionEntry


class AuditAdminMixin:
    """Записать стандартные изменения Django Admin в общий журнал."""

    def save_model(self, request, obj, form, change):
        if change:
            previous = self.model._default_manager.select_for_update().filter(pk=obj.pk).first()
            if previous is not None:
                request.journal_before = snapshot(previous)
        super().save_model(request, obj, form, change)

    def log_addition(self, request, obj, message):
        record_action(request.user, ActionEntry.Action.ADD, obj, after=snapshot(obj))
        return super().log_addition(request, obj, message)

    def log_change(self, request, obj, message):
        if message:
            action = ActionEntry.Action.CHANGE
            if (
                request.resolver_match
                and request.resolver_match.url_name == 'auth_user_password_change'
            ):
                action = ActionEntry.Action.PASSWORD
            record_action(
                request.user,
                action,
                obj,
                before=getattr(request, 'journal_before', None),
                after=snapshot(obj) if hasattr(request, 'journal_before') else None,
            )
        return super().log_change(request, obj, message)

    def delete_model(self, request, obj):
        entry = action_entry(request.user, ActionEntry.Action.DELETE, obj, before=snapshot(obj))
        with transaction.atomic(using=router.db_for_write(self.model)):
            # При удалении своего аккаунта связь сбросится, а сохранённый ID останется.
            entry.save()
            super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        relations = [
            name
            for name in SNAPSHOT_FIELDS.get(self.model._meta.label_lower, ())
            if self.model._meta.get_field(name).many_to_many
        ]
        role = actor_role(request.user)
        with transaction.atomic(using=router.db_for_write(self.model)):
            entries = [
                action_entry(
                    request.user,
                    ActionEntry.Action.DELETE,
                    obj,
                    before=snapshot(obj),
                    role=role,
                )
                for obj in queryset.prefetch_related(*relations)
            ]
            ActionEntry.objects.bulk_create(entries)
            super().delete_queryset(request, queryset)
