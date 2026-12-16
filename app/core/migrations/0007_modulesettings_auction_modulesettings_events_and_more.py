from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0006_modulesettings'),
    ]

    operations = [
        migrations.AddField(
            model_name='modulesettings',
            name='auction',
            field=models.BooleanField(default=True, verbose_name='Аукцион'),
        ),
        migrations.AddField(
            model_name='modulesettings',
            name='events',
            field=models.BooleanField(default=True, verbose_name='Ивенты'),
        ),
        migrations.AddField(
            model_name='modulesettings',
            name='koslist',
            field=models.BooleanField(default=True, verbose_name='Кос-лист'),
        ),
    ]
