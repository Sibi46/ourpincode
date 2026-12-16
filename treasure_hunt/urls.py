from django.urls import path
from . import views
from . import workflow, onboarding

app_name = 'treasure_hunt'
urlpatterns = [
    path('', views.index, name='index'),
    path('account/', onboarding.account, name='account'),
    path('shop-owner/register/', onboarding.register_shop, name='register_shop'),
    path('points/', views.my_points, name='points'),
    path('shop-owner/', workflow.owner_submit, name='owner_submit'),
    path('shop-owner/approval-notice/', workflow.approval_notice, name='approval_notice'),
    path('shop-owner/<int:pk>/qr/', workflow.owner_qr, name='owner_qr'),
    path('manage/submissions/', workflow.submission_queue, name='submissions'),
    path('manage/submissions/<int:pk>/', workflow.review_submission, name='review_submission'),
    path('manage/<int:pk>/delete/', workflow.delete_hunt, name='delete'),
    path('<int:pk>/change-clue/', workflow.change_clue, name='change_clue'),
    path('action/<str:activity>/', views.action, name='action'),
    path('manage/', views.manage, name='manage'),
    path('manage/<int:pk>/', views.manage_hunt, name='manage_hunt'),
    path('manage/<int:pk>/shops/<int:stop_id>/delete/', workflow.delete_shop, name='delete_shop'),
    path('manage/<int:pk>/shops/add/', views.manage_stop, name='add_stop'),
    path('manage/<int:pk>/shops/<int:stop_id>/', views.manage_stop, name='edit_stop'),
    path('manage/qr/<int:stop_id>/', views.print_qr, name='print_qr'),
    path('manage/qr/<int:stop_id>/image/', views.qr_image, name='qr_image'),
    path('manage/participants/<int:entry_id>/', views.participant, name='participant'),
    path('manage/selfies/<uuid:visit_id>/review/', views.review_selfie, name='review_selfie'),
    path('check-in/<uuid:token>/', views.check_in, name='check_in'),
    path('selfies/<uuid:visit_id>/', views.selfie_image, name='selfie_image'),
    path('<int:pk>/', views.detail, name='detail'),
    path('<int:pk>/start/', views.start, name='start'),
    path('<int:pk>/progress/', views.progress, name='progress'),
    path('<int:pk>/scan/', views.scan, name='scan'),
    path('<int:pk>/questions/', views.questions, name='questions'),
    path('<int:pk>/selfie/', views.selfie, name='selfie'),
    path('<int:pk>/selfie/<uuid:visit_id>/', views.selfie, name='resubmit_selfie'),
    path('<int:pk>/skip-selfie/', views.skip_selfie, name='skip_selfie'),
    path('<int:pk>/ranking/', views.ranking, name='ranking'),
]
