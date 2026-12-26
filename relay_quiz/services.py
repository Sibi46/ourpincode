from secrets import choice
from django.core.exceptions import ValidationError
from django.db.models import Sum, Q, F
from django.utils import timezone
from .models import Attempt, AnswerCredit, ShareCredit

# Call assignment and scoring while holding the challenge and run row locks.

def sharing_bonus_pending(run):
    inviter = run.inviter
    return bool(inviter and inviter.challenge_id == run.challenge_id and inviter.user_id != run.user_id
                and inviter.user.is_active and inviter.answer_credits.exists()
                and not ShareCredit.objects.filter(recipient=run).exists())
def assign_question(run):
    pending = run.current_attempt
    if pending and pending.run_id == run.pk and not pending.answered_at and pending.question.active:
        return pending
    available = list(run.challenge.questions.filter(active=True).values_list('pk', flat=True))
    solved = set(run.answer_credits.values_list('question_id', flat=True))
    if not available or (set(available).issubset(solved) and not sharing_bonus_pending(run)):
        return None
    previous = pending.question_id if pending else None
    candidates = [pk for pk in available if pk != previous] or available
    seen = set(run.attempts.values_list('question_id', flat=True))
    preferred = [pk for pk in candidates if pk not in seen] or [pk for pk in candidates if pk not in solved] or candidates
    attempt = Attempt.objects.create(run=run, question_id=choice(preferred))
    run.current_attempt = attempt
    run.save(update_fields=['current_attempt'])
    return attempt

def submit_answer(run, attempt, answer):
    if attempt.run_id != run.pk:
        raise ValidationError('This question belongs to another player.')
    if attempt.answered_at:
        return False
    if run.current_attempt_id != attempt.pk or not attempt.question.active:
        raise ValidationError('This question changed. Choose another question.')
    if answer not in 'ABCD' or len(answer) != 1:
        raise ValidationError('Choose one answer option.')
    attempt.answer = answer
    attempt.correct = answer == attempt.question.correct_answer
    attempt.answered_at = timezone.now()
    if attempt.correct:
        credit, created = AnswerCredit.objects.get_or_create(run=run, question=attempt.question, defaults={'amount': run.answer_points})
        if created:
            attempt.awarded_points = credit.amount
        inviter = run.inviter
        if inviter and inviter.challenge_id == run.challenge_id and inviter.user_id != run.user_id and inviter.user.is_active and inviter.answer_credits.exists():
            ShareCredit.objects.get_or_create(recipient=run, defaults={'inviter': inviter, 'amount': inviter.share_points})
    attempt.save(update_fields=['answer', 'correct', 'answered_at', 'awarded_points'])
    run.current_attempt = attempt
    if not attempt.correct:
        assign_question(run)
    return True

def user_score(user):
    if not user.is_authenticated:
        return {'answers': 0, 'sharing': 0, 'total': 0}
    answers = AnswerCredit.objects.filter(run__user=user).aggregate(total=Sum('amount'))['total'] or 0
    sharing = ShareCredit.objects.filter(inviter__user=user).aggregate(total=Sum('amount'))['total'] or 0
    return {'answers': answers, 'sharing': sharing, 'total': answers + sharing}

def run_score(run):
    answers = run.answer_credits.aggregate(total=Sum('amount'))['total'] or 0
    sharing = run.share_credits.aggregate(total=Sum('amount'))['total'] or 0
    return {'answers': answers, 'sharing': sharing, 'total': answers + sharing}


def referral_stats(user, run=None):
    """Count distinct direct invitees; visits and downstream shares do not count."""
    if not user.is_authenticated:
        return {'started': 0, 'played': 0, 'correct': 0}
    from .models import Run
    invited = Run.objects.filter(inviter__user=user).exclude(user=user)
    if run is not None:
        invited = invited.filter(inviter=run)
    return {
        'started': invited.values('user_id').distinct().count(),
        'played': invited.filter(Q(invited_at__isnull=True) | Q(attempts__answered_at__gte=F('invited_at')), attempts__answered_at__isnull=False).values('user_id').distinct().count(),
        'correct': invited.filter(referral_credit__isnull=False).values('user_id').distinct().count(),
    }
