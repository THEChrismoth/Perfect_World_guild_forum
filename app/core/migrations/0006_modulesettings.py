from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0005_statistics_visibility'),
    ]

    operations = [
        migrations.CreateModel(
            name='ModuleSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('forum', models.BooleanField(default=True, verbose_name='Форум')),
                ('arena', models.BooleanField(default=True, verbose_name='Арена Авроры')),
                ('skirmishes', models.BooleanField(default=True, verbose_name='Замесы')),
            ],
            options={
                'verbose_name': 'Модули',
                'verbose_name_plural': 'Модули',
            },
        ),
    ]
