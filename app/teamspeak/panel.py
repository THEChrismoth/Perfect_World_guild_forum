"""Настройки подключения TeamSpeak и действия администратора."""

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect
from django.template.response import TemplateResponse

from profiles.models import CLASS_ICONS, Profile
from .models import BotControl, TeamSpeakSettings, TsRoom


ACTIONS = {
    'refresh': 'Обновить каналы',
    'check': 'Проверить подключение',
    'rights': 'Проверить права',
    'subscribe': 'Обновить подписки',
    'reconnect': 'Переподключить бота',
    'sync': 'Синхронизировать классы',
}


class BotForm(forms.Form):
    attendance = forms.BooleanField(label='Учёт явки', required=False)
    manage = forms.BooleanField(label='Выдача и снятие группы', required=False)
    rooms = forms.BooleanField(label='Личные комнаты', required=False)
    guild_icon = forms.BooleanField(label='Иконка сайта для группы гильдии', required=False)
    classes = forms.BooleanField(label='Группы классов', required=False)
    auto_groups = forms.BooleanField(label='Создавать недостающие группы', required=False)
    icons = forms.BooleanField(label='Загружать иконки для созданных групп', required=False)
    sgid = forms.ChoiceField(label='Группа гильдии', required=False)
    parent = forms.ChoiceField(label='Раздел личных комнат', required=False)
    home_channel = forms.ChoiceField(label='Домашний канал бота', required=False)
    channels = forms.MultipleChoiceField(
        label='Каналы явки с подканалами', widget=forms.CheckboxSelectMultiple, required=False,
    )

    def __init__(self, row, data=None):
        self.row = row
        initial = {'attendance': True, **row.report.get('defaults', {}), **row.options}
        super().__init__(data=data, initial=initial)
        groups = row.report.get('groups', {})
        channels = row.report.get('channels', {})
        self.fields['sgid'].choices = [('', 'Выберите группу'), *groups.items()]
        self.fields['parent'].choices = [('', 'Выберите канал'), *channels.items()]
        self.fields['home_channel'].choices = [('', 'По умолчанию на сервере'), *channels.items()]
        self.fields['channels'].choices = channels.items()
        self.class_fields = []
        for code, name in Profile.CLASS_CHOICES:
            field = 'class_' + code
            created = groups.get(row.class_groups.get(code))
            automatic = f'Создана ботом · {created}' if created else 'Автоматически / пропустить'
            self.fields[field] = forms.ChoiceField(
                label=name, required=False, initial=initial.get('mapping', {}).get(code, ''),
                choices=[('', automatic), *groups.items()],
            )
            self.class_fields.append((self[field], CLASS_ICONS[code]))

    def clean(self):
        data = super().clean()
        if data.get('home_channel') and self.row.report.get('protocol') != 'voice':
            self.add_error('home_channel', 'Домашний канал доступен только автономному боту.')
        if (data.get('manage') or data.get('rooms') or data.get('guild_icon')) and not data.get('sgid'):
            self.add_error('sgid', 'Выберите группу участников гильдии.')
        if data.get('rooms') and not data.get('parent'):
            self.add_error('parent', 'Выберите родительский канал.')
        if (data.get('attendance') and not data.get('channels')
                and self.row.report.get('protocol') != 'builtin'):
            self.add_error('channels', 'Отметьте хотя бы один канал явки.')
        old = {**self.row.report.get('defaults', {}), **self.row.applied}
        if old.get('parent') and data.get('parent') != old['parent'] and TsRoom.objects.filter(
            server_key=self.row.pk, status__in=('active', 'creating', 'deleting')
        ).exists():
            self.add_error('parent', 'Сначала освободите предыдущий раздел личных комнат.')
        mapping = {}
        for code, _ in Profile.CLASS_CHOICES:
            group = data.pop('class_' + code, None)
            if group:
                mapping[code] = group
        if len(set(mapping.values())) != len(mapping) or data.get('sgid') in mapping.values():
            raise forms.ValidationError('Для каждого класса и гильдии выберите разные группы.')
        if data.get('classes') and not (mapping or data.get('auto_groups')):
            raise forms.ValidationError('Сопоставьте группы классов или включите их создание.')
        if data.get('icons') and self.row.report.get('protocol') == 'client':
            self.add_error('icons', 'Для ClientQuery загрузите иконки в клиенте TS3.')
        if data.get('guild_icon') and self.row.report.get('protocol') == 'client':
            self.add_error('guild_icon', 'Для ClientQuery загрузите иконку в клиенте TS3.')
        data['mapping'] = mapping
        return data


def panel(admin, request):
    if not request.user.is_superuser:
        raise PermissionDenied
    row = BotControl.current()
    online = TeamSpeakSettings.load().bot_online
    form = BotForm(row)
    if request.method == 'POST':
        action = request.POST.get('action', 'save')
        if settings.TS_MODE == 'off' or action not in {*ACTIONS, 'save'}:
            raise PermissionDenied
        if action == 'save':
            form = BotForm(row, request.POST)
        if action != 'save' or form.is_valid():
            with transaction.atomic():
                current = BotControl.objects.select_for_update().get(pk=row.pk)
                if request.POST.get('revision') != str(current.revision):
                    messages.error(request, 'Настройки уже изменились. Проверьте их и повторите действие.')
                else:
                    if action == 'save':
                        current.options = form.cleaned_data
                    current.action = action
                    current.revision += 1
                    current.save(update_fields=['action', 'revision', 'options'])
                    admin.log_change(request, current, ACTIONS.get(action, 'Изменены настройки бота'))
                    messages.success(request, 'Запрос отправлен. Ожидаем ответ бота.')
            return redirect(request.path)
    report = row.report
    actions = dict(ACTIONS)
    if row.applied.get('guild_icon'):
        actions['sync'] = 'Синхронизировать группы'
    elif not row.applied.get('classes'):
        actions.pop('sync')
    if report.get('protocol') not in ('voice', 'client'):
        actions.pop('subscribe')
    if report.get('protocol') == 'client':
        actions['subscribe'] = 'Проверить подписки'
    protocols = dict(voice='Автономный бот', builtin='Встроенный сервер', raw='ServerQuery Raw',
                     ssh='ServerQuery SSH', web='WebQuery', client='ClientQuery')
    channels = report.get('channels', {})
    missing = [channels.get(cid, cid) for cid in report.get('missing', [])]
    context = {
        **admin.admin_site.each_context(request),
        'title': 'Настройки бота TeamSpeak', 'opts': admin.model._meta, 'form': form,
        'row': row, 'report': report, 'online': online, 'off': settings.TS_MODE == 'off',
        'pending': row.revision != row.received, 'actions': actions,
        'protocol': protocols.get(report.get('protocol'), 'Ожидаем данные'),
        'missing': missing, 'visible': len(channels) - len(missing),
        'features': [form[key] for key in ('attendance', 'manage', 'rooms', 'classes')],
    }
    return TemplateResponse(request, 'admin/teamspeak/bot.html', context)
