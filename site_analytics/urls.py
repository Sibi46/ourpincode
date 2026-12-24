from django.urls import path
from . import views
urlpatterns = [
    path('super-admin/site-analytics/', views.dashboard, name='site_analytics'),
    path('site-analytics/engagement/', views.engagement, name='site_engagement'),
]
