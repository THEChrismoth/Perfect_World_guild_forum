from django.apps import AppConfig


class EventsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'events'
    verbose_name = 'Ивенты'

    def ready(self):
        from django.db.models.signals import post_migrate

        from .leaders import sync_leaders

        post_migrate.connect(sync_leaders, sender=self, dispatch_uid='events.sync_leaders')
