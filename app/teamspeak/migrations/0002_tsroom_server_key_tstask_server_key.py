from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('teamspeak', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='tsroom',
            name='server_key',
            field=models.CharField(default='builtin', editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name='tstask',
            name='server_key',
            field=models.CharField(default='builtin', editable=False, max_length=64),
        ),
    ]
