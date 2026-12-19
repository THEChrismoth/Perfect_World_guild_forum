from django import forms
from django.contrib.auth.models import User
from django.db.models import Q

from core.roles import GUILD_GROUP
from .models import EventNotification, PartyMember


class AttendanceReviewForm(forms.Form):
    present = forms.ModelMultipleChoiceField(
        label='Присутствовали',
        queryset=User.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    confirmed = forms.BooleanField(label='Я проверил список и подтверждаю итоги')

    def __init__(self, *args, candidates, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['present'].queryset = candidates


class PartyRosterForm(forms.Form):
    version = forms.CharField(widget=forms.HiddenInput, error_messages={
        'required': 'Обновите страницу перед сохранением состава.',
    })
    leader = forms.ModelChoiceField(label='Лидер', queryset=User.objects.none(), required=False)
    members = forms.ModelMultipleChoiceField(
        label='Участники',
        queryset=User.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, party, officer=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.party = party
        from .services import roster_version

        member_ids = list(party.members.values_list('user_id', flat=True))
        current = member_ids.copy()
        if party.leader_id:
            current.append(party.leader_id)
        users = (
            User.objects.filter(Q(is_active=True, groups__name=GUILD_GROUP) | Q(pk__in=current))
            .distinct()
            .order_by('username')
        )
        others = party.event.parties.exclude(pk=party.pk)
        users = users.exclude(
            pk__in=others.filter(leader__isnull=False).values('leader_id')
        ).exclude(pk__in=PartyMember.objects.filter(party__in=others).values('user_id'))
        self.fields['leader'].queryset = users
        if not officer:
            self.fields['leader'].disabled = True
            self.initial['leader'] = party.leader_id
            users = users.exclude(pk=party.leader_id)
        self.fields['members'].error_messages['invalid_choice'] = (
            'Игрок уже занят в другом отряде или недоступен. Выберите замену.'
        )
        self.fields['members'].queryset = users.select_related('profile')
        self.fields['leader'].widget.attrs['class'] = 'ui-input'
        if not self.is_bound:
            self.initial.update(
                leader=party.leader_id,
                members=member_ids,
                version=roster_version(party, member_ids),
            )

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        from .services import validate_roster

        validate_roster(self.party, data['leader'], list(data['members']))
        return data


class InvitationForm(forms.ModelForm):
    class Meta:
        model = EventNotification
        fields = ['event_date', 'start_time', 'duration_minutes', 'subject', 'message']
        widgets = {
            'event_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'start_time': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
            'message': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, event_type, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.event_type = event_type
        for field in self.fields.values():
            field.widget.attrs['class'] = 'ui-input'
        self.fields['start_time'].required = True
        self.fields[
            'subject'
        ].help_text = 'Можно оставить пустым — название и дата подставятся автоматически.'

    def clean(self):
        from django.utils import timezone

        data = super().clean()
        day = data.get('event_date')
        if day and day < timezone.localdate():
            self.add_error('event_date', 'Эта дата уже прошла.')
        if (
            day
            and self._meta.model.objects.filter(
                event_type=self.instance.event_type, event_date=day
            ).exists()
        ):
            self.add_error('event_date', 'На эту дату уже назначен ивент этого типа.')
        if data.get('duration_minutes') is not None and data['duration_minutes'] < 1:
            self.add_error('duration_minutes', 'Длительность должна быть больше нуля.')
        return data
