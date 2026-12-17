from django.urls import path

from . import views

urlpatterns = [
    path("placements/", views.PublicPlacementList.as_view()),
    path("submissions/", views.SubmissionCreate.as_view()),
    path("stats/", views.stats),
    path("options/", views.options),
    path("staff/me/", views.staff_me),
    path("staff/login/", views.staff_login),
    path("staff/register/", views.staff_register),
    path("staff/logout/", views.staff_logout),
    path("staff/users/", views.StaffUserList.as_view()),
    path("staff/users/<int:pk>/approve/", views.staff_user_verify, {"decision": "approve"}),
    path("staff/users/<int:pk>/reject/", views.staff_user_verify, {"decision": "reject"}),
    path("staff/placements/", views.StaffPlacementList.as_view()),
    path("staff/placements/import/", views.StaffPlacementImport.as_view()),
    path("staff/placements/<int:pk>/", views.StaffPlacementDetail.as_view()),
]
