from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from profiles.forms import TS3_UID_RE
from reception.views import check_guild_member
from .models import BotControl, TeamSpeakSettings, TsLink, TsRoom, TsTask
from .tasks import confirm_link, request_link

ROOM_NAME_MAX = 40


def card_context(request, profile_user):
    """Подготовить блок TeamSpeak профиля для показа его владельцу."""
    ts_settings = TeamSpeakSettings.load()
    link = TsLink.objects.filter(user=profile_user).first()
    access_task = None
    features = BotControl.features()
    if features['manage'] and link and link.verified:
        tasks = TsTask.objects.filter(
            server_key=settings.TS_SERVER_KEY, user=profile_user, payload__uid=link.uid,
            type__in=('grant_guild', 'revoke_guild'),
        )
        if link.verified_at:
            tasks = tasks.filter(created_at__gte=link.verified_at)
        access_task = tasks.order_by('-created_at', '-pk').first()
    last_verify = TsTask.objects.filter(server_key=settings.TS_SERVER_KEY, user=profile_user, type='verify_link').first()
    rooms = list(TsRoom.objects.filter(owner=profile_user, server_key=settings.TS_SERVER_KEY))
    active_rooms = [room for room in rooms if room.status in ('creating', 'active', 'deleting')]
    return {
        'ts_allow_rooms': features['rooms'],
        'ts_manage': features['manage'],
        'ts_external': settings.TS_MODE == 'external',
        'ts_enabled': settings.TS_MODE != 'off' and ts_settings.bot_last_seen is not None,
        'ts_bot_online': ts_settings.bot_online,
        'ts_address': ts_settings.display_address(request),
        'ts_is_guild_member': check_guild_member(profile_user),
        'ts_uid': (profile_user.profile.ts3_id or '').strip(),
        'ts_link': link,
        'ts_access_task': access_task,
        'ts_verify_error': last_verify.error
        if last_verify and last_verify.status == 'failed' and link and not link.verified
        else '',
        'ts_rooms': rooms,
        'ts_can_create_room': features['rooms'] and bool(link and link.verified)
        and len(active_rooms) < ts_settings.rooms_per_member,
        'ts_room_limit': ts_settings.rooms_per_member,
    }


def _back(request):
    return redirect('profile_view', username=request.user.username)


@login_required
@require_POST
def request_access(request):
    if not check_guild_member(request.user):
        messages.error(request, 'Доступ в TeamSpeak выдаётся только членам гильдии')
        return _back(request)
    ts_settings = TeamSpeakSettings.load()
    if not ts_settings.bot_online:
        messages.error(request, 'Бот TeamSpeak сейчас не на связи — попробуйте позже')
        return _back(request)

    # TS3 ID — из поля в блоке TeamSpeak или уже сохранённый в профиле.
    uid = (request.POST.get('uid') or request.user.profile.ts3_id or '').strip()
    if not uid:
        messages.error(request, 'Укажите свой TS3 ID')
        return _back(request)
    if not TS3_UID_RE.match(uid):
        messages.error(
            request,
            'Это не похоже на TS3 ID: нужен «Уникальный ID» локального идентификатора — '
            '28 символов, в конце знак «=»',
        )
        return _back(request)
    if TsLink.objects.filter(uid=uid, status='verified').exclude(user=request.user).exists():
        messages.error(request, 'Этот клиент TeamSpeak уже привязан к другому аккаунту сайта')
        return _back(request)

    request_link(
        request.user,
        uid,
        lambda token: request.build_absolute_uri(reverse('teamspeak:confirm', args=[token])),
    )
    messages.success(
        request,
        'Бот отправил вам личное сообщение в TeamSpeak — откройте ссылку из него. '
        'Вы должны быть подключены к серверу.',
    )
    return _back(request)


@login_required
def confirm(request, token):
    if settings.TS_MODE == 'off':
        raise Http404
    try:
        confirmed = confirm_link(request.user, token)
    except TsLink.DoesNotExist:
        raise Http404('Ссылка не найдена или принадлежит другому аккаунту') from None
    if confirmed and not BotControl.features()['manage']:
        messages.success(request, 'TS3 ID подтверждён для учёта явки.')
    elif confirmed:
        messages.success(
            request,
            'TS3 ID подтверждён. Боту отправлен запрос на доступ к комнатам гильдии.',
        )
    else:
        messages.info(request, 'TS3 ID уже подтверждён')
    return _back(request)


@login_required
@require_POST
def room_create(request):
    if not BotControl.features()['rooms']:
        raise Http404
    context = card_context(request, request.user)
    name = ' '.join((request.POST.get('name') or '').split())[:ROOM_NAME_MAX]
    if not context['ts_is_guild_member'] or not (
        context['ts_link'] and context['ts_link'].verified
    ):
        messages.error(request, 'Создавать комнаты могут члены гильдии с подтверждённым TS3 ID')
    elif not context['ts_can_create_room']:
        messages.error(request, f'Можно создать не больше {context["ts_room_limit"]} комнат')
    elif not name:
        messages.error(request, 'Укажите название комнаты')
    else:
        room = TsRoom.objects.create(owner=request.user, name=name, server_key=settings.TS_SERVER_KEY)
        TsTask.enqueue(
            'create_room',
            user=request.user,
            room_id=room.pk,
            name=name,
            owner_uid=context['ts_link'].uid,
        )
        messages.success(
            request, f'Комната «{name}» создаётся — она появится в TeamSpeak через несколько секунд'
        )
    return _back(request)


@login_required
@require_POST
def room_delete(request, room_id):
    if not BotControl.features()['rooms']:
        raise Http404
    room = get_object_or_404(
        TsRoom, pk=room_id, owner=request.user, server_key=settings.TS_SERVER_KEY
    )
    if room.status == 'failed' or not room.channel_id:
        room.delete()
    else:
        room.status = 'deleting'
        room.save(update_fields=['status'])
        TsTask.enqueue('delete_room', user=request.user, room_id=room.pk, cid=room.channel_id)
    messages.success(request, f'Комната «{room.name}» удаляется')
    return _back(request)
