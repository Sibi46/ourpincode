from django.urls import path
from . import views
app_name = 'relay_quiz'
urlpatterns = [
    path('', views.index, name='index'),
    path('join/<uuid:token>/', views.invite, name='invite'),
    path('manage/', views.manage, name='manage'),
    path('manage/<int:pk>/', views.manage_challenge, name='manage_challenge'),
    path('manage/<int:pk>/questions/add/', views.manage_question, name='add_question'),
    path('manage/<int:pk>/questions/<int:question_id>/', views.manage_question, name='edit_question'),
    path('<int:pk>/', views.detail, name='detail'),
    path('<int:pk>/start/', views.start, name='start'),
    path('<int:pk>/play/', views.progress, name='progress'),
    path('<int:pk>/next/', views.next_question, name='next'),
    path('<int:pk>/answer/', views.answer, name='answer'),
]
