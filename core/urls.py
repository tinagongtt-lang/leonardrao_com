from django.urls import path

from . import downloads, views

app_name = 'core'

urlpatterns = [
    path('', views.home, name='home'),
    path('api/visit-count/', views.visit_count_api, name='visit_count_api'),
    path('links/', views.links, name='links'),
    path('downloads/lumen3dlogic/', downloads.product_page, {'slug': 'lumen3dlogic'}, name='downloads_lumen3dlogic'),
    path('downloads/<slug:slug>/file/<str:fname>', downloads.download_file, name='downloads_file'),
]
