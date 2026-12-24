import uuid
from django.db import models
from django.utils import timezone


class Visitor(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    first_seen = models.DateTimeField(default=timezone.now, db_index=True)
    last_seen = models.DateTimeField(default=timezone.now)


class Visit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    visitor = models.ForeignKey(Visitor, on_delete=models.CASCADE, related_name='visits')
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    last_seen = models.DateTimeField(default=timezone.now, db_index=True)
    returning = models.BooleanField(default=False)
    device = models.CharField(max_length=16)
    browser = models.CharField(max_length=24)
    source = models.CharField(max_length=253, default='Direct')
    entry_path = models.CharField(max_length=240)
    last_path = models.CharField(max_length=240)


class PageView(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    visit = models.ForeignKey(Visit, on_delete=models.CASCADE, related_name='pages')
    path = models.CharField(max_length=240)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    active_seconds = models.PositiveIntegerField(default=0)
