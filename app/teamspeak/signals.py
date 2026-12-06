"""Синхронизация группы гильдии и привязки TS3 ID с TeamSpeak."""

from django.contrib.auth.models import Group, User
from django.db.models.signals import m2m_changed, pre_save
from django.dispatch import receiver

from profiles.models import Profile
from .models import GUILD_GROUP, TsLink, TsTask
from .tasks import revoke_link


@receiver(m2m_changed, sender=User.groups.through)
def guild_group_changed(sender, instance, action, pk_set, reverse, **kwargs):
    """Синхронизировать доступ и отозвать ожидающие ссылки при исключении."""
    if action not in ('post_add', 'pre_remove', 'pre_clear'):
        return
    # До удаления связи ещё доступны участники, в том числе при очистке всей группы.
    members = User.objects.filter(groups__name=GUILD_GROUP)
    if reverse:
        if instance.name != GUILD_GROUP:
            return
        if pk_set is not None:
            members = members.filter(pk__in=pk_set)
    else:
        if (
            pk_set is not None
            and not Group.objects.filter(pk__in=pk_set, name=GUILD_GROUP).exists()
        ):
            return
        members = members.filter(pk=instance.pk)

    members = members.order_by('pk').select_for_update(of=('self',), no_key=True)
    for member in members.prefetch_related('ts_link'):
        link = getattr(member, 'ts_link', None)
        if link is None:
            continue
        if link.verified:
            task_type = 'grant_guild' if action == 'post_add' else 'revoke_guild'
            TsTask.enqueue(task_type, user=member, uid=link.uid)
        elif action != 'post_add' or not member.is_superuser:
            # При повторном вступлении могла сохраниться ссылка со старой версии сайта.
            # Суперпользователю членство для запроса ссылки не требовалось.
            link.delete()


@receiver(pre_save, sender=Profile)
def ts3_id_changed(sender, instance, **kwargs):
    """Отозвать старую привязку при изменении TS3 ID профиля."""
    if not instance.pk:
        return
    old = Profile.objects.filter(pk=instance.pk).values_list('ts3_id', flat=True).first()
    if (old or '').strip() == (instance.ts3_id or '').strip():
        return
    link = TsLink.objects.filter(user_id=instance.user_id).first()
    # Тот же ID, что и в привязке (например, его записал сам сайт после подтверждения) — ничего не меняем.
    if link and link.uid != (instance.ts3_id or '').strip():
        revoke_link(link)
