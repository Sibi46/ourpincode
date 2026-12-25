import uuid
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models

OPTIONS = [(letter, letter) for letter in 'ABCD']

class Challenge(models.Model):
    title = models.CharField(max_length=150)
    description = models.TextField(max_length=1500, blank=True)
    active = models.BooleanField(default=False)
    answer_points = models.PositiveSmallIntegerField(default=10, validators=[MinValueValidator(1), MaxValueValidator(1000)])
    share_points = models.PositiveSmallIntegerField(default=5, validators=[MaxValueValidator(1000)])
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [models.CheckConstraint(condition=models.Q(answer_points__gte=1, answer_points__lte=1000, share_points__lte=1000), name='relay_valid_point_rates')]
    def __str__(self):
        return self.title

class Question(models.Model):
    challenge = models.ForeignKey(Challenge, on_delete=models.CASCADE, related_name='questions')
    text = models.CharField(max_length=1000)
    option_a = models.CharField(max_length=300)
    option_b = models.CharField(max_length=300)
    option_c = models.CharField(max_length=300)
    option_d = models.CharField(max_length=300)
    correct_answer = models.CharField(max_length=1, choices=OPTIONS)
    active = models.BooleanField(default=True)
    class Meta:
        ordering = ['pk']

class Run(models.Model):
    challenge = models.ForeignKey(Challenge, on_delete=models.PROTECT, related_name='runs')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='relay_runs')
    inviter = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='invited_runs')
    share_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    answer_points = models.PositiveSmallIntegerField(default=10)
    share_points = models.PositiveSmallIntegerField(default=5)
    current_attempt = models.ForeignKey('Attempt', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    started_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['challenge', 'user'], name='relay_one_run_per_user'), models.CheckConstraint(condition=~models.Q(inviter=models.F('pk')), name='relay_no_self_invite')]

class Attempt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name='attempts')
    question = models.ForeignKey(Question, on_delete=models.PROTECT, related_name='attempts')
    answer = models.CharField(max_length=1, choices=OPTIONS, blank=True)
    correct = models.BooleanField(null=True, blank=True)
    awarded_points = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        ordering = ['created_at', 'pk']

class AnswerCredit(models.Model):
    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name='answer_credits')
    question = models.ForeignKey(Question, on_delete=models.PROTECT, related_name='credits')
    amount = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['run', 'question'], name='relay_answer_once_per_question')]

class ShareCredit(models.Model):
    inviter = models.ForeignKey(Run, on_delete=models.CASCADE, related_name='share_credits')
    recipient = models.OneToOneField(Run, on_delete=models.CASCADE, related_name='referral_credit')
    amount = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=~models.Q(inviter=models.F('recipient')), name='relay_no_self_credit')]
