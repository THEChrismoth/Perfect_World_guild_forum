from django.db import migrations


def anonymize_vote_notifications(apps, schema_editor):
    """Заменить старые именные уведомления о голосах нейтральным текстом."""
    Notification = apps.get_model('notifications', 'Notification')
    Notification.objects.using(schema_editor.connection.alias).filter(
        notification_type='application',
        title='🗳️ Новый голос в вашей заявке',
        message__startswith='Пользователь ',
    ).update(message='По вашей заявке поступил новый голос.')


class Migration(migrations.Migration):
    dependencies = [('notifications', '0004_pushsubscription_pushdelivery')]
    operations = [migrations.RunPython(anonymize_vote_notifications, migrations.RunPython.noop)]
