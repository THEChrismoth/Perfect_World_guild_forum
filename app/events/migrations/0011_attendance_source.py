from django.db import migrations, models


def mark_recorded_events(apps, schema_editor):
    """Распознать старые отчёты по сохранённым минутам участников."""
    db = schema_editor.connection.alias
    presences = apps.get_model('teamspeak', 'EventPresence').objects.using(db)
    dates = apps.get_model('events', 'EventNotification').objects.using(db)
    dates.filter(pk__in=presences.values('notification_id')).update(attendance_source='ts')


class Migration(migrations.Migration):
    dependencies = [('events', '0010_final_attendance_threshold'), ('teamspeak', '0001_initial')]
    operations = [
        migrations.AddField(
            model_name='eventnotification',
            name='attendance_source',
            field=models.CharField(
                'Источник явки',
                max_length=6,
                choices=[('', 'Нет отчёта'), ('ts', 'TeamSpeak'), ('manual', 'Проверено офицером')],
                default='',
                blank=True,
                editable=False,
            ),
        ),
        migrations.RunPython(mark_recorded_events, migrations.RunPython.noop),
    ]
