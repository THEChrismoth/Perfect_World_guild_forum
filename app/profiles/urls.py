from django.urls import path
from . import views
from .arena import set_arena_preference

urlpatterns = [
    path('register/', views.register, name='register'),
    path('verify/<uidb64>/<token>/', views.verify_email, name='verify_email'),
    path('edit/', views.profile_edit, name='profile_edit'),
    path('accent/', views.set_accent, name='profile_accent'),
    path('arena/preference/', set_arena_preference, name='arena_preference'),
    path('<str:username>/', views.profile_view, name='profile_view'),
]
