from django.urls import path

from . import api, classes, control

app_name = 'tsbot_api'

urlpatterns = [
    path('classes/', classes.classes, name='classes'),
    path('control/', control.control, name='control'),
    path('state/', api.state, name='state'),
    path('tasks/<int:task_id>/', api.task_result, name='task_result'),
    path('presence/', api.presence, name='presence'),
    path('license/', api.license_file, name='license'),
]
